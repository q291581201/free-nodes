from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .models import Node, guess_flag

SELECT_GROUP = "🚀 节点选择"
AUTO_GROUP = "♻️ 自动选择"
MANUAL_GROUP = "☑️ 手动切换"
HK_GROUP = "🇭🇰 香港节点"
US_GROUP = "🇺🇲 美国节点"
YOUTUBE_GROUP = "📹 油管视频"
NETFLIX_GROUP = "🎥 奈飞视频"
MEDIA_GROUP = "🌍 国外媒体"
TELEGRAM_GROUP = "📲 电报信息"
AI_GROUP = "🤖 OpenAi"
MICROSOFT_GROUP = "Ⓜ️ 微软服务"
APPLE_GROUP = "🍎 苹果服务"
FCM_GROUP = "📢 谷歌FCM"
DIRECT_GROUP = "🎯 全球直连"
AD_GROUP = "🛑 全球拦截"
CLEAN_GROUP = "🍃 应用净化"
FINAL_GROUP = "🐟 漏网之鱼"
PUBLIC_GROUP = "🌐 公共代理"

# ACL4SSR 规则集，行为均为 classical；国内拉取失败时 mihomo 会把该集合视为空，
# 后续的 GEOIP,CN 与 MATCH 仍能兜底，不会导致配置加载失败。
RULE_PROVIDERS: list[tuple[str, str, str]] = [
    ("PlayStore", "https://raw.githubusercontent.com/cmliu/ACL4SSR/refs/heads/main/Clash/PlayStore.list", SELECT_GROUP),
    ("LocalAreaNetwork", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/LocalAreaNetwork.list", DIRECT_GROUP),
    ("UnBan", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/UnBan.list", DIRECT_GROUP),
    ("BanAD", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/BanAD.list", AD_GROUP),
    ("BanProgramAD", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/BanProgramAD.list", CLEAN_GROUP),
    ("GoogleFCM", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Ruleset/GoogleFCM.list", FCM_GROUP),
    ("GoogleCN", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/GoogleCN.list", SELECT_GROUP),
    ("SteamCN", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Ruleset/SteamCN.list", DIRECT_GROUP),
    ("Microsoft", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Microsoft.list", MICROSOFT_GROUP),
    ("Apple", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Apple.list", APPLE_GROUP),
    ("Telegram", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Telegram.list", TELEGRAM_GROUP),
    ("OpenAi", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Ruleset/OpenAi.list", AI_GROUP),
    ("Claude", "https://raw.githubusercontent.com/cmliu/ACL4SSR/main/Clash/Claude.list", AI_GROUP),
    ("YouTube", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Ruleset/YouTube.list", YOUTUBE_GROUP),
    ("Netflix", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/Ruleset/Netflix.list", NETFLIX_GROUP),
    ("ProxyMedia", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/ProxyMedia.list", MEDIA_GROUP),
    ("ProxyLite", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/ProxyLite.list", SELECT_GROUP),
    ("ChinaDomain", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/ChinaDomain.list", DIRECT_GROUP),
    ("ChinaCompanyIp", "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash/ChinaCompanyIp.list", DIRECT_GROUP),
]

# 模板里靠节点名匹配地区，这里改成解析国旗反推出的 ISO 代码，更不容易误判
REGION_GROUPS = {"HK": HK_GROUP, "US": US_GROUP}


def flag_to_code(flag: str) -> str:
    """把国旗 emoji 还原成两位国家代码，例如 🇭🇰 -> HK。"""
    codes = []
    for ch in flag:
        point = ord(ch)
        if 0x1F1E6 <= point <= 0x1F1FF:
            codes.append(chr(point - 0x1F1E6 + ord("A")))
    return "".join(codes)


def assign_names(nodes: list[Node]) -> None:
    """生成可读且唯一的节点名，带国家代码方便地区分组。"""
    used: set[str] = set()
    for node in nodes:
        flag = guess_flag(node.remark)
        code = flag_to_code(flag)
        proto = node.type.upper()
        parts = [f"{flag} {code} {proto}".replace("  ", " ").strip()]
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


def _select(name: str, members: list[str]) -> dict[str, Any]:
    return {"name": name, "type": "select", "proxies": members}


def build_config(
    video: list[Node],
    web: list[Node],
    backup: list[Node],
    cfg: dict[str, Any],
    public: list[Node] | None = None,
) -> dict[str, Any]:
    public = public or []
    assigned = video + web + backup
    # 一起命名，避免公共代理和主节点重名
    assign_names(assigned + public)

    probes = cfg.get("probe") or {}
    latency_url = probes.get("latency_url", "http://cp.cloudflare.com/generate_204")

    by_region: dict[str, list[str]] = {}
    for node in assigned:
        code = flag_to_code(guess_flag(node.remark))
        if code in REGION_GROUPS:
            by_region.setdefault(code, []).append(node.name)

    groups: list[dict[str, Any]] = []
    if MANUAL_GROUP:
        groups.append(_select(MANUAL_GROUP, [node.name for node in assigned]))
    groups.append(
        {
            "name": AUTO_GROUP,
            "type": "url-test",
            "url": latency_url,
            "interval": 300,
            "tolerance": 50,
            "lazy": True,
            "proxies": [node.name for node in assigned],
        }
    )

    region_members: list[str] = []
    for code, group_name in REGION_GROUPS.items():
        members = by_region.get(code) or []
        if not members:
            continue
        groups.append(
            {
                "name": group_name,
                "type": "load-balance",
                "url": latency_url,
                "interval": 300,
                "strategy": "consistent-hashing",
                "lazy": True,
                "proxies": members,
            }
        )
        region_members.append(group_name)

    # 公共代理单独成组：明文转发，不混进自动选择的 url-test，也不进地区组，
    # 只能在 🚀 节点选择 里手动切过去
    if public:
        groups.append(
            {
                "name": PUBLIC_GROUP,
                "type": "url-test",
                "url": latency_url,
                "interval": 300,
                "tolerance": 100,
                "lazy": True,
                "proxies": [node.name for node in public],
            }
        )

    select_members = [AUTO_GROUP] + region_members + [MANUAL_GROUP, "DIRECT"]
    if public:
        select_members.append(PUBLIC_GROUP)
    groups.append(_select(SELECT_GROUP, select_members))

    ai_members = [SELECT_GROUP, AUTO_GROUP]
    if US_GROUP in region_members:
        ai_members.insert(0, US_GROUP)
    ai_members += [MANUAL_GROUP, "DIRECT"]

    groups += [
        _select(YOUTUBE_GROUP, [SELECT_GROUP, AUTO_GROUP, MANUAL_GROUP, "DIRECT"]),
        _select(NETFLIX_GROUP, [SELECT_GROUP, AUTO_GROUP, MANUAL_GROUP, "DIRECT"]),
        _select(MEDIA_GROUP, [SELECT_GROUP, AUTO_GROUP, DIRECT_GROUP]),
        _select(TELEGRAM_GROUP, [SELECT_GROUP, DIRECT_GROUP]),
        _select(AI_GROUP, ai_members),
        _select(MICROSOFT_GROUP, [DIRECT_GROUP, SELECT_GROUP, AUTO_GROUP]),
        _select(APPLE_GROUP, [SELECT_GROUP, DIRECT_GROUP]),
        _select(FCM_GROUP, [SELECT_GROUP, AUTO_GROUP, DIRECT_GROUP]),
        _select(DIRECT_GROUP, ["DIRECT", SELECT_GROUP, AUTO_GROUP]),
        _select(AD_GROUP, ["REJECT", "DIRECT"]),
        _select(CLEAN_GROUP, ["REJECT", "DIRECT"]),
        _select(FINAL_GROUP, [SELECT_GROUP, DIRECT_GROUP, AUTO_GROUP]),
    ]

    providers = {
        name: {
            "type": "http",
            "behavior": "classical",
            "url": url,
            "path": f"./ruleset/{name}.yaml",
            "interval": 86400,
        }
        for name, url, _ in RULE_PROVIDERS
    }

    rules = [f"RULE-SET,{name},{target}" for name, _, target in RULE_PROVIDERS]
    rules += ["GEOIP,CN,%s" % DIRECT_GROUP, "MATCH,%s" % FINAL_GROUP]

    return {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "proxies": [node.to_clash() for node in assigned + public],
        "proxy-groups": groups,
        "rule-providers": providers,
        "rules": rules,
        "profile": {"store-selected": True},
    }


def build_proxy_config(public: list[Node], cfg: dict[str, Any]) -> dict[str, Any]:
    """公共 SOCKS5 单独成一份订阅，只想挂代理时导入这一份即可。
    节点名沿用 build_config 里分配好的，所以要在 build_config 之后调用。"""
    probes = cfg.get("probe") or {}
    latency_url = probes.get("latency_url", "http://cp.cloudflare.com/generate_204")
    config: dict[str, Any] = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "proxies": [node.to_clash() for node in public],
        "rules": [f"MATCH,{PUBLIC_GROUP}" if public else "MATCH,DIRECT"],
        "profile": {"store-selected": True},
    }
    if public:
        config["proxy-groups"] = [
            {
                "name": PUBLIC_GROUP,
                "type": "url-test",
                "url": latency_url,
                "interval": 300,
                "tolerance": 100,
                "lazy": True,
                "proxies": [node.name for node in public],
            }
        ]
    return config


def write_outputs(
    config: dict[str, Any],
    summary: dict[str, Any],
    cfg: dict[str, Any],
    proxy_config: dict[str, Any] | None = None,
) -> None:
    output = cfg.get("output") or {}
    clash_path = Path(output.get("clash_path", "output/clash.yaml"))
    summary_path = Path(output.get("summary_path", "output/summary.json"))
    clash_path.parent.mkdir(parents=True, exist_ok=True)

    header = (
        f"# 更新时间：{summary['updated_at']}\n"
        f"# 节点 {len(config['proxies'])} 个，分组结构参照 ACL4SSR_Online_MultiCountry\n"
        "# 由 pipeline 自动生成，请勿手动修改\n"
    )
    body = yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=10_000)
    clash_path.write_text(header + body, encoding="utf-8")

    written = str(clash_path)
    if proxy_config is not None:
        proxy_path = Path(output.get("proxy_clash_path", "output/socks5.yaml"))
        proxy_path.parent.mkdir(parents=True, exist_ok=True)
        proxy_header = (
            f"# 更新时间：{summary['updated_at']}\n"
            f"# 公共 SOCKS5 代理 {len(proxy_config['proxies'])} 个，独立订阅\n"
            "# 明文转发，不要用于登录、支付等敏感流量\n"
            "# 由 pipeline 自动生成，请勿手动修改\n"
        )
        proxy_body = yaml.safe_dump(
            proxy_config, allow_unicode=True, sort_keys=False, width=10_000
        )
        proxy_path.write_text(proxy_header + proxy_body, encoding="utf-8")
        written += f"、{proxy_path}"

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已写入 {written} 与 {summary_path}")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
