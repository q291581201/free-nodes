from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Node:
    """归一化后的节点，同时保留转回 Clash 配置所需字段。"""

    type: str
    server: str
    port: int
    uuid: str = ""
    password: str = ""
    method: str = ""
    sni: str = ""
    net: str = "tcp"
    path: str = ""
    host: str = ""
    security: str = ""
    flow: str = ""
    client_fingerprint: str = ""
    reality_opts: dict[str, str] = field(default_factory=dict)
    alpn: str = ""
    remark: str = ""
    source: str = ""
    country: str = ""  # 两位国家代码，公共代理靠出口 IP 反查后回填

    # 测活结果
    latencies: list[float] = field(default_factory=list)
    rounds_tested: int = 0
    github_delays: list[float] = field(default_factory=list)
    speed_mbps: float = 0.0
    speed_tested: bool = False  # 是否真跑过吞吐测试（区分「没测」和「测了很慢」）
    name: str = ""

    @property
    def fingerprint(self) -> str:
        credential = self.uuid or self.password
        return f"{self.type}|{self.server.lower()}|{self.port}|{credential}"

    @property
    def delay(self) -> float:
        if not self.latencies:
            return 0.0
        return sum(self.latencies) / len(self.latencies)

    @property
    def success_rate(self) -> float:
        if self.rounds_tested <= 0:
            return 0.0
        return len(self.latencies) / self.rounds_tested

    @property
    def jitter(self) -> float:
        if len(self.latencies) < 2:
            return 0.0
        avg = self.delay
        return (sum((x - avg) ** 2 for x in self.latencies) / len(self.latencies)) ** 0.5

    @property
    def github_ok(self) -> bool:
        return bool(self.github_delays)

    @property
    def github_delay(self) -> float:
        if not self.github_delays:
            return 0.0
        return min(self.github_delays)

    def to_clash(self) -> dict[str, Any]:
        """转成 mihomo/clash 的 proxy 字典。"""
        base: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "server": self.server,
            "port": self.port,
        }
        if self.type == "vmess":
            base.update(
                {
                    "uuid": self.uuid,
                    "alterId": 0,
                    "cipher": "auto",
                    "udp": True,
                }
            )
            if self.security == "tls":
                base["tls"] = True
            if self.sni:
                base["servername"] = self.sni
        elif self.type == "vless":
            base.update({"uuid": self.uuid, "udp": True})
            if self.security in ("tls", "reality"):
                base["tls"] = True
            if self.sni:
                base["servername"] = self.sni
            if self.flow:
                base["flow"] = self.flow
            if self.security == "reality" and self.reality_opts:
                base["reality-opts"] = dict(self.reality_opts)
                if not self.client_fingerprint:
                    base["client-fingerprint"] = "chrome"
            if self.client_fingerprint:
                base["client-fingerprint"] = self.client_fingerprint
        elif self.type == "trojan":
            base.update({"password": self.password, "udp": True})
            if self.sni:
                base["sni"] = self.sni
        elif self.type == "ss":
            base.update({"cipher": self.method, "password": self.password, "udp": True})
        elif self.type == "hysteria2":
            base.update({"password": self.password})
            if self.sni:
                base["sni"] = self.sni
        elif self.type in ("socks5", "http"):
            # 免费公共代理基本都是无认证的，有凭据时一并写回
            base.update({"udp": False})
            if self.uuid:
                base["username"] = self.uuid
            if self.password:
                base["password"] = self.password
        elif self.type == "tuic":
            base.update({"uuid": self.uuid, "password": self.password, "udp": True})
            if self.sni:
                base["sni"] = self.sni

        if self.type not in ("ss", "hysteria2", "tuic", "socks5", "http"):
            base["skip-cert-verify"] = True

        transport = _transport(self)
        if transport:
            base.update(transport)
        return base


def _transport(node: Node) -> dict[str, Any]:
    net = (node.net or "tcp").lower()
    if net in ("ws", "websocket"):
        opts: dict[str, Any] = {"path": node.path or "/"}
        if node.host:
            opts["headers"] = {"Host": node.host}
        return {"network": "ws", "ws-opts": opts}
    if net == "grpc":
        return {"network": "grpc", "grpc-opts": {"grpc-service-name": node.path or ""}}
    if net == "h2":
        opts = {"path": node.path or "/"}
        if node.host:
            opts["host"] = [node.host]
        return {"network": "h2", "h2-opts": opts}
    return {}


FLAG_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")


def country_flag(code: str) -> str:
    """两位国家代码转国旗 emoji，例如 HK -> 🇭🇰；非法输入返回空串。"""
    code = (code or "").upper()
    if len(code) != 2 or not all("A" <= ch <= "Z" for ch in code):
        return ""
    return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in code)

COUNTRY_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("香港", "hongkong", "hong kong", "hk"), "🇭🇰"),
    (("台湾", "taiwan", "tw"), "🇹🇼"),
    (("日本", "japan", "jp", "东京", "大阪"), "🇯🇵"),
    (("新加坡", "singapore", "sg", "狮城"), "🇸🇬"),
    (("韩国", "korea", "kr", "首尔"), "🇰🇷"),
    (("美国", "united states", "usa", "us", "洛杉矶", "圣何塞", "西雅图"), "🇺🇸"),
    (("英国", "united kingdom", "uk", "伦敦"), "🇬🇧"),
    (("德国", "germany", "de", "法兰克福"), "🇩🇪"),
    (("法国", "france", "fr", "巴黎"), "🇫🇷"),
    (("荷兰", "netherlands", "nl"), "🇳🇱"),
    (("俄罗斯", "russia", "ru", "莫斯科"), "🇷🇺"),
    (("加拿大", "canada", "ca"), "🇨🇦"),
    (("澳大利亚", "australia", "au"), "🇦🇺"),
    (("印度", "india", "in"), "🇮🇳"),
    (("土耳其", "turkey", "tr"), "🇹🇷"),
    (("阿联酋", "uae", "ae", "迪拜"), "🇦🇪"),
    (("马来西亚", "malaysia", "my"), "🇲🇾"),
    (("泰国", "thailand", "th"), "🇹🇭"),
    (("越南", "vietnam", "vn"), "🇻🇳"),
    (("巴西", "brazil", "br"), "🇧🇷"),
]


def guess_flag(remark: str) -> str:
    """从备注里猜国旗，猜不到就用通用标记。"""
    if not remark:
        return "🌐"
    found = FLAG_RE.search(remark)
    if found:
        return found.group(0)
    lowered = remark.lower()
    for words, flag in COUNTRY_KEYWORDS:
        for word in words:
            if word in lowered:
                return flag
    return "🌐"
