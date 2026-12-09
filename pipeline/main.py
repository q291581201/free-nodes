"""抓取 → 解析去重 → mihomo 测活 → 生成 Clash 订阅。"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import sys
from itertools import zip_longest
from pathlib import Path
from typing import Any

import yaml

from .collect import collect_all, is_usable
from .models import Node
from .parse import nodes_from_clash
from .probe import kernel_ready, probe_nodes
from .render import build_config, now_iso, write_outputs


CDN_PORTS = {443, 2053, 2083, 2087, 2096, 8443}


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


def interleave_by_source(nodes: list[Node]) -> list[Node]:
    """按来源轮流取，避免单个大源吃掉截断配额。"""
    groups: dict[str, list[Node]] = {}
    for node in nodes:
        groups.setdefault(node.source, []).append(node)
    ordered: list[Node] = []
    for row in zip_longest(*groups.values()):
        ordered.extend(node for node in row if node is not None)
    return ordered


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
        key=lambda node: node.delay,
    )[:backup_size]
    return video, web, backup


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


async def run(cfg: dict[str, Any], skip_probe: bool) -> int:
    print("== 采集 ==")
    collected = await collect_all(cfg, os.environ.get("GITHUB_TOKEN", ""))
    sources = cfg.get("sources") or {}
    if sources.get("cdn_only"):
        before = len(collected)
        collected = [node for node in collected if is_cdn_node(node)]
        print(f"CDN 优先过滤：{before} → {len(collected)} 个（域名 + 443/2053/2083/2087/2096/8443）")
    fresh = dedupe(interleave_by_source(collected))
    print(f"采集 {len(collected)} 条，去重后 {len(fresh)} 个")

    previous = load_previous(cfg)
    if previous:
        known = {node.fingerprint for node in previous}
        fresh = [node for node in fresh if node.fingerprint not in known]
        print(f"复用上次订阅 {len(previous)} 个节点，优先测活")
    nodes = previous + fresh
    deduped_total = len(nodes)

    if not nodes:
        print("没有采到任何节点，检查 config.yaml 里的 sources")
        return 1

    max_nodes = int((cfg.get("probe") or {}).get("max_nodes", 800))
    # 旧节点不能把配额吃光，否则新节点永远没机会
    reuse_limit = max(20, max_nodes // 5)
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
        if not candidates:
            print("测活后没有可用节点")
            return 3
        video, web, backup = split_groups(candidates, cfg)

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
        "protocols": _protocol_stats(video + web + backup),
    }
    write_outputs(config, summary, cfg)

    print("== 结果 ==")
    print(f"  采集 {summary['collected']} / 去重 {summary['deduped']} / 存活 {summary['alive']}")
    print(f"  视频组 {summary['video']} / GitHub 组 {summary['web']} / 备用 {summary['backup']}")
    print(f"  协议分布 {summary['protocols']}")
    return 0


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
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))
    return asyncio.run(run(cfg, args.no_probe))


if __name__ == "__main__":
    sys.exit(main())
