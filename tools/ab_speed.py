"""一次性 A/B：同一批存活节点分别对「自有 Vercel 锚点」和「speed.cloudflare」测速，
结果写到 output/ab.json，用来判断锚点是否值得那点流量。

用法：python -m tools.ab_speed   （需要在能访问 vercel.app 的网络里跑，比如 Actions）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

import yaml

from pipeline.models import Node
from pipeline.parse import nodes_from_clash
from pipeline.probe import MihomoProbe, kernel_ready
from pipeline.render import now_iso

ANCHOR = "https://free-nodes-speed-anchor.vercel.app/speed.bin"
CLOUDFLARE = "https://speed.cloudflare.com/__down?bytes=10000000"
TOP_N = 10


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fresh", action="store_true", help="不管上次订阅，重新采集并筛一批候选"
    )
    parser.add_argument("--top", type=int, default=TOP_N, help="取多少个最快节点做 A/B")
    parser.add_argument("--seconds", type=float, default=6.0, help="单次测速最长秒数")
    parser.add_argument("--max-bytes", type=int, default=3_000_000, help="单次测速下载上限")
    parser.add_argument(
        "--min-seconds", type=float, default=3.0, help="跑满多久后才允许提前断开"
    )
    parser.add_argument(
        "--abort-mbps", type=float, default=0.05, help="低于该速度才提前断开（0 表示不断）"
    )
    args = parser.parse_args()

    cfg = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8")) or {}
    prev_path = Path((cfg.get("output") or {}).get("clash_path", "output/clash.yaml"))

    if args.fresh:
        from pipeline.collect import collect_all
        from pipeline.main import asia_first, dedupe, interleave_by_source, tcp_prefilter

        print("== 重新采集候选 ==")
        raw = await collect_all(cfg, "")
        nodes = asia_first(dedupe(interleave_by_source(raw)))
        nodes = tcp_prefilter(nodes, cfg)
        limit = int((cfg.get("probe") or {}).get("max_nodes", 300))
        nodes = nodes[:limit]
        print(f"候选 {len(nodes)} 个参与测活")
    else:
        if not prev_path.is_file():
            print(f"缺少 {prev_path}，加 --fresh 重新采集")
            return 1
        nodes = nodes_from_clash(
            yaml.safe_load(prev_path.read_text(encoding="utf-8"))["proxies"], "ab"
        )
    ready, binary = kernel_ready(cfg)
    if not ready:
        print(binary)
        return 2

    probe_cfg = cfg.get("probe") or {}
    latency_url = probe_cfg.get("latency_url", "http://cp.cloudflare.com/generate_204")
    timeout_ms = int(probe_cfg.get("timeout_ms", 5000))
    workdir = Path(tempfile.mkdtemp(prefix="ab-speed-"))
    rows: list[dict[str, Any]] = []

    async with MihomoProbe(nodes, binary, workdir) as probe:
        sem = asyncio.Semaphore(16)

        async def ping(node: Node) -> None:
            async with sem:
                value = await probe.delay(node.name, latency_url, timeout_ms)
            if value is not None:
                node.latencies.append(value)

        await asyncio.gather(*(ping(node) for node in probe.alive))
        alive = sorted(
            (node for node in probe.alive if node.latencies), key=lambda n: n.delay
        )[: args.top]
        print(f"存活取前 {len(alive)} 个节点做 A/B")
        print(
            f"参数：最长 {args.seconds}s / 上限 {args.max_bytes // 1024}KB"
            f" / {args.min_seconds}s 后才允许提前断开 / 阈值 {args.abort_mbps}Mbps"
        )

        for node in alive:
            anchor = await probe.speed(
                node.name, ANCHOR, args.seconds, args.max_bytes,
                args.min_seconds, args.abort_mbps,
            )
            anchor_bytes = probe.last_bytes
            cloud = await probe.speed(
                node.name, CLOUDFLARE, args.seconds, args.max_bytes,
                args.min_seconds, args.abort_mbps,
            )
            cloud_bytes = probe.last_bytes
            rows.append(
                {
                    "name": node.name,
                    "type": node.type,
                    "server": f"{node.server}:{node.port}",
                    "delay": round(node.delay),
                    "anchor_mbps": round(anchor, 2),
                    "anchor_kb": round(anchor_bytes / 1024),
                    "cloudflare_mbps": round(cloud, 2),
                    "cloudflare_kb": round(cloud_bytes / 1024),
                }
            )
            print(
                f"  {node.server}:{node.port} 锚点 {anchor:.2f}Mbps/{anchor_bytes // 1024}KB"
                f"  CF {cloud:.2f}Mbps/{cloud_bytes // 1024}KB"
            )

    result = {"updated_at": now_iso(), "anchor": ANCHOR, "cloudflare": CLOUDFLARE, "rows": rows}
    out = Path((cfg.get("output") or {}).get("ab_path", "output/ab.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
