from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .models import Node

NODE_RE = re.compile(
    r"(?:vmess|vless|trojan|ss|hysteria2|hy2|tuic)://[^\s\"'<>\\`]+",
    re.IGNORECASE,
)

BASE64_RE = re.compile(r"^[A-Za-z0-9+/=_\-\s]+$")


def b64decode_text(text: str) -> str:
    raw = text.strip().replace("-", "+").replace("_", "/")
    raw = re.sub(r"\s+", "", raw)
    padding = (-len(raw)) % 4
    try:
        return base64.b64decode(raw + "=" * padding).decode("utf-8", "ignore")
    except Exception:
        return ""


def looks_like_base64(text: str) -> bool:
    body = text.strip()
    if len(body) < 40 or not BASE64_RE.match(body):
        return False
    decoded = b64decode_text(body[:4096])
    return "://" in decoded


def extract_uris(text: str) -> list[str]:
    """从订阅文本 / 网页正文里抽出所有节点链接。"""
    if not text:
        return []
    if looks_like_base64(text):
        text = b64decode_text(text)
    return [uri.strip().rstrip(",;)]}\"'") for uri in NODE_RE.findall(text)]


def parse_uri(uri: str) -> Node | None:
    scheme = uri.split("://", 1)[0].lower()
    try:
        if scheme == "vmess":
            return _parse_vmess(uri)
        if scheme == "vless":
            return _parse_vless(uri)
        if scheme == "trojan":
            return _parse_trojan(uri)
        if scheme == "ss":
            return _parse_ss(uri)
        if scheme in ("hysteria2", "hy2"):
            return _parse_hysteria2(uri)
        if scheme == "tuic":
            return _parse_tuic(uri)
    except Exception:
        return None
    return None


def _split_host_port(value: str) -> tuple[str, int] | None:
    value = value.strip()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = value.rpartition(":")
    try:
        return host, int(port)
    except (ValueError, AttributeError):
        return None


def _remark(uri: str) -> str:
    if "#" in uri:
        return unquote(uri.split("#", 1)[1]).strip()
    return ""


def _query(uri: str) -> dict[str, str]:
    parts = urlsplit(uri)
    return {k: v[0] for k, v in parse_qs(parts.query).items()}


def _parse_vmess(uri: str) -> Node | None:
    body = uri[len("vmess://"):]
    data: dict[str, Any] = json.loads(b64decode_text(body.split("#", 1)[0]))
    server = str(data.get("add", "")).strip()
    port = int(str(data.get("port", 0)).strip() or 0)
    if not server or not port:
        return None
    net = str(data.get("net", "tcp")).lower()
    tls = str(data.get("tls", "")).lower()
    return Node(
        type="vmess",
        server=server,
        port=port,
        uuid=str(data.get("id", "")),
        net=net,
        path=str(data.get("path", "")),
        host=str(data.get("host", "")),
        sni=str(data.get("sni", "")),
        security="tls" if tls in ("tls", "reality") else "",
        remark=str(data.get("ps", "")) or _remark(uri),
    )


def _parse_vless(uri: str) -> Node | None:
    parts = urlsplit(uri)
    hostport = _split_host_port(parts.netloc.rpartition("@")[2])
    if not hostport:
        return None
    q = _query(uri)
    reality: dict[str, str] = {}
    if q.get("pbk"):
        reality["public-key"] = q["pbk"]
        if q.get("sid"):
            reality["short-id"] = q["sid"]
    return Node(
        type="vless",
        server=hostport[0],
        port=hostport[1],
        uuid=unquote(parts.username or ""),
        net=q.get("type", "tcp"),
        path=unquote(q.get("path", "")),
        host=q.get("host", ""),
        sni=q.get("sni", ""),
        security=q.get("security", ""),
        flow=q.get("flow", ""),
        client_fingerprint=q.get("fp", ""),
        reality_opts=reality,
        alpn=q.get("alpn", ""),
        remark=_remark(uri),
    )


def _parse_trojan(uri: str) -> Node | None:
    parts = urlsplit(uri)
    hostport = _split_host_port(parts.netloc.rpartition("@")[2])
    if not hostport:
        return None
    q = _query(uri)
    return Node(
        type="trojan",
        server=hostport[0],
        port=hostport[1],
        password=unquote(parts.username or ""),
        sni=q.get("sni") or q.get("peer", ""),
        net=q.get("type", "tcp"),
        path=unquote(q.get("path", "")),
        host=q.get("host", ""),
        security="tls",
        remark=_remark(uri),
    )


def _parse_ss(uri: str) -> Node | None:
    body = uri[len("ss://"):]
    remark = _remark(uri)
    body = body.split("#", 1)[0]
    if "@" in body:
        userinfo, _, hostport = body.partition("@")
        if ":" not in userinfo:
            userinfo = b64decode_text(userinfo)
        result = _split_host_port(hostport.split("?", 1)[0])
    else:
        decoded = b64decode_text(body.split("?", 1)[0])
        if "@" not in decoded:
            return None
        userinfo, _, hostpart = decoded.partition("@")
        result = _split_host_port(hostpart)
    if not result or ":" not in userinfo:
        return None
    method, _, password = userinfo.partition(":")
    return Node(
        type="ss",
        server=result[0],
        port=result[1],
        method=method,
        password=unquote(password),
        remark=remark,
    )


def _parse_hysteria2(uri: str) -> Node | None:
    parts = urlsplit(uri)
    hostport = _split_host_port(parts.netloc.rpartition("@")[2])
    if not hostport:
        return None
    q = _query(uri)
    return Node(
        type="hysteria2",
        server=hostport[0],
        port=hostport[1],
        password=unquote(parts.username or "") + (
            ":" + unquote(parts.password) if parts.password else ""
        ),
        sni=q.get("sni", ""),
        remark=_remark(uri),
    )


def _parse_tuic(uri: str) -> Node | None:
    parts = urlsplit(uri)
    hostport = _split_host_port(parts.netloc.rpartition("@")[2])
    if not hostport:
        return None
    q = _query(uri)
    return Node(
        type="tuic",
        server=hostport[0],
        port=hostport[1],
        uuid=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        sni=q.get("sni", ""),
        alpn=q.get("alpn", "h3"),
        remark=_remark(uri),
    )


def nodes_from_clash(proxies: list[dict[str, Any]], source: str = "") -> list[Node]:
    """把 Clash 配置里的 proxies 转成 Node。"""
    nodes: list[Node] = []
    for item in proxies or []:
        if not isinstance(item, dict):
            continue
        ptype = str(item.get("type", "")).lower()
        if ptype not in ("vmess", "vless", "trojan", "ss", "hysteria2", "tuic"):
            continue
        server = str(item.get("server", "")).strip()
        try:
            port = int(item.get("port", 0))
        except (TypeError, ValueError):
            continue
        if not server or not port:
            continue
        ws = (item.get("ws-opts") or {}) if isinstance(item.get("ws-opts"), dict) else {}
        node = Node(
            type=ptype,
            server=server,
            port=port,
            uuid=str(item.get("uuid", "")),
            password=str(item.get("password", "")),
            method=str(item.get("cipher", "")),
            sni=str(item.get("servername") or item.get("sni") or ""),
            net=str(item.get("network", "tcp")),
            path=str(ws.get("path", "")),
            host=str((ws.get("headers") or {}).get("Host", "")),
            security="tls" if item.get("tls") else "",
            flow=str(item.get("flow", "")),
            client_fingerprint=str(item.get("client-fingerprint", "")),
            reality_opts=dict(item.get("reality-opts") or {}),
            remark=str(item.get("name", "")),
            source=source,
        )
        nodes.append(node)
    return nodes
