from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .models import Node, country_flag, guess_flag

# 分组结构对齐 CM 订阅（subconverter 的 ACL4SSR Online 模板）：
# 自动选择 / 故障转移 / 负载均衡 + CloudFlareCDN 单独一组，其余按服务分流全部汇入节点选择
SELECT_GROUP = "🚀 节点选择"
AUTO_GROUP = "♻️ 自动选择"
FALLBACK_GROUP = "🔯 故障转移"
LOAD_GROUP = "🔮 负载均衡"
CDN_GROUP = "☁️ CloudFlareCDN"
DIRECT_GROUP = "🎯 全球直连"
AD_GROUP = "🛑 全球拦截"
FINAL_GROUP = "🐟 漏网之鱼"
ASIA_GROUP = "🌏 亚洲节点"
ASIA_CODES = ("HK", "TW", "JP", "SG", "KR")

ACL4SSR = "https://raw.githubusercontent.com/ACL4SSR/ACL4SSR/master/Clash"
CMLIU = "https://raw.githubusercontent.com/cmliu/ACL4SSR/main/Clash"
META_RULES = "https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/meta/geo"

# 规则顺序和 CM 订阅一致：Play 商店 → 局域网 / UnBan → 广告拦截
# （BanAD + BanProgramAD + BanEasyListChina，CM 里内联的约 9200 条就是这几份的组合）
# → 各类代理列表 → Steam / GoogleCN / 国内域名 → Cloudflare CDN 段 → GEOIP,CN → 兜底。
# 元组是（规则集名, behavior, 地址, 目标分组）。
RULE_PROVIDERS: list[tuple[str, str, str, str]] = [
    ("PlayStore", "classical", f"{CMLIU}/PlayStore.list", SELECT_GROUP),
    ("LocalAreaNetwork", "classical", f"{ACL4SSR}/LocalAreaNetwork.list", DIRECT_GROUP),
    ("UnBan", "classical", f"{ACL4SSR}/UnBan.list", DIRECT_GROUP),
    ("BanAD", "classical", f"{ACL4SSR}/BanAD.list", AD_GROUP),
    ("BanProgramAD", "classical", f"{ACL4SSR}/BanProgramAD.list", AD_GROUP),
    ("BanEasyListChina", "classical", f"{ACL4SSR}/BanEasyListChina.list", AD_GROUP),
    ("ProxyLite", "classical", f"{ACL4SSR}/ProxyLite.list", SELECT_GROUP),
    ("ProxyMedia", "classical", f"{ACL4SSR}/ProxyMedia.list", SELECT_GROUP),
    ("Telegram", "classical", f"{ACL4SSR}/Telegram.list", SELECT_GROUP),
    ("YouTube", "classical", f"{ACL4SSR}/Ruleset/YouTube.list", SELECT_GROUP),
    ("Netflix", "classical", f"{ACL4SSR}/Ruleset/Netflix.list", SELECT_GROUP),
    ("OpenAi", "classical", f"{ACL4SSR}/Ruleset/OpenAi.list", SELECT_GROUP),
    ("Claude", "classical", f"{CMLIU}/Claude.list", SELECT_GROUP),
    ("Microsoft", "classical", f"{ACL4SSR}/Microsoft.list", SELECT_GROUP),
    ("Apple", "classical", f"{ACL4SSR}/Apple.list", SELECT_GROUP),
    ("GoogleFCM", "classical", f"{ACL4SSR}/Ruleset/GoogleFCM.list", SELECT_GROUP),
    ("SteamCN", "classical", f"{ACL4SSR}/Ruleset/SteamCN.list", DIRECT_GROUP),
    ("GoogleCN", "classical", f"{ACL4SSR}/GoogleCN.list", SELECT_GROUP),
    ("ChinaDomain", "classical", f"{ACL4SSR}/ChinaDomain.list", DIRECT_GROUP),
    ("ChinaCompanyIp", "classical", f"{ACL4SSR}/ChinaCompanyIp.list", DIRECT_GROUP),
    # CM 里 1354 条 IP-CIDR 走 CloudFlareCDN，用 meta-rules-dat 的 cloudflare 段等价替代
    ("CloudflareIP", "ipcidr", f"{META_RULES}/geoip/cloudflare.yaml", CDN_GROUP),
]


def flag_to_code(flag: str) -> str:
    """把国旗 emoji 还原成两位国家代码，例如 🇭🇰 -> HK。"""
    codes = []
    for ch in flag:
        point = ord(ch)
        if 0x1F1E6 <= point <= 0x1F1FF:
            codes.append(chr(point - 0x1F1E6 + ord("A")))
    return "".join(codes)


def assign_names(nodes: list[Node]) -> None:
    """生成可读且唯一的节点名，带国家代码方便区分地区。"""
    used: set[str] = set()
    for node in nodes:
        # 公共代理没有备注可猜，优先用出口 IP 反查出来的国家代码
        flag = country_flag(node.country) or guess_flag(node.remark)
        code = flag_to_code(flag)
        proto = node.type.upper()
        parts = [f"{flag} {code} {proto}".replace("  ", " ").strip()]
        if node.delay:
            parts.append(f"{node.delay:.0f}ms")
        # 固定带吞吐位：测到的写具体值，测过但基本下不动写 <0.1Mbps，没测过写 -
        if node.speed_mbps >= 0.1:
            parts.append(f"{node.speed_mbps:.1f}Mbps")
        elif node.speed_mbps > 0 or node.speed_tested:
            parts.append("<0.1Mbps")
        else:
            parts.append("-")
        base = " | ".join(parts)
        name = base
        index = 2
        while name in used:
            name = f"{base} #{index}"
            index += 1
        used.add(name)
        node.name = name


def is_asia(node: Node) -> bool:
    """出口是否在 HK/TW/JP/SG/KR。公共代理用 country，普通节点靠备注里的国旗。"""
    code = flag_to_code(country_flag(node.country) or guess_flag(node.remark))
    return code in ASIA_CODES


def asia_nodes(nodes: list[Node]) -> list[str]:
    """亚洲节点（HK/TW/JP/SG/KR）的节点名，按延迟升序。国内用户主要从这些节点出去。"""
    picked = [node for node in nodes if is_asia(node)]
    return [node.name for node in sorted(picked, key=lambda n: n.delay or 1e9)]


def _select(name: str, members: list[str]) -> dict[str, Any]:
    return {"name": name, "type": "select", "proxies": members}


def _url_test(name: str, members: list[str], url: str) -> dict[str, Any]:
    return {
        "name": name,
        "type": "url-test",
        "url": url,
        "interval": 300,
        "tolerance": 50,
        "lazy": True,
        "proxies": members,
    }


def _groups(
    names: list[str], test_url: str, asia_names: list[str]
) -> list[dict[str, Any]]:
    # 不能把 CloudFlareCDN 放进节点选择：它的默认成员是漏网之鱼，会形成 CDN → 漏网之鱼 → 节点选择 → CDN 的环
    select_members = [AUTO_GROUP, FALLBACK_GROUP, LOAD_GROUP, "DIRECT"] + names
    if asia_names:
        # 国内用户基本都从亚洲节点出去，放在最前面方便手动切
        select_members.insert(1, ASIA_GROUP)

    groups = [
        _url_test(AUTO_GROUP, names, test_url),
        {
            "name": FALLBACK_GROUP,
            "type": "fallback",
            "url": test_url,
            "interval": 180,
            "proxies": names,
        },
        {
            "name": LOAD_GROUP,
            "type": "load-balance",
            "strategy": "consistent-hashing",
            "url": test_url,
            "interval": 180,
            "proxies": names,
        },
    ]
    if asia_names:
        groups.append(
            {
                "name": ASIA_GROUP,
                "type": "url-test",
                "url": test_url,
                "interval": 180,
                "tolerance": 50,
                "lazy": True,
                "proxies": asia_names,
            }
        )
    groups += [
        # 默认落到漏网之鱼，等价于跟着节点选择走
        _select(
            CDN_GROUP,
            [FINAL_GROUP, SELECT_GROUP, DIRECT_GROUP, AUTO_GROUP, FALLBACK_GROUP, LOAD_GROUP],
        ),
        _select(DIRECT_GROUP, ["DIRECT", SELECT_GROUP, AUTO_GROUP]),
        _select(AD_GROUP, ["REJECT", "DIRECT"]),
        _select(FINAL_GROUP, [SELECT_GROUP, DIRECT_GROUP, AUTO_GROUP]),
        _select(SELECT_GROUP, select_members),
    ]
    return groups


def _providers(mirror: str = "") -> dict[str, Any]:
    providers: dict[str, Any] = {}
    prefix = mirror.rstrip("/") + "/" if mirror else ""
    for name, behavior, url, _ in RULE_PROVIDERS:
        item: dict[str, Any] = {
            "type": "http",
            "behavior": behavior,
            "url": prefix + url,
            "path": f"./ruleset/{name}.yaml" if behavior == "ipcidr" else f"./ruleset/{name}.txt",
            # 一小时更新一次：镜像偶发 TLS 超时会让某个集合为空，短间隔能尽快补上
            "interval": 3600,
            # 不指定 proxy 时内核会按规则给自己的下载请求选出口，
            # 冷启动阶段节点还没准备好，规则集会全部拉取失败，必须钉死直连
            "proxy": "DIRECT",
        }
        # ACL4SSR 的 .list 是纯文本规则，必须声明 format: text，
        # 默认按 yaml 解析会报 "file must have a payload field"，规则集全部为空
        item["format"] = "yaml" if behavior == "ipcidr" else "text"
        providers[name] = item
    return providers


def _base_rules() -> list[str]:
    rules = [f"RULE-SET,{name},{target}" for name, _, _, target in RULE_PROVIDERS]
    rules += ["GEOIP,CN,%s" % DIRECT_GROUP, "MATCH,%s" % FINAL_GROUP]
    return rules


def build_config(
    video: list[Node],
    web: list[Node],
    backup: list[Node],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """主订阅。公共 SOCKS5 不进这份配置，只在 build_proxy_config 生成的独立订阅里出现。"""
    assigned = video + web + backup
    assign_names(assigned)

    probes = cfg.get("probe") or {}
    output = cfg.get("output") or {}
    # 客户端 url-test 用这个目标：走 gstatic 能顺带筛掉「出不了墙」的节点
    test_url = output.get("group_test_url", "http://www.gstatic.com/generate_204")
    mirror = output.get("rule_mirror", "")

    return {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "proxies": [node.to_clash() for node in assigned],
        "proxy-groups": _groups(
            [node.name for node in assigned], test_url, asia_nodes(assigned)
        ),
        "rule-providers": _providers(mirror),
        "rules": _base_rules(),
        "profile": {"store-selected": True},
    }


def build_proxy_config(public: list[Node], cfg: dict[str, Any]) -> dict[str, Any]:
    """公共 SOCKS5 独立订阅，分组和规则与主订阅一致，出口固定为公共代理。
    节点名在这里单独分配（主订阅里已经没有公共代理了）。"""
    probes = cfg.get("probe") or {}
    output = cfg.get("output") or {}
    test_url = output.get("group_test_url", "http://www.gstatic.com/generate_204")
    mirror = output.get("rule_mirror", "")
    assign_names(public)
    # 延迟升序：手动挑节点时第一个基本就是最快的
    names = [
        node.name for node in sorted(public, key=lambda n: n.delay if n.delay else 1e9)
    ]
    config: dict[str, Any] = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": True,
        "proxies": [node.to_clash() for node in public],
        "rule-providers": _providers(mirror),
        "rules": _base_rules(),
        "profile": {"store-selected": True},
    }
    if public:
        config["proxy-groups"] = _groups(names, test_url, asia_nodes(public))
    else:
        # 没有可用节点时退化成全直连，保证订阅地址不会 404 也不会加载失败
        config.pop("rule-providers", None)
        config["rules"] = ["MATCH,DIRECT"]
    return config


def write_outputs(
    config: dict[str, Any] | None,
    summary: dict[str, Any],
    cfg: dict[str, Any],
    proxy_config: dict[str, Any] | None = None,
    proxy_summary: dict[str, Any] | None = None,
) -> None:
    """主订阅和公共代理各自独立写入，传 None 就跳过对应文件
    （拆成两个 workflow 后各自只写自己的产物，避免互相覆盖）。"""
    output = cfg.get("output") or {}
    written: list[str] = []

    if config is not None:
        clash_path = Path(output.get("clash_path", "output/clash.yaml"))
        clash_path.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# 更新时间：{summary['updated_at']}\n"
            f"# 节点 {len(config['proxies'])} 个，分组与规则对齐 CM 订阅（ACL4SSR Online 模板）\n"
            "# 由 pipeline 自动生成，请勿手动修改\n"
        )
        body = yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=10_000)
        clash_path.write_text(header + body, encoding="utf-8")
        written.append(str(clash_path))

        summary_path = Path(output.get("summary_path", "output/summary.json"))
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written.append(str(summary_path))

    if proxy_config is not None:
        proxy_path = Path(output.get("proxy_clash_path", "output/socks5.yaml"))
        proxy_path.parent.mkdir(parents=True, exist_ok=True)
        proxy_header = (
            f"# 更新时间：{(proxy_summary or summary)['updated_at']}\n"
            f"# 公共 SOCKS5 代理 {len(proxy_config.get('proxies') or [])} 个，独立订阅，规则与主订阅一致\n"
            "# 明文转发，不要用于登录、支付等敏感流量\n"
            "# 由 pipeline 自动生成，请勿手动修改\n"
        )
        proxy_body = yaml.safe_dump(
            proxy_config, allow_unicode=True, sort_keys=False, width=10_000
        )
        proxy_path.write_text(proxy_header + proxy_body, encoding="utf-8")
        written.append(str(proxy_path))

        if proxy_summary is not None:
            proxy_summary_path = Path(
                output.get("proxy_summary_path", "output/proxy_summary.json")
            )
            proxy_summary_path.parent.mkdir(parents=True, exist_ok=True)
            proxy_summary_path.write_text(
                json.dumps(proxy_summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            written.append(str(proxy_summary_path))

    print(f"已写入 {'、'.join(written)}")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
