# free-nodes

[![更新状态](https://github.com/q291581201/free-nodes/actions/workflows/update.yml/badge.svg)](https://github.com/q291581201/free-nodes/actions/workflows/update.yml)

自动抓取公开分享的免费节点，用 mihomo 内核实测延迟、GitHub 可达性和下载吞吐，过滤后生成 Clash / mihomo 订阅。每 30 分钟更新一次。

## 订阅地址

| 优先级 | 场景 | 地址 |
|---|---|---|
| 1 | 代理可用时（最快） | `https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |
| 2 | raw 不通时首选 | `https://gh.zrfme.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |
| 3 | 前两个都挂时兜底 | `https://gh-proxy.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/clash.yaml` |

导入方法：Clash Verge → 配置 → 新建 → 类型选「远程」→ 粘贴地址 → 导入。

公共 SOCKS5 单独成一份订阅，主订阅里不含它们：

| 优先级 | 地址 |
|---|---|
| 1 | `https://raw.githubusercontent.com/q291581201/free-nodes/main/output/socks5.yaml` |
| 2 | `https://gh.zrfme.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/socks5.yaml` |
| 3 | `https://gh-proxy.com/https://raw.githubusercontent.com/q291581201/free-nodes/main/output/socks5.yaml` |

分组和规则与主订阅完全一致，节点全部是公共 SOCKS5：`🚀 节点选择` 里直接列出每个节点（按延迟升序，手动挑即可），`♻️ 自动选择` 会用它们做 url-test。节点名带出口地区，形如 `🇸🇬 SG SOCKS5 | 605ms`（地区是让节点自己访问 Cloudflare 探针反查出来的）。默认不导入就不影响任何流量；可用率约 13%，明文转发，**不要用于登录、支付等敏感流量**。

`raw.githubusercontent.com` 在国内经常连不上，尤其在你手上没有可用节点的时候。这种情况按 2、3 顺序往下换。两个镜像都是即时代理、不落缓存，不会给你旧版本。

镜像都是第三方服务，随时可能失效。如果订阅里出现没见过的节点或规则，先用文件大小和 raw 地址对比，确认内容有没有被改写。

## 订阅内容

分组和规则对齐 CM 系订阅（ACL4SSR Online 模板），核心组如下：

| 分组 | 类型 | 说明 |
|---|---|---|
| 🚀 节点选择 | select | 总入口，默认走自动选择，也可直接指定某个节点 |
| ♻️ 自动选择 | url-test | 全部节点按延迟自动切换 |
| 🔯 故障转移 | fallback | 按顺序优先，当前节点不可用时自动切下一个 |
| 🔮 负载均衡 | load-balance | 同一域名固定走同一节点，分摊流量 |
| 🌏 亚洲节点 | url-test | 只含 HK/TW/JP/SG/KR，有亚洲节点时排在节点选择第二位 |
| ☁️ CloudFlareCDN | select | 命中 Cloudflare IP 段时使用，默认跟随漏网之鱼 |
| 🎯 全球直连 / 🛑 全球拦截 / 🐟 漏网之鱼 | select | 直连、广告拦截、兜底 |

主订阅里**不含任何公共 SOCKS5 节点**：明文代理有隐私风险，单独放在 [`output/socks5.yaml`](#公共-socks5-单独订阅) 里，需要时再导入。

规则和 CM 系订阅一致（ACL4SSR Online 模板）：Play 商店 → 局域网 / UnBan → 广告拦截（BanAD + BanProgramAD + BanEasyListChina 约 7000 条）→ 代理列表 → Steam / GoogleCN / 国内域名 → Cloudflare IP 段 → `GEOIP,CN` 直连 → `MATCH` 兜底，共 21 个 `rule-providers`。规则集默认走 `gh-proxy.com` 镜像、强制 `DIRECT` 拉取、每小时更新，国内客户端首次加载也能拿到；某个集合拉取失败时只影响那一段，`GEOIP,CN` 和兜底规则仍能工作。

节点名格式为 `国旗 国家代码 协议 | 延迟 | 吞吐`，例如 `🇺🇸 US TROJAN | 582ms | 3.4Mbps`；每个节点都带吞吐位，本轮没测到（下载失败或过慢）的显示 `-`。

## 更新机制

GitHub Actions 每 30 分钟跑一次，流程是：采集公开源 → 去重 → mihomo 三轮延迟测试 → GitHub 可达性 → 吞吐测速 → 生成订阅。

主订阅和公共 SOCKS5 由两个独立工作流分别维护（`update.yml` 在 :00/:30，`proxies.yml` 在 :10/:40），各自只提交自己的产物，一路挂了不影响另一路。

吞吐测速目标按 `probe.speed_urls` 顺序回退（speed.cloudflare → cachefly → ovh），先用最快的节点探一轮挑出真正能下载的那个；三个都不通就跳过测速，不会把节点全记成 0Mbps。想要最准的吞吐数据，可以放一个自有静态文件（例如 `https://speed.自己的域名/10mb.bin`，把该子域 CNAME 到 Vercel / OSS 之类静态托管）并加到列表最前面。

结果写入 `output/clash.yaml`、`output/socks5.yaml` 和 `output/summary.json`，后者记录本轮采集数、存活数、各分组数量和协议分布。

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
