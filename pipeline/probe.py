from __future__ import annotations

import asyncio
import ipaddress
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

from .models import Node, guess_flag


def find_mihomo(cfg: dict[str, Any]) -> str | None:
    candidates = [
        cfg.get("mihomo_bin"),
        os.environ.get("MIHOMO_BIN"),
        "./mihomo",
        "./mihomo.exe",
        "bin/mihomo",
        "bin/mihomo.exe",
    ]
    for item in candidates:
        if not item:
            continue
        path = Path(item)
        if path.is_file():
            return str(path.resolve())
        found = shutil.which(item)
        if found:
            return found
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MihomoProbe:
    """用一个 mihomo 内核完成测活和测速，避免为每个节点起进程。"""

    def __init__(self, nodes: list[Node], binary: str, workdir: Path):
        self.nodes = nodes
        self.binary = binary
        self.workdir = workdir
        self.mixed_port = _free_port()
        self.api_port = _free_port()
        self.api = f"http://127.0.0.1:{self.api_port}"
        self.config_path = workdir / "probe.yaml"
        self.process: subprocess.Popen | None = None
        self.client: httpx.AsyncClient | None = None
        self.errors: dict[str, int] = {}
        self.last_bytes = 0  # 上一次测速实际下载的字节数，用来观察流量消耗
        self.last_selected = False  # 上次测速是否成功切到节点（切不上说明节点已死）
        for index, node in enumerate(nodes, start=1):
            node.name = f"n{index:04d}"
        self.alive: list[Node] = []

    def _write_config(self, nodes: list[Node]) -> None:
        config = {
            "mixed-port": self.mixed_port,
            "mode": "global",
            "log-level": "silent",
            "allow-lan": False,
            "external-controller": f"127.0.0.1:{self.api_port}",
            "proxies": [node.to_clash() for node in nodes],
            "profile": {"store-selected": False, "store-fake-ip": False},
            "dns": {"enable": False},
        }
        self.config_path.write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    def _check_config(self) -> tuple[bool, str]:
        try:
            result = subprocess.run(
                [self.binary, "-t", "-f", str(self.config_path), "-d", str(self.workdir)],
                capture_output=True,
                text=True,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            return False, "配置校验超时"
        output = (result.stdout or "") + (result.stderr or "")
        return result.returncode == 0, output.strip()

    def _filter_valid(self, nodes: list[Node]) -> list[Node]:
        """二分定位无法被内核加载的节点，逐个剔除。"""
        if not nodes:
            return []
        self._write_config(nodes)
        ok, output = self._check_config()
        if ok:
            return nodes
        if len(nodes) == 1:
            node = nodes[0]
            print(f"  [丢弃] {node.type} {node.server}:{node.port} 配置非法")
            return []
        middle = len(nodes) // 2
        return self._filter_valid(nodes[:middle]) + self._filter_valid(nodes[middle:])

    async def __aenter__(self) -> "MihomoProbe":
        self.alive = self._filter_valid(self.nodes)
        if not self.alive:
            raise RuntimeError("所有节点都无法生成合法配置")
        self._write_config(self.alive)
        self.process = subprocess.Popen(
            [self.binary, "-d", str(self.workdir), "-f", str(self.config_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0))
        for _ in range(60):
            try:
                resp = await self.client.get(f"{self.api}/version")
                if resp.status_code == 200:
                    return self
            except Exception:
                pass
            await asyncio.sleep(0.5)
        self._kill()
        raise RuntimeError("mihomo 内核启动超时")

    async def __aexit__(self, *args: Any) -> None:
        if self.client:
            await self.client.aclose()
        self._kill()

    def _kill(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()

    async def delay(self, name: str, url: str, timeout_ms: int) -> float | None:
        assert self.client
        try:
            resp = await self.client.get(
                f"{self.api}/proxies/{quote(name, safe='')}/delay",
                params={"url": url, "timeout": timeout_ms},
            )
        except Exception as exc:
            self._count_error(type(exc).__name__)
            return None
        if resp.status_code != 200:
            try:
                reason = str(resp.json().get("message", "")).strip()[:60]
            except Exception:
                reason = ""
            self._count_error(reason or f"HTTP {resp.status_code}")
            return None
        value = resp.json().get("delay")
        return float(value) if value else None

    def _count_error(self, reason: str) -> None:
        self.errors[reason] = self.errors.get(reason, 0) + 1

    async def select(self, name: str) -> bool:
        assert self.client
        try:
            resp = await self.client.put(
                f"{self.api}/proxies/GLOBAL", json={"name": name}
            )
            return resp.status_code in (200, 204)
        except Exception:
            return False

    async def speed(
        self, name: str, url: str, max_seconds: float, max_bytes: int,
        min_seconds: float = 0.0, abort_below_mbps: float = 0.0,
    ) -> float:
        """把全局出口切到目标节点，经本地混合端口下载，返回 Mbps。

        慢节点没必要下满整份文件：跑满 min_seconds 后若估算速度仍低于
        abort_below_mbps 就提前收手，只消耗几十 KB（测速文件是花钱的流量）。"""
        self.last_bytes = 0  # 先清零，否则切节点/HTTP 报错提前返回时会读到上一次的字节数
        self.last_selected = await self.select(name)
        if not self.last_selected:
            return 0.0
        proxy = f"http://127.0.0.1:{self.mixed_port}"
        total = 0
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                proxy=proxy,
                # 连上之后按 max_seconds 限读；connect 放宽到 10 秒，
                # 否则 RTT 1 秒以上的免费 socks5 光 TLS 握手就超时，永远测不出速度
                timeout=httpx.Timeout(connect=10.0, read=max_seconds, write=10.0, pool=10.0),
                follow_redirects=True,
                # 不少免费 socks5 会做 TLS 中间人（自签/改写证书），校验一开就整批 0 字节
                verify=False,
            ) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        return 0.0
                    # 拿到响应头才开始计时：经 socks5 上游时握手和首字节能吃掉好几秒，
                    # 算进吞吐窗口会把慢节点的下载时间挤没，全都测成 0 字节
                    started = time.monotonic()
                    # 用 aiter_raw + 小块：慢节点上 64KB 攒不满就永远 yield 不出来，
                    # 会被误判成 0 字节（免费 socks5 大量如此，实测都是 0.1Mbps 上下）
                    async for chunk in resp.aiter_raw(8192):
                        total += len(chunk)
                        elapsed = time.monotonic() - started
                        if elapsed >= max_seconds or total >= max_bytes:
                            break
                        if (
                            abort_below_mbps > 0
                            and elapsed >= min_seconds
                            and total >= 64 * 1024
                            and total * 8 / elapsed / 1_000_000 < abort_below_mbps
                        ):
                            break
        except Exception:
            pass
        elapsed = max(time.monotonic() - started, 0.001)
        self.last_bytes = total
        if total < 64 * 1024:
            return 0.0
        return total * 8 / elapsed / 1_000_000


async def probe_nodes(nodes: list[Node], binary: str, cfg: dict[str, Any]) -> list[Node]:
    """延迟多轮 → 筛选 → GitHub 可达 → 吞吐测速。"""
    rounds = int(cfg.get("rounds", 3))
    timeout_ms = int(cfg.get("timeout_ms", 5000))
    latency_url = cfg.get("latency_url", "https://www.gstatic.com/generate_204")
    github_url = cfg.get("github_url", "https://github.com")
    concurrency = int(cfg.get("concurrency", 32))
    sem = asyncio.Semaphore(concurrency)
    workdir = Path(tempfile.mkdtemp(prefix="mihomo-probe-"))

    async with MihomoProbe(nodes, binary, workdir) as probe:
        nodes = probe.alive
        print(f"[1/3] 延迟测试：{len(nodes)} 个节点 × {rounds} 轮")

        for round_index in range(rounds):
            async def one(node: Node) -> None:
                async with sem:
                    value = await probe.delay(node.name, latency_url, timeout_ms)
                node.rounds_tested += 1
                if value is not None:
                    node.latencies.append(value)

            await asyncio.gather(*(one(node) for node in nodes))
            alive = sum(1 for node in nodes if node.latencies)
            print(f"  第 {round_index + 1} 轮完成，累计存活 {alive}")
            if round_index == 0 and alive < len(nodes) / 2:
                top = sorted(probe.errors.items(), key=lambda item: -item[1])[:4]
                for reason, count in top:
                    print(f"    失败原因 {count} 次：{reason}")

        max_delay = float(cfg.get("max_delay_ms", 3000))
        min_rate = float(cfg.get("min_success_rate", 0.6))
        candidates = [
            node
            for node in nodes
            if node.latencies
            and node.delay <= max_delay
            and node.success_rate >= min_rate
        ]
        candidates.sort(key=lambda node: node.delay)
        print(f"  通过延迟与成功率筛选：{len(candidates)} 个")
        if not candidates:
            return []

        print(f"[2/3] GitHub 可达性：{len(candidates)} 个节点")
        gh_sem = asyncio.Semaphore(concurrency)

        async def check_github(node: Node) -> None:
            async with gh_sem:
                value = await probe.delay(node.name, github_url, timeout_ms)
            if value is not None:
                node.github_delays.append(value)

        await asyncio.gather(*(check_github(node) for node in candidates))
        github_ok = sum(1 for node in candidates if node.github_ok)
        print(f"  GitHub 可达：{github_ok} 个")

        speed_url = str(cfg.get("speed_url") or "").strip()
        speed_urls = ([speed_url] if speed_url else []) + [
            str(u).strip() for u in (cfg.get("speed_urls") or []) if str(u).strip()
        ]
        targets = candidates[: int(cfg.get("speed_top_n", 40))]
        if speed_urls and targets:
            speed_seconds = float(cfg.get("speed_seconds", 5))
            speed_bytes = int(cfg.get("speed_max_bytes", 4_000_000))
            min_seconds = float(cfg.get("speed_min_seconds", 1.5))
            abort_below = float(cfg.get("speed_abort_below_mbps", 1.0))
            # 挑目标只需要确认能下，用很小的上限，别为一个 ping 传完整个文件。
            # 只看最快的那个节点容易被单点坑（尤其免费 socks5 常在这一步已经死了），
            # 所以最多换 3 个节点试，挑出第一个真能下的目标。
            probe_bytes = int(cfg.get("speed_probe_bytes", 400_000))
            target = ""
            for pick in targets[:3]:
                for url in speed_urls:
                    probe_ms = await probe.speed(
                        pick.name, url, min(speed_seconds, 3.0), probe_bytes
                    )
                    if probe_ms > 0:
                        target = url
                        break
                if target:
                    break
            if not target:
                print("[3/3] 测速目标全部不可用，跳过吞吐测试")
            else:
                print(f"[3/3] 吞吐测速：{len(targets)} 个节点（目标 {target}）")
                total_bytes = 0
                for index, node in enumerate(targets, start=1):
                    node.speed_mbps = await probe.speed(
                        node.name,
                        target,
                        speed_seconds,
                        speed_bytes,
                        min_seconds,
                        abort_below,
                    )
                    node.speed_tested = probe.last_selected
                    total_bytes += probe.last_bytes
                    print(
                        f"  {index}/{len(targets)} {node.type} {node.server}:{node.port} "
                        f"{node.delay:.0f}ms {node.speed_mbps:.2f}Mbps "
                        f"{probe.last_bytes / 1024:.0f}KB"
                    )
                print(f"  测速共下载 {total_bytes / 1024 / 1024:.1f}MB")
    return candidates


TRACE_URLS = (
    "https://www.cloudflare.com/cdn-cgi/trace",
    # 不少公共代理 TLS 不通但明文能过，https 失败时退回 http 再试一次
    "http://cp.cloudflare.com/cdn-cgi/trace",
    # 有的节点只对 1.1.1.1 的证书链放行，cloudflare.com 反而不通
    "https://1.1.1.1/cdn-cgi/trace",
)

# trace 全不通时的兜底：明文接口直接返回两位国家码（免费额度 45 次/分钟，只能小并发）
GEO_FALLBACK_URL = "http://ip-api.com/line/?fields=countryCode"
GEO_FALLBACK_LIMIT = 20


async def detect_regions(
    nodes: list[Node], concurrency: int = 24, timeout: float = 8.0
) -> None:
    """让节点自己访问 cloudflare trace，取出口国家代码填进 node.country。
    公共 SOCKS5 没有备注可猜国旗，只能靠这个；比裸 IP 查库更准（拿的是真实出口地）。"""
    sem = asyncio.Semaphore(concurrency)
    order = list(TRACE_URLS)  # 上次成功的源提到最前，省下每个节点 8 秒的失败等待

    async def ask(node: Node, url: str) -> str:
        try:
            async with httpx.AsyncClient(
                proxy=f"socks5://{node.server}:{node.port}",
                timeout=httpx.Timeout(timeout, connect=timeout),
                verify=False,
                trust_env=False,
            ) as client:
                resp = await client.get(url)
        except Exception:
            return ""
        for line in resp.text.splitlines():
            if line.startswith("loc="):
                return line[4:].strip().upper()
        return ""

    async def one(node: Node) -> None:
        async with sem:
            for url in order:
                code = await ask(node, url)
                if code:
                    node.country = code
                    if order[0] != url:
                        order.remove(url)
                        order.insert(0, url)
                    return

    await asyncio.gather(*(one(node) for node in nodes))

    # trace 都没通的少数节点再兜底问一次，并发压到 2 免得整批被限流
    missing = [node for node in nodes if not node.country][:GEO_FALLBACK_LIMIT]
    if not missing:
        return
    geo_sem = asyncio.Semaphore(2)

    async def geo(node: Node) -> None:
        async with geo_sem:
            try:
                async with httpx.AsyncClient(
                    proxy=f"socks5://{node.server}:{node.port}",
                    timeout=httpx.Timeout(timeout, connect=timeout),
                    trust_env=False,
                ) as client:
                    resp = await client.get(GEO_FALLBACK_URL)
            except Exception:
                return
        code = resp.text.strip().upper()
        if len(code) == 2 and code.isalpha():
            node.country = code

    await asyncio.gather(*(geo(node) for node in missing))


GEO_BATCH_URL = "http://ip-api.com/batch"


async def detect_ip_regions(nodes: list[Node], timeout: float = 8.0) -> int:
    """给仍然没有地区的裸 IP 节点补上国家代码。

    备注里猜不出国旗的节点不少（每轮约 10%），但它们的 server 就是出口 IP，
    用 ip-api 批量接口一次查完（单批上限 100 个，明文 HTTP 不需要证书）。
    域名/CDN 节点跳过：CDN 边缘 IP 的归属地跟真实出口无关，硬写会误导。"""
    targets: list[Node] = []
    for node in nodes:
        # 只补空缺：备注里已经猜到具体国旗的保持原样，避免 CDN/中转把原有地区顶掉。
        # 注意 guess_flag 对空备注返回的是 🌐（不是空串），所以不能只判断真假。
        if node.country or guess_flag(node.remark) not in ("", "🌐"):
            continue
        try:
            ipaddress.ip_address(node.server)
        except ValueError:
            continue
        targets.append(node)
    if not targets:
        return 0

    filled = 0
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=timeout)
        ) as client:
            for start in range(0, len(targets), 100):
                batch = targets[start : start + 100]
                resp = await client.post(
                    GEO_BATCH_URL,
                    json=[
                        {"query": node.server, "fields": "status,countryCode"}
                        for node in batch
                    ],
                )
                for node, row in zip(batch, resp.json()):
                    code = str((row or {}).get("countryCode") or "").upper()
                    if (row or {}).get("status") == "success" and len(code) == 2:
                        node.country = code
                        filled += 1
    except Exception as exc:
        print(f"  裸 IP 地区反查失败：{type(exc).__name__}")
    return filled


def kernel_ready(cfg: dict[str, Any]) -> tuple[bool, str]:
    binary = find_mihomo(cfg)
    if not binary:
        return False, (
            "未找到 mihomo 内核。把 mihomo 可执行文件放到项目根目录，"
            "或设置环境变量 MIHOMO_BIN 指向它。"
        )
    return True, binary
