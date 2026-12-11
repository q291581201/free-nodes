from __future__ import annotations

import asyncio
import html as htmllib
import ipaddress
import json
import re
from itertools import zip_longest
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml

from .models import Node
from .parse import b64decode_text, extract_uris, nodes_from_clash, parse_uri

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

BAD_HOST_RE = re.compile(
    r"(^localhost$|^127\.|^0\.0\.0\.0$|^10\.|^192\.168\.|^172\.(1[6-9]|2\d|3[01])\.|"
    r"example\.com$|^$)",
    re.IGNORECASE,
)


SS_CIPHERS = {
    "aes-128-gcm", "aes-192-gcm", "aes-256-gcm",
    "aes-128-cfb", "aes-192-cfb", "aes-256-cfb",
    "aes-128-ctr", "aes-192-ctr", "aes-256-ctr",
    "rc4-md5", "chacha20-ietf", "xchacha20",
    "chacha20-ietf-poly1305", "xchacha20-ietf-poly1305",
    "aes-128-gcm-siv", "aes-256-gcm-siv",
    "2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm",
    "2022-blake3-chacha20-poly1305", "none",
}


def is_usable(node: Node) -> bool:
    """过滤内网、占位域名、缺凭据等无法被客户端加载的节点。"""
    if not node.server or not node.port or not (0 < node.port < 65536):
        return False
    if BAD_HOST_RE.search(node.server):
        return False
    try:
        ip = ipaddress.ip_address(node.server)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_multicast):
        return False

    if node.type in ("vmess", "vless") and not node.uuid:
        return False
    if node.type == "vless" and node.security == "reality" and not node.reality_opts.get("public-key"):
        return False
    if node.type == "tuic" and not (node.uuid and node.password):
        return False
    if node.type in ("trojan", "hysteria2") and not node.password:
        return False
    if node.type == "ss":
        if not node.password or node.method.lower() not in SS_CIPHERS:
            return False
    return True


B64_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{60,}")


def _uris_from_b64_blobs(text: str) -> list[str]:
    """Telegram 帖子常把整段订阅 base64 直接贴出来，正文里没有 ://。"""
    uris: list[str] = []
    for token in B64_BLOB_RE.findall(text):
        decoded = b64decode_text(token)
        if "://" in decoded:
            uris.extend(extract_uris(decoded))
    return uris


def _nodes_from_text(text: str, source: str) -> list[Node]:
    nodes: list[Node] = []
    if "proxies:" in text and "\n" in text:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("proxies"), list):
            return nodes_from_clash(data["proxies"], source)
    for uri in extract_uris(text) + _uris_from_b64_blobs(text):
        node = parse_uri(uri)
        if node:
            node.source = source
            nodes.append(node)
    return nodes


def _strip_html(page: str) -> str:
    page = re.sub(r"<br\s*/?>", "\n", page, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "\n", page)
    return htmllib.unescape(text)


async def _fetch(client: httpx.AsyncClient, url: str) -> str:
    resp = await client.get(url, follow_redirects=True)
    resp.raise_for_status()
    body = resp.text
    # 有的源直接返回整段 base64
    if "://" not in body[:2000]:
        decoded = b64decode_text(body[:8192])
        if "://" in decoded:
            return decoded
    return body


async def collect_subscriptions(
    client: httpx.AsyncClient, urls: list[str], mirror: str = ""
) -> list[Node]:
    nodes: list[Node] = []

    async def one(url: str) -> list[Node]:
        text = ""
        try:
            text = await _fetch(client, url)
        except Exception as exc:  # 单源失败不影响整体
            # raw.githubusercontent.com 被墙时改走镜像
            if mirror and "raw.githubusercontent.com" in url:
                try:
                    text = await _fetch(client, mirror.rstrip("/") + "/" + url)
                    print(f"  {url} 直连失败，已通过镜像获取")
                except Exception:
                    print(f"  [跳过] {url} -> {type(exc).__name__}")
                    return []
            else:
                print(f"  [跳过] {url} -> {type(exc).__name__}")
                return []
        if "<html" in text[:500].lower():
            text = _strip_html(text)
        found = _nodes_from_text(text, url)
        print(f"  {url} -> {len(found)} 个节点")
        return found

    results = await asyncio.gather(*(one(url) for url in urls))
    for items in results:
        nodes.extend(items)
    return nodes


POST_ID_RE = re.compile(r'data-post="[^/"]+/(\d+)"')


async def _fetch_tg_page(
    client: httpx.AsyncClient, channel: str, before: int | None
) -> tuple[str, list[int]]:
    """取一页预览页 HTML，同时返回该页的消息 id 列表。"""
    url = f"https://t.me/s/{channel}"
    if before is not None:
        url += f"?before={before}"
    resp = await client.get(url, follow_redirects=True)
    resp.raise_for_status()
    return resp.text, [int(x) for x in POST_ID_RE.findall(resp.text)]


async def collect_telegram(
    client: httpx.AsyncClient, channels: list[str], pages: int = 1
) -> list[Node]:
    nodes: list[Node] = []
    pages = max(1, pages)

    async def one(channel: str) -> list[Node]:
        name = channel.lstrip("@")
        found: list[Node] = []
        before: int | None = None
        for page in range(pages):
            try:
                page_html, ids = await _fetch_tg_page(client, name, before)
            except Exception as exc:
                if page == 0:
                    print(f"  [跳过] TG {channel} -> {type(exc).__name__}")
                else:
                    print(f"  TG {channel} 第 {page + 1} 页失败 -> {type(exc).__name__}")
                break
            if not ids:
                break
            found.extend(_nodes_from_text(_strip_html(page_html), f"tg:{channel}"))
            oldest = min(ids)
            # 翻不到更早的消息就停，避免重复请求同一页
            if before is not None and oldest >= before:
                break
            before = oldest
            if page + 1 < pages:
                await asyncio.sleep(0.5)
        print(f"  TG {channel} -> {len(found)} 个节点")
        return found

    results = await asyncio.gather(*(one(c) for c in channels))
    for items in results:
        nodes.extend(items)
    return nodes


async def collect_github_search(
    client: httpx.AsyncClient, token: str, queries: list[str], max_items: int
) -> list[Node]:
    if not token:
        print("  [跳过] GitHub 搜索：缺少 GITHUB_TOKEN")
        return []

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    nodes: list[Node] = []

    for query in queries:
        try:
            resp = await client.get(
                "https://api.github.com/search/code",
                params={"q": query, "per_page": max_items},
                headers=headers,
            )
            if resp.status_code != 200:
                print(f"  [跳过] 搜索 {query} -> HTTP {resp.status_code}")
                continue
            items: list[dict[str, Any]] = resp.json().get("items", [])
        except Exception as exc:
            print(f"  [跳过] 搜索 {query} -> {type(exc).__name__}")
            continue

        for item in items[:max_items]:
            repo = item.get("repository", {}).get("full_name", "")
            path = item.get("path", "")
            if not repo or not path:
                continue
            try:
                content = await client.get(
                    f"https://api.github.com/repos/{repo}/contents/{path}",
                    headers=headers,
                )
                if content.status_code != 200:
                    continue
                payload = content.json()
                raw = payload.get("content", "")
                text = b64decode_text(raw) or raw
            except Exception:
                continue
            found = _nodes_from_text(text, f"github:{repo}")
            nodes.extend(found)
            print(f"  {repo}/{path} -> {len(found)} 个节点")
            await asyncio.sleep(0.5)
    return nodes


IP_PORT_RE = re.compile(r"((?:\d{1,3}\.){3}\d{1,3}):(\d{1,5})")


def _endpoints_from_json(text: str) -> list[tuple[str, int]]:
    """有的池子把 ip / port 拆成两个字段（如 geonode），正则抓不到，单独解一层。"""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return []
    items = data.get("data") if isinstance(data, dict) else data
    if isinstance(items, dict):  # {"data": {"proxies": ["1.2.3.4:1080", ...]}}
        items = items.get("proxies")
    if not isinstance(items, list):
        return []
    endpoints: list[tuple[str, int]] = []
    for item in items:
        try:
            if isinstance(item, dict) and item.get("ip") and item.get("port"):
                endpoints.append((str(item["ip"]), int(item["port"])))
            elif isinstance(item, str) and ":" in item:
                host, _, port = item.partition(":")
                endpoints.append((host.strip(), int(port.strip())))
        except (TypeError, ValueError):
            continue
    return endpoints


def _proxy_nodes_from_text(text: str, source: str) -> list[Node]:
    """代理池接口有 JSON 也有纯 ip:port 文本，统一成 (ip, port) 再过滤。"""
    endpoints = _endpoints_from_json(text) or [
        (host, int(port)) for host, port in IP_PORT_RE.findall(text)
    ]
    nodes: list[Node] = []
    for host, port in endpoints:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            continue
        if not ip.is_global or not (0 < port < 65536):
            continue
        # mihomo 没有 socks4 类型，socks4 端点大多也能接受 socks5 握手，统一按 socks5 写
        nodes.append(Node(type="socks5", server=host, port=port, source=source))
    return nodes


async def collect_proxy_pools(
    client: httpx.AsyncClient, pools: dict[str, Any], mirror: str = ""
) -> list[Node]:
    """公共 SOCKS5 代理池。明文代理，只在独立分组 / 独立订阅里用。"""
    if not pools.get("enabled"):
        return []
    urls = pools.get("urls") or []
    limit = int(pools.get("max_nodes", 80))

    async def one(url: str) -> list[Node]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
        except Exception as exc:
            if not (mirror and "raw.githubusercontent.com" in url):
                print(f"  [跳过] 代理池 {url} -> {type(exc).__name__}")
                return []
            try:
                resp = await client.get(mirror.rstrip("/") + "/" + url)
                resp.raise_for_status()
            except Exception:
                print(f"  [跳过] 代理池 {url} -> {type(exc).__name__}")
                return []
        found = _proxy_nodes_from_text(resp.text, f"proxy:{urlsplit(url).netloc}")
        print(f"  {url} -> {len(found)} 个 SOCKS5")
        return found

    results = await asyncio.gather(*(one(url) for url in urls))
    seen: set[str] = set()
    unique: list[Node] = []
    # 各源轮流取，避免排在前面的源把 max_nodes 配额吃光
    for row in zip_longest(*(items for items in results)):
        for node in row:
            if node is None:
                continue
            key = f"{node.server}:{node.port}"
            if key in seen:
                continue
            seen.add(key)
            unique.append(node)
    return unique[:limit]


async def collect_all(
    cfg: dict[str, Any], token: str, with_nodes: bool = True, with_proxies: bool = True
) -> list[Node]:
    sources = cfg.get("sources") or {}
    timeout = httpx.Timeout(20.0, connect=10.0)
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": UA},
        verify=False,
        follow_redirects=True,
    ) as client:
        tasks = []
        if with_nodes:
            tasks += [
                collect_subscriptions(
                    client, sources.get("subscriptions") or [], sources.get("mirror") or ""
                ),
                collect_telegram(
                    client,
                    sources.get("telegram") or [],
                    int(sources.get("telegram_pages", 1)),
                ),
            ]
            gh = sources.get("github_search") or {}
            if gh.get("enabled"):
                tasks.append(
                    collect_github_search(
                        client,
                        token,
                        gh.get("queries") or [],
                        int(gh.get("max_items_per_query", 8)),
                    )
                )
        if with_proxies:
            tasks.append(
                collect_proxy_pools(
                    client, sources.get("proxy_pools") or {}, sources.get("mirror") or ""
                )
            )
        results = await asyncio.gather(*tasks)

    nodes = [node for group in results for node in group]
    return [node for node in nodes if is_usable(node)]
