# free-nodes

自动抓取公开分享的免费节点，用 mihomo 内核实测延迟、GitHub 可达性和下载吞吐，过滤后生成 Clash / mihomo 订阅。每 30 分钟更新一次。

## 订阅地址

| 优先级 | 场景 | 地址 |
|---|---|---|
| 1 | 代理可用时（最快） | `https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |
| 2 | raw 不通时首选 | `https://gh.zrfme.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |
| 3 | 前两个都挂时兜底 | `https://gh-proxy.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |

导入方法：Clash Verge → 配置 → 新建 → 类型选「远程」→ 粘贴地址 → 导入。

`raw.githubusercontent.com` 在国内经常连不上，尤其在你手上没有可用节点的时候。这种情况按 2、3 顺序往下换。两个镜像都是即时代理、不落缓存，不会给你旧版本。

镜像都是第三方服务，随时可能失效。如果订阅里出现没见过的节点或规则，先用文件大小和 raw 地址对比，确认内容有没有被改写。

## 订阅内容

三个策略组，按用途分开：

| 分组 | 类型 | 排序依据 |
|---|---|---|
| 📺 视频 | url-test | 下载吞吐，低于 1.5 Mbps 不入组 |
| 🐙 GitHub | fallback | 实测访问 github.com 的延迟 |
| ♻️ 备用 | url-test | 延迟 |

配套规则：GitHub 系列域名走 GitHub 组，YouTube 系列域名走视频组，`GEOIP,CN` 直连，其余默认走节点选择。

节点名格式为 `国旗 协议 | 延迟 | 吞吐`，例如 `🇩🇪 TROJAN | 582ms | 0.2M`。没有吞吐数据说明该节点只做了延迟测试，没排上测速名额。

## 更新机制

GitHub Actions 每 30 分钟跑一次，流程是：采集公开源 → 去重 → mihomo 三轮延迟测试 → GitHub 可达性 → 吞吐测速 → 生成订阅。

结果写入 `output/clash.yaml` 和 `output/summary.json`，后者记录本轮采集数、存活数、各分组数量和协议分布。

上一轮订阅里的节点会被读回来一起重测，避免某个节点这轮没被采集到就直接丢失。

## 可用性预期

- 单次测活通常只有个位数百分比的节点能通过，几百个原始节点筛出几个到几十个是常态
- **测活在境外环境执行**，通过不代表你在国内能连上。跨境线路质量、运营商封锁、UDP 被限速都会让结果不同
- 免费节点寿命以分钟到小时计，随时失效
- 定位是临时查资料、应急备用，不适合长期依赖

## 本地运行

```bash
pip install -r requirements.txt
python -m pipeline
```

需要 mihomo 内核：放在项目根目录，或用 `MIHOMO_BIN` 环境变量指向已有安装（Clash Verge 自带的 `verge-mihomo.exe` 可以直接用）。国内机器本地跑出来的结果更贴近你自己的网络状况。

配置项在 `config.yaml`，实现细节和约定见 `AGENTS.md`。

## 免责

仅抓取网络上公开分享的配置，不含任何破解或付费内容。节点质量与安全性无保证，可用于登录账号、支付等敏感场景的风险需自行评估。请遵守当地法律法规。
