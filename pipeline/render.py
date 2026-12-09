from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .models import Node, guess_flag

SELECT_GROUP = "🚀 节点选择"
VIDEO_GROUP = "📺 视频"
GITHUB_GROUP = "🐙 GitHub"
AI_GROUP = "🤖 AI 服务"
BACKUP_GROUP = "♻️ 备用"


def assign_names(nodes: list[Node]) -> None:
    """生成可读且唯一的节点名，客户端里一眼能看出延迟和吞吐。"""
    used: set[str] = set()
    for node in nodes:
        flag = guess_flag(node.remark)
        proto = node.type.upper()
        parts = [f"{flag} {proto}"]
        if node.delay:
            parts.append(f"{node.delay:.0f}ms")
        if node.speed_mbps >= 0.1:
            parts.append(f"{node.speed_mbps:.1f}M")
        base = " | ".join(parts)
        name = base
        index = 2
        while name in used:
            name = f"{base} #{index}"
            index += 1
        used.add(name)
        node.name = name


def build_config(
    video: list[Node], web: list[Node], backup: list[Node], cfg: dict[str, Any]
) -> dict[str, Any]:
    assigned = video + web + backup
    assign_names(assigned)

    probes = cfg.get("probe") or {}
    output = cfg.get("output") or {}
    latency_url = probes.get("latency_url", "https://www.gstatic.com/generate_204")

    groups: list[dict[str, Any]] = []
    selected = [
        name
        for name, items in (
            (VIDEO_GROUP, video),
            (GITHUB_GROUP, web),
            (AI_GROUP, web or video or backup),
            (BACKUP_GROUP, backup),
        )
        if items
    ]
    groups.append(
        {
            "name": SELECT_GROUP,
            "type": "select",
            "proxies": selected + ["DIRECT"],
        }
    )
    if video:
        groups.append(
            {
                "name": VIDEO_GROUP,
                "type": "url-test",
                "url": "https://www.youtube.com/generate_204",
                "interval": 300,
                "tolerance": 80,
                "proxies": [node.name for node in video],
            }
        )
    if web:
        groups.append(
            {
                "name": GITHUB_GROUP,
                "type": "fallback",
                "url": probes.get("github_url", "https://github.com"),
                "interval": 300,
                "proxies": [node.name for node in web],
            }
        )
    ai_nodes = (web or video or backup)[:10]
    if ai_nodes:
        groups.append(
            {
                "name": AI_GROUP,
                "type": "select",
                "proxies": [node.name for node in ai_nodes],
            }
        )
    if backup:
        groups.append(
            {
                "name": BACKUP_GROUP,
                "type": "url-test",
                "url": latency_url,
                "interval": 300,
                "tolerance": 100,
                "proxies": [node.name for node in backup],
            }
        )

    video_target = VIDEO_GROUP if video else SELECT_GROUP
    github_target = GITHUB_GROUP if web else SELECT_GROUP
    ai_target = AI_GROUP if ai_nodes else SELECT_GROUP

    rules = [
        "DOMAIN-SUFFIX,github.com,%s" % github_target,
        "DOMAIN-SUFFIX,githubusercontent.com,%s" % github_target,
        "DOMAIN-SUFFIX,githubassets.com,%s" % github_target,
        "DOMAIN-SUFFIX,github.io,%s" % github_target,
        "DOMAIN-SUFFIX,ghcr.io,%s" % github_target,
        "DOMAIN-SUFFIX,openai.com,%s" % ai_target,
        "DOMAIN-SUFFIX,chatgpt.com,%s" % ai_target,
        "DOMAIN-SUFFIX,anthropic.com,%s" % ai_target,
        "DOMAIN-SUFFIX,claude.ai,%s" % ai_target,
        "DOMAIN-SUFFIX,gemini.google.com,%s" % ai_target,
        "DOMAIN-SUFFIX,aistudio.google.com,%s" % ai_target,
        "DOMAIN-KEYWORD,youtube,%s" % video_target,
        "DOMAIN-SUFFIX,googlevideo.com,%s" % video_target,
        "DOMAIN-SUFFIX,ytimg.com,%s" % video_target,
        "DOMAIN-SUFFIX,ggpht.com,%s" % video_target,
        "DOMAIN-SUFFIX,netflix.com,%s" % video_target,
        "DOMAIN-SUFFIX,nflxvideo.net,%s" % video_target,
        "DOMAIN-SUFFIX,disneyplus.com,%s" % video_target,
        "DOMAIN-SUFFIX,bahamut.com.tw,%s" % video_target,
        "DOMAIN-SUFFIX,telegram.org,%s" % SELECT_GROUP,
        "DOMAIN-SUFFIX,t.me,%s" % SELECT_GROUP,
        "DOMAIN-SUFFIX,telesco.pe,%s" % SELECT_GROUP,
        "IP-CIDR,91.108.4.0/22,%s,no-resolve" % SELECT_GROUP,
        "IP-CIDR,91.108.8.0/22,%s,no-resolve" % SELECT_GROUP,
        "IP-CIDR,91.108.16.0/22,%s,no-resolve" % SELECT_GROUP,
        "IP-CIDR,91.108.56.0/22,%s,no-resolve" % SELECT_GROUP,
        "IP-CIDR,149.154.160.0/20,%s,no-resolve" % SELECT_GROUP,
        "IP-CIDR,185.76.151.0/24,%s,no-resolve" % SELECT_GROUP,
        "GEOIP,CN,DIRECT",
        "MATCH,%s" % SELECT_GROUP,
    ]

    return {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "proxies": [node.to_clash() for node in assigned],
        "proxy-groups": groups,
        "rules": rules,
        "profile": {"store-selected": True},
    }


def write_outputs(
    config: dict[str, Any],
    summary: dict[str, Any],
    cfg: dict[str, Any],
) -> None:
    output = cfg.get("output") or {}
    clash_path = Path(output.get("clash_path", "output/clash.yaml"))
    summary_path = Path(output.get("summary_path", "output/summary.json"))
    clash_path.parent.mkdir(parents=True, exist_ok=True)

    header = (
        f"# 更新时间：{summary['updated_at']}\n"
        f"# 视频组 {summary['video']} 个 / GitHub 组 {summary['web']} 个 / "
        f"备用 {summary['backup']} 个\n"
        "# 由 pipeline 自动生成，请勿手动修改\n"
    )
    body = yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=10_000)
    clash_path.write_text(header + body, encoding="utf-8")

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已写入 {clash_path} 与 {summary_path}")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
