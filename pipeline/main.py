"""抓取 → 解析去重 → mihomo 测活 → 生成 Clash 订阅。"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from itertools import zip_longest
from pathlib import Path
from typing import Any

import yaml

from .collect import collect_all, is_usable
from .models import Node
from .parse import nodes_from_clash
from .probe import detect_ip_regions, detect_regions, kernel_ready, probe_nodes
from .render import build_config, build_proxy_config, is_asia, now_iso, write_outputs


CDN_PORTS = {443, 2053, 2083, 2087, 2096, 8443}

# 公共代理池来的节点，单独成组，不参与视频/GitHub 分组
PROXY_TYPES = {"socks5", "http"}


def is_cdn_node(node: Node) -> bool:
    """连接地址是域名且落在 CDN 常用 TLS 端口。注意用的是 server 而不是 host：
    host 是 WebSocket 的 Host 头，用它判断会把裸 IP 节点当成 CDN 节点。"""
    if node.port not in CDN_PORTS:
        return False
    try:
        ipaddress.ip_address(node.server)
        return False
    except ValueError:
        return True


def load_previous(cfg: dict[str, Any]) -> list[Node]:
    """读回上次输出的订阅，让还能用的节点参与本轮测活。"""
    output = cfg.get("output") or {}
    if not output.get("reuse_previous", True):
        return []
    path = Path(output.get("clash_path", "output/clash.yaml"))
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return []
    proxies = data.get("proxies")
    if not isinstance(proxies, list):
        return []
    nodes = nodes_from_clash(proxies, "previous")
    return [node for node in nodes if is_usable(node)]


def load_pool(cfg: dict[str, Any]) -> tuple[list[Node], dict[str, int]]:
    """读取历史可用池，返回（节点列表，指纹→连续失败轮数）。"""
    output = cfg.get("output") or {}
    path = Path(output.get("pool_path", "output/pool.json"))
    if not path.is_file():
        return [], {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return [], {}
    nodes: list[Node] = []
    fails: dict[str, int] = {}
    for fp, item in (data or {}).items():
        try:
            node = Node(**item["node"])
        except (TypeError, KeyError):
            continue
        if not is_usable(node):
            continue
        nodes.append(node)
        fails[fp] = int(item.get("fails", 0))
    return nodes, fails


def save_pool(cfg: dict[str, Any], entries: dict[str, dict[str, Any]]) -> None:
    output = cfg.get("output") or {}
    path = Path(output.get("pool_path", "output/pool.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")


def tcp_prefilter(nodes: list[Node], cfg: dict[str, Any]) -> list[Node]:
    """并发做 TCP 握手，剔掉端口不通的节点。测活配额有限，先砍掉大部分必死的。"""
    sources = cfg.get("sources") or {}
    if not sources.get("tcp_prefilter", True) or not nodes:
        return nodes
    timeout = float(sources.get("tcp_timeout", 3))
    workers = int(sources.get("tcp_concurrency", 64))

    def reachable(node: Node) -> bool:
        try:
            with socket.create_connection((node.server, int(node.port)), timeout=timeout):
                return True
        except OSError:
            return False

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(reachable, nodes))
    kept = [node for node, ok in zip(nodes, results) if ok]
    print(f"TCP 预筛：{len(nodes)} → {len(kept)} 个可达")
    return kept


def interleave_by_source(nodes: list[Node]) -> list[Node]:
    """按来源轮流取，避免单个大源吃掉截断配额。"""
    groups: dict[str, list[Node]] = {}
    for node in nodes:
        groups.setdefault(node.source, []).append(node)
    ordered: list[Node] = []
    for row in zip_longest(*groups.values()):
        ordered.extend(node for node in row if node is not None)
    return ordered


def asia_first(nodes: list[Node]) -> list[Node]:
    """亚洲节点稀少（采集阶段也就 5% 上下），截断前先往前排，否则会被 max_nodes 随机切掉。"""
    asia = [node for node in nodes if is_asia(node)]
    return asia + [node for node in nodes if not is_asia(node)]


def dedupe(nodes: list[Node]) -> list[Node]:
    seen: set[str] = set()
    unique: list[Node] = []
    for node in nodes:
        key = node.fingerprint
        if key in seen:
            continue
        seen.add(key)
        unique.append(node)
    return unique


def split_groups(candidates: list[Node], cfg: dict[str, Any]) -> tuple[list, list, list]:
    output = cfg.get("output") or {}
    min_speed = float(output.get("min_speed_mbps", 1.5))
    video_size = int(output.get("video_group_size", 20))
    web_size = int(output.get("web_group_size", 20))
    backup_size = int(output.get("backup_group_size", 30))

    video = sorted(
        (node for node in candidates if node.speed_mbps >= min_speed),
        key=lambda node: node.speed_mbps,
        reverse=True,
    )[:video_size]
    taken = {node.fingerprint for node in video}

    web = sorted(
        (node for node in candidates if node.github_ok and node.fingerprint not in taken),
        key=lambda node: node.github_delay,
    )[:web_size]
    taken |= {node.fingerprint for node in web}

    backup = sorted(
        (node for node in candidates if node.fingerprint not in taken),
        # 亚洲节点优先占备用组配额：国内用户基本都从 HK/TW/JP/SG/KR 出去
        key=lambda node: (not is_asia(node), node.delay),
    )[:backup_size]
    return video, web, backup


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


async def run(cfg: dict[str, Any], skip_probe: bool, mode: str = "all") -> int:
    if mode == "proxies":
        return await run_proxies(cfg)

    print("== 采集 ==")
    collected = await collect_all(
        cfg, os.environ.get("GITHUB_TOKEN", ""), with_proxies=mode != "nodes"
    )
    sources = cfg.get("sources") or {}
    if sources.get("cdn_only"):
        before = len(collected)
        collected = [
            node for node in collected if node.type in PROXY_TYPES or is_cdn_node(node)
        ]
        print(f"CDN 优先过滤：{before} → {len(collected)} 个（域名 + 443/2053/2083/2087/2096/8443）")
    fresh = asia_first(dedupe(interleave_by_source(collected)))
    asia_count = sum(1 for node in fresh if is_asia(node))
    if asia_count:
        print(f"亚洲优先：{asia_count} 个亚洲候选排到最前面参与测活")
    public_nodes = [node for node in fresh if node.type in PROXY_TYPES]
    fresh = [node for node in fresh if node.type not in PROXY_TYPES]
    print(f"采集 {len(collected)} 条，去重后 {len(fresh)} 个，公共代理 {len(public_nodes)} 个")

    previous = load_previous(cfg)
    pool_nodes, pool_fails = load_pool(cfg)
    if pool_nodes:
        pool_fp = {node.fingerprint for node in pool_nodes}
        previous = [node for node in previous if node.fingerprint not in pool_fp]
        fresh = [node for node in fresh if node.fingerprint not in pool_fp]
        previous = pool_nodes + previous
        print(f"历史池 {len(pool_nodes)} 个节点，优先测活")
    if previous:
        known = {node.fingerprint for node in previous}
        fresh = [node for node in fresh if node.fingerprint not in known]
        print(f"复用上次订阅 {len(previous)} 个节点，优先测活")

    fresh = tcp_prefilter(fresh, cfg)
    public_nodes = tcp_prefilter(public_nodes, cfg)
    nodes = previous + fresh
    deduped_total = len(nodes)

    if not nodes:
        print("没有采到任何节点，检查 config.yaml 里的 sources")
        return 1

    max_nodes = int((cfg.get("probe") or {}).get("max_nodes", 800))
    # 旧节点不能把配额吃光，否则新节点永远没机会；有历史池时放宽，池里都是验证过的
    reuse_limit = max(40, max_nodes // 2) if pool_nodes else max(20, max_nodes // 5)
    if len(previous) > reuse_limit:
        print(f"旧节点超过上限 {reuse_limit}，只保留前 {reuse_limit} 个")
        previous = previous[:reuse_limit]
        nodes = previous + fresh
        deduped_total = len(nodes)
    if len(nodes) > max_nodes:
        # 上次的节点优先占配额，新节点只用剩下的
        budget = max(0, max_nodes - len(previous))
        nodes = previous + fresh[:budget]
        print(f"截断到前 {max_nodes} 个节点（旧节点 {len(previous)} / 新节点 {min(budget, len(fresh))}）")

    public_alive: list[Node] = public_nodes
    if skip_probe:
        candidates = nodes
        print("== 跳过测活（--no-probe），全部节点进备用组 ==")
        video: list[Node] = []
        web: list[Node] = []
        backup = nodes[: int((cfg.get("output") or {}).get("backup_group_size", 30))]
    else:
        ready, binary = kernel_ready(cfg)
        if not ready:
            print(binary)
            return 2
        candidates = await probe_nodes(nodes, binary, cfg.get("probe") or {})

        # 累积式维护：通过的清零失败计数，未通过的累加，连续失败达上限才淘汰。
        # 必须放在“没可用节点就退出”之前，否则全灭的那轮不会记账。
        passed = {node.fingerprint: node for node in candidates}
        limit = int((cfg.get("output") or {}).get("pool_fail_limit", 3))
        entries: dict[str, dict[str, Any]] = {}
        for node in previous:
            key = node.fingerprint
            if key in passed:
                entries[key] = {"fails": 0, "node": asdict(passed[key])}
            else:
                nxt = pool_fails.get(key, 0) + 1
                if nxt < limit:
                    entries[key] = {"fails": nxt, "node": asdict(node)}
        for key, node in passed.items():
            entries.setdefault(key, {"fails": 0, "node": asdict(node)})
        save_pool(cfg, entries)
        print(f"历史池：保留 {len(entries)} 个（连续失败 {limit} 轮淘汰）")

        if not candidates:
            print("测活后没有可用节点")
            return 3
        # 备注里猜不出国旗的裸 IP 节点用 IP 归属补地区，亚洲优先排序才排得动
        filled = await detect_ip_regions(candidates)
        if filled:
            print(f"裸 IP 地区反查补全 {filled} 个")
        video, web, backup = split_groups(candidates, cfg)

        if public_nodes:
            # 公共代理单独测活：不计入历史池，参数见 proxy_probe_cfg
            public_alive = await probe_nodes(
                public_nodes, binary, proxy_probe_cfg(cfg)
            )
            # 公共代理没有备注，靠节点自己访问 cloudflare trace 拿出口国家来命名
            await detect_regions(public_alive)
            located = sum(1 for node in public_alive if node.country)
            print(
                f"公共代理可用 {len(public_alive)} / {len(public_nodes)} 个"
                f"（识别地区 {located} 个）"
            )

    config = build_config(video, web, backup, cfg)
    summary = {
        "updated_at": now_iso(),
        "collected": len(collected),
        "deduped": deduped_total,
        "reused": len(previous),
        "alive": len(candidates),
        "video": len(video),
        "web": len(web),
        "backup": len(backup),
        "public": len(public_alive),
        "protocols": _protocol_stats(video + web + backup),
    }
    if mode == "nodes":
        # 公共代理交给独立的 proxies workflow，这里连 socks5.yaml 都不碰
        write_outputs(config, summary, cfg)
    else:
        # 公共代理只出现在独立订阅里，主订阅不带任何 socks5 节点
        write_outputs(config, summary, cfg, build_proxy_config(public_alive, cfg))

    print("== 结果 ==")
    print(f"  采集 {summary['collected']} / 去重 {summary['deduped']} / 存活 {summary['alive']}")
    print(f"  视频组 {summary['video']} / GitHub 组 {summary['web']} / 备用 {summary['backup']}")
    print(f"  公共代理 {summary['public']} 个（只进独立订阅 socks5.yaml）")
    print(f"  协议分布 {summary['protocols']}")
    return 0


async def run_proxies(cfg: dict[str, Any]) -> int:
    """只跑公共 SOCKS5：采集 → TCP 预筛 → 测活 → 反查地区 → 写 socks5.yaml。
    完全独立于主订阅（不读历史池、不加历史池、不碰 clash.yaml / pool.json）。"""
    print("== 采集公共代理 ==")
    collected = await collect_all(cfg, "", with_nodes=False, with_proxies=True)
    nodes = dedupe(interleave_by_source(collected))
    print(f"采集 {len(collected)} 个，去重后 {len(nodes)} 个")
    if not nodes:
        print("没有采到公共代理，检查 config.yaml 里的 sources.proxy_pools")
        return 1

    nodes = tcp_prefilter(nodes, cfg)
    ready, binary = kernel_ready(cfg)
    if not ready:
        print(binary)
        return 2

    # 免费 socks5 抖动大，参数见 proxy_probe_cfg
    alive = await probe_nodes(nodes, binary, proxy_probe_cfg(cfg))
    await detect_regions(alive)
    # trace 都打不通的几个用 server IP 归属兜底，免得名字只剩 🌐
    filled = await detect_ip_regions(alive)
    print(
        f"  可用 {len(alive)} / {len(nodes)} 个"
        f"（识别地区 {sum(1 for node in alive if node.country)} 个，其中 IP 兜底 {filled} 个）"
    )

    summary = {
        "updated_at": now_iso(),
        "collected": len(collected),
        "deduped": len(nodes),
        "public": len(alive),
        "protocols": _protocol_stats(alive),
    }
    write_outputs(None, summary, cfg, build_proxy_config(alive, cfg), summary)
    return 0


def proxy_probe_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    """公共代理的测活参数：免费 socks5 抖动大，放宽延迟上限与成功率下限；
    测速上限压小（这类代理普遍在 1Mbps 以下，没必要把整份文件拖完）。"""
    probe_cfg = dict(cfg.get("probe") or {})
    probe_cfg.update(
        {
            "rounds": 2,
            "speed_url": "",
            "max_delay_ms": 4000,
            "min_success_rate": 0.5,
            # 免费 socks5 大多在 0.5Mbps 上下，5 秒窗口只够下几十 KB，
            # 时间放宽到 6 秒、阈值降到 0.15 才能测出数而不是一片 `-`
            "speed_seconds": 6,
            "speed_min_seconds": 2.5,
            "speed_max_bytes": 1_500_000,
            "speed_abort_below_mbps": 0.15,
        }
    )
    return probe_cfg


def _protocol_stats(nodes: list[Node]) -> dict[str, int]:
    stats: dict[str, int] = {}
    for node in nodes:
        stats[node.type] = stats.get(node.type, 0) + 1
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公益节点抓取与测活流水线")
    parser.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    parser.add_argument(
        "--no-probe", action="store_true", help="跳过测活，仅采集并生成订阅"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--skip-proxies", action="store_true", help="只跑主节点，不碰公共 SOCKS5"
    )
    group.add_argument(
        "--only-proxies", action="store_true", help="只跑公共 SOCKS5，输出 socks5.yaml"
    )
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))
    mode = "proxies" if args.only_proxies else ("nodes" if args.skip_proxies else "all")
    return asyncio.run(run(cfg, args.no_probe, mode))


if __name__ == "__main__":
    sys.exit(main())
