"""统计各采集源产出多少亚洲节点（HK/TW/JP/SG/KR），供决定加源/翻页。

两件事：
1. 逐个源（6 个订阅仓库 + 9 个 TG 频道）统计节点数、亚洲节点数、地区分布；
2. 从所有节点备注里反查 t.me/@频道，验证候选频道里哪几个以亚洲节点为主。

用法：python -m tools.source_stats [--candidates 30]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import yaml

from pipeline.collect import UA, collect_subscriptions, collect_telegram, is_usable
from pipeline.models import Node, guess_flag
from pipeline.render import ASIA_CODES, flag_to_code, now_iso

TME_RE = re.compile(r"(?:t\.me/|@|tg:)([A-Za-z0-9_]{4,32})")


def code_of(node: Node) -> str:
    return flag_to_code(guess_flag(node.remark))


def summarize(nodes: list[Node]) -> tuple[int, int, Counter]:
    codes = Counter(code_of(node) for node in nodes)
    asia = sum(count for code, count in codes.items() if code in ASIA_CODES)
    return len(nodes), asia, codes


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=int, default=30, help="验证多少个候选频道")
    args = parser.parse_args()

    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8")) or {}
    sources = cfg.get("sources") or {}
    subs = sources.get("subscriptions") or []
    channels = [c.lstrip("@") for c in sources.get("telegram") or []]
    pages = int(sources.get("telegram_pages", 1))
    mirror = sources.get("mirror") or ""

    all_nodes: list[Node] = []
    rows: list[tuple[str, int, int, str]] = []

    # 本机走 TUN/代理时偶发 SSL EOF，重试几次能显著减少「整源 0 节点」的假结果。
    # 注意：自己传 transport 会绕过环境变量代理，必须手动把 HTTPS_PROXY 交给它，
    # 否则 t.me 这类直连不通的站点会全部 ConnectTimeout。
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=10.0),
        headers={"User-Agent": UA},
        verify=False,
        follow_redirects=True,
        transport=httpx.AsyncHTTPTransport(retries=3, verify=False, proxy=proxy),
    ) as client:
        print("== 仓库订阅 ==")
        for url in subs:
            nodes = [
                n for n in await collect_subscriptions(client, [url], mirror) if is_usable(n)
            ]
            total, asia, codes = summarize(nodes)
            rows.append((url.rsplit("/", 2)[-2] + "/" + url.rsplit("/", 1)[-1], total, asia,
                         str(codes.most_common(4))))
            all_nodes += nodes
            print(f"  {url} -> {total} 个，亚洲 {asia}")

        print(f"== TG 频道（每频道 {pages} 页）==")
        for channel in channels:
            nodes = [
                n
                for n in await collect_telegram(client, [channel], pages)
                if is_usable(n)
            ]
            total, asia, codes = summarize(nodes)
            rows.append((f"tg:{channel}", total, asia, str(codes.most_common(4))))
            all_nodes += nodes
            print(f"  {channel} -> {total} 个，亚洲 {asia}")

        print("\n== 现有源产出（按亚洲节点数排序）==")
        for name, total, asia, dist in sorted(rows, key=lambda r: -r[2]):
            print(f"  {asia:>3} 亚洲 / {total:>4} 总量  {name}  {dist}")

        # 从备注里反查候选频道
        hits: Counter = Counter()
        for node in all_nodes:
            for name in TME_RE.findall(node.remark or ""):
                if name.lower() not in {c.lower() for c in channels}:
                    hits[name] += 1
        candidates = [name for name, _ in hits.most_common(args.candidates)]
        print(f"\n== 反查到 {len(hits)} 个候选频道，验证前 {len(candidates)} 个 ==")

        verified: list[tuple[str, int, int]] = []
        for name in candidates:
            try:
                nodes = [n for n in await collect_telegram(client, [name], 1) if is_usable(n)]
            except Exception:
                continue
            total, asia, _ = summarize(nodes)
            if total:
                verified.append((name, total, asia))

    print("\n== 候选频道（按亚洲节点数排序，只列前 15）==")
    for name, total, asia in sorted(verified, key=lambda r: -r[2])[:15]:
        print(f"  {asia:>3} 亚洲 / {total:>4} 总量  t.me/s/{name}")

    md = [
        "# 采集源亚洲节点统计",
        "",
        f"- 生成时间：{now_iso()}",
        f"- 反查候选频道 {len(hits)} 个，验证 {len(candidates)} 个",
        "",
        "## 现有源（按亚洲节点数排序）",
        "",
        "| 亚洲 | 总量 | 源 | 地区分布 |",
        "|---|---|---|---|",
    ]
    for name, total, asia, dist in sorted(rows, key=lambda r: -r[2]):
        md.append(f"| {asia} | {total} | {name} | {dist} |")
    md += ["", "## 候选频道", "", "| 亚洲 | 总量 | 频道 |", "|---|---|---|"]
    for name, total, asia in sorted(verified, key=lambda r: -r[2])[:20]:
        md.append(f"| {asia} | {total} | t.me/s/{name} |")
    out = Path("output/source_stats.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
