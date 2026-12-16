# AGENTS.md

## 项目定位

抓取公开分享的免费节点，用 mihomo 内核实测后输出可直接导入的 Clash/mihomo 订阅。用途是刷视频与浏览 GitHub，所以筛选权重按吞吐和稳定性为主，延迟只用于预筛。

## 结构

```
README.md                用户视角：订阅地址、导入方法、可用性预期
config.yaml              采集源、测活阈值、输出路径
requirements.txt         httpx[socks] + pyyaml
pipeline/
  models.py              Node 数据类、转 Clash 字典、从备注猜国旗
  parse.py               各协议 URI 解析、订阅 base64 解码、Clash proxies 转换
  collect.py             订阅 / Telegram 预览页 / GitHub 代码搜索 / 公共 SOCKS5 池四种采集
  probe.py               mihomo 单内核测延迟、GitHub 可达、吞吐；socks5 出口地区反查
  render.py              Clash 配置生成（分组、规则、命名）
  main.py                编排：采集 → 去重 → 测活 → 分组 → 落盘
output/                  运行产物（clash.yaml、summary.json、pool.json、socks5.yaml、proxy_summary.json）
.github/workflows/update.yml   主订阅：:00/:30 跑 `--skip-proxies`，只提交 clash/summary/pool
.github/workflows/proxies.yml  公共代理：:10/:40 跑 `--only-proxies`，只提交 socks5/proxy_summary
.github/workflows/ab-test.yml  手动：`python -m tools.ab_speed --fresh`，只提交 output/ab.json
.github/workflows/source-stats.yml  手动：跑 tools.source_stats，提交 output/source_stats.md
tools/
  source_stats.py        逐源统计亚洲节点 + 从备注反查候选频道（需 t.me 可达）
  ab_speed.py            自有锚点 vs speed.cloudflare 的 A/B 吞吐（支持 --fresh/--top/--abort-mbps）
speed-anchor/            Vercel 测速锚点（gen.js 生成 10MiB 静态文件，可选）
```

## 运行

```bash
pip install -r requirements.txt
# 需要 mihomo 可执行文件：根目录放 mihomo(.exe)，或设置 MIHOMO_BIN，
# 或在 config.yaml 里写 mihomo_bin
python -m pipeline                 # 完整流程
python -m pipeline --skip-proxies  # 只跑主节点（update.yml 用）
python -m pipeline --only-proxies  # 只跑公共 SOCKS5（proxies.yml 用）
python -m pipeline --no-probe      # 只采集，全部进备用组，用于调采集源
```

两个 workflow 拆开的原因：公共代理源最不稳（scdn 反爬、列表站改格式），失败不该拖累主订阅；两边节奏也能分开调。共用 `concurrency: group: repo-write` 串行提交，并各自只 `git add` 自己的产物（主：clash.yaml/summary.json/pool.json；代理：socks5.yaml/proxy_summary.json），`write_outputs` 传 `None` 就跳过对应文件，避免互相覆盖。`--only-proxies` 不读也不写历史池和 `clash.yaml`。

`config.yaml` 用 6 个仓库源 + 9 个 TG 频道（`sources.telegram`，`telegram_pages: 2`）。`sources.cdn_only` 已关闭：实测非 CDN 型（裸 IP）本机 TCP 可达 25.7%、真内核通过 1.3%，与 CDN 型同档（1.25%），数量却多十倍，所以在采集阶段不丢弃，改由 `sources.tcp_prefilter`（并发 TCP 握手，默认 64 并发/3 秒超时）剔除连不上的节点，省测活配额。`is_cdn_node` 必须判断 `node.server`，用 `node.host`（WebSocket Host 头）会误判。免费节点真实可用率天花板约 1%：僵尸节点是入口通、Workers/Pages 后端已停服，所以「优选 IP」改写救不活，只对已通过节点做提速有意义。TG 频道靠节点备注反查（`remark` 里的 `t.me/xxx`、`@xxx`）获得，命中率 39/40；猜名字 2/51、页面互提及 2/9、Bing/Google 搜索均无效。大批量伊朗/俄语区频道（55 个）反而更低（0.13%），已回退。`sources.mirror` 是 raw.githubusercontent.com 的镜像前缀，直连失败时自动改写。`--no-probe` 不需要内核，可直接验证采集链路。

`output.pool_path` 是累积式历史池（每轮可用节点并入，某轮失败只加一次 `fails`，连续 `pool_fail_limit`（默认 3）轮失败才淘汰），池中节点优先占测活配额且 `reuse_limit` 放宽到 `max_nodes/2`。池更新必须写在「测活后没有可用节点就退出」之前，否则全灭那轮不记账。

`sources.proxy_pools` 采公共 SOCKS5 列表（proxy-list.download、geonode（ip/port 分字段的 JSON）、vakhov、proxyscrape v4、monosans；scdn.io 现在对脚本返回 456 JS 反爬，抓不到只打印跳过）。**测可用率必须关掉本机代理**：开着代理时 TCP 预筛会把所有端点都判成可达，真内核通过率会从 13% 掉到 0.x%。无代理直连（中国移动）实测 223 个候选 → TCP 通 58 → 真内核可用 29；整轮 300 个候选出 22 个。这些节点只进 `🌐 公共代理` 组、单独测活（2 轮、不测吞吐、延迟上限 4000ms）、不进历史池，`main.py` 用 `PROXY_TYPES` 和 CF 节点分流。

## 关键约定

- **测活用单个 mihomo 内核**：全部节点写进一份临时配置，`mode: global`，通过 `/proxies/{name}/delay` 测延迟、`PUT /proxies/GLOBAL` 切换后再经本地 mixed-port 下载测吞吐。不要改成为每个节点起进程。
- **reality 节点必须带 `reality-opts`**：vless 的 `pbk`/`sid` 解析成 `reality-opts.public-key` / `short-id`，缺 `public-key` 的 reality 节点直接判为不可用，否则一定握手失败。
- **延迟探测默认用 `http://cp.cloudflare.com/generate_204`**：比 https 目标通过率高，https 留给 GitHub 可达性那一步。
- **写配置前必须校验**：`mihomo -t -f` 失败时用二分法定位并剔除坏节点（`MihomoProbe._filter_valid`），一个非法代理会让整份配置加载失败。
- **筛选阈值在 `probe` 段**：`max_delay_ms`、`min_success_rate`、`speed_top_n`（只对延迟最好的前 N 个测吞吐，控制耗时）。测速目标用 `speed_urls` 列表按序回退（cloudflare → cachefly → ovh），先用最快的节点探一轮挑出真能下的那个（只下 `speed_probe_bytes`）；目标全不通时跳过吞吐测试，别让所有节点都记成 0Mbps。**测速是花钱的流量**（自有 Vercel 锚点按流量计费），所以 `MihomoProbe.speed` 采到 `speed_min_seconds` 后若估算速度低于 `speed_abort_below_mbps` 立刻断开，单节点最多下 `speed_max_bytes`，日志里每个节点都会打印实际下载的 KB 和本轮合计。`MihomoProbe.speed` 必须用 `aiter_raw(8192)` 而不是 `aiter_bytes(65536)`，且计时从「拿到响应头」开始：免费 socks5 的 RTT 常在 1 秒以上，64KB 攒不满就永远 yield 不出来，握手时间又吃掉整个窗口，两处都会把真实的 0.1Mbps 误判成 0 字节。测速请求必须 `verify=False`：不少免费 socks5 做 TLS 中间人（自签/改写证书），证书校验一开，https 目标整批 0 字节（实测 4/4 全挂、关掉后立刻有数）。公共代理另用 `proxy_probe_cfg`：2 轮、`max_delay_ms` 4000、`speed_seconds` 6、`speed_max_bytes` 1.5MB、`speed_abort_below_mbps` 0.15（免费 socks5 多在 0.5Mbps 上下，窗口太短会全被截成 `-`）。想最准就把自有静态文件（如 `https://speed.你的域名/speed.bin`，见 `speed-anchor/`）放在列表最前面。锚点 vs `speed.cloudflare.com` 的 A/B（`tools/ab_speed.py`，本机中国移动无代理、12 个存活节点）结论：两边都测到的节点里锚点 6.38 vs CF 1.52、6.22 vs 6.01、0.14 vs 0.08，锚点不慢，继续放第一位、CF 作回退；但百度云出口（120.48.133.162）3 个节点锚点全 0 而 CF 能下，国内出口 IP 访问 vercel.app 可能反而不如 CF，所以不能只留锚点。
- **先复用上次订阅**：`load_previous` 读回 `output/clash.yaml` 里的节点，和新采的节点合并后一起测活，旧节点排在最前面、优先占用 `max_nodes` 配额，避免上次还能用的节点这轮没采到就被覆盖丢失。`output.reuse_previous: false` 可关闭；旧节点最多占 `max_nodes / 5`（不低于 20），防止把配额吃光。
- **按来源轮流取**：`interleave_by_source` 在去重前把各源节点交叉排列，`max_nodes` 截断时每个源都能分到配额。顺序拼接会让第一个大源吃掉全部配额，不要退回去。
- **`max_nodes` 是耗时的唯一开关**：测活时间约等于 `节点数 × 轮数 / 并发 × 超时`，302 个节点 3 轮约 3 分钟。加源之后优先调这个，但别指望靠加节点提升产出——免费节点存活率只有个位数。
- **分组语义对齐 CM 订阅（ACL4SSR Online 模板）**：`♻️ 自动选择` url-test、`🔯 故障转移` fallback、`🔮 负载均衡` load-balance 都用全节点；`🚀 节点选择` 总入口，成员是前三个组 + DIRECT + 各节点（默认选中第一个 = 自动选择）；`☁️ CloudFlareCDN` 默认成员是 `🐟 漏网之鱼`。**不能把 CloudFlareCDN 放进节点选择**，否则 CDN → 漏网之鱼 → 节点选择 → CDN 成环，mihomo 直接报 loop。服务组已去掉，所有代理流量都由规则直接指向 `🚀 节点选择`。额外加了 `🌏 亚洲节点`（url-test，HK/TW/JP/SG/KR），有成员时排在节点选择第二位；`split_groups` 的备用组也按 `is_asia` 优先，因为国内用户基本只从亚洲节点出去。客户端各组测速用 `output.group_test_url`（默认 gstatic 204），和 `probe.latency_url`（cp.cloudflare，用于海外测活）分开。
- **现有源几乎采不到亚洲节点**：最近一轮 68 个节点里 US 25、GB 7、NL 5、HK/JP/SG 为 0，想真正“适合国内”得先补亚洲向的采集源，光改分组没用。采集阶段 `tools/source_stats.py`（`python -m tools.source_stats`，需 t.me 可达，只能在 Actions 或开代理时跑）实测亚洲产出：`main/server.txt` 625/5930（10.5%）是最大富矿，`sub/mix` 65/914，`main/All_Configs_Sub.txt` 102/8623；TG 里 `ShareCentrePro` 27/29（几乎全 HK）、反查出的 `ConfigV2RayNG` 54/281 已加进源，其余候选基本是伊朗/俄语频道（亚洲 0）。三个不足 45 个节点的仓库源（Eternity、aiboboxx/v2rayfree、freefq/free）已删。`main.py` 的 `asia_first` 在 `max_nodes` 截断前把亚洲候选排到最前，否则这批节点会被随机切掉。注意备注里识别不出地区的节点占比很高（`All_Configs_Sub.txt` 6088 个），亚洲数只是下限。**该脚本自建 transport 时必须手动把 `HTTPS_PROXY` 交给它**，否则环境变量代理被绕过，t.me 会全部 ConnectTimeout。
- **规则顺序照抄 CM**：PlayStore → LocalAreaNetwork / UnBan（直连）→ BanAD / BanProgramAD / BanEasyListChina（拦截，约 7000 条，对应 CM 内联的 9200 条）→ ProxyLite / ProxyMedia / Telegram / YouTube / Netflix / OpenAi / Claude / Microsoft / Apple / GoogleFCM（代理）→ SteamCN / GoogleCN / ChinaDomain / ChinaCompanyIp（直连）→ CloudflareIP（`behavior: ipcidr`，取 meta-rules-dat 的 `geoip/cloudflare.yaml`，约 900 条）→ `GEOIP,CN` → `MATCH`。
- **rule-providers 必须写 `format: text`**：ACL4SSR 的 `.list` 是纯文本规则，不声明会按 yaml 解析并报 `file must have a payload field`，整个集合静默为空（旧配置就是这么静默失效的）。ipcidr 的 yaml 源写 `format: yaml`。另外要显式 `proxy: DIRECT`：不写时内核会按规则给自己的下载请求选出口，冷启动阶段节点还没就绪，规则集会全部拉取失败。`output.rule_mirror`（默认 `https://gh-proxy.com/`）是规则集镜像前缀，国内客户端靠它才能拉到。
- **规则里引用的分组必须存在**：分组为空时规则自动回落到 `🚀 节点选择`，否则 mihomo 拒绝加载。
- **节点名会被重写**：`国旗 + 国家代码 + 协议 | 延迟 | 吞吐`，吞吐写成 `3.4Mbps`；`Node.speed_tested` 区分「测过但下不动」（`<0.1Mbps`）和「没测到」（`-`，超过 `speed_top_n` 或切节点失败）。`assign_names` 保证唯一，不要依赖采集时的备注。
- **公共代理只进独立订阅**：主订阅 `output/clash.yaml` 里**不含任何 socks5 节点**，也没有公共代理组（明文代理有隐私风险，容易误选）。公共代理只出现在 `build_proxy_config` 生成的 `output.proxy_clash_path`（默认 `output/socks5.yaml`）：分组和规则与主订阅相同，`🚀 节点选择` 直接列出每个节点供手动挑（按延迟升序），节点名在这个函数里自己分配；没有可用节点时退化成 `MATCH,DIRECT`，保证地址不会 404。mihomo 没有 socks4 类型，socks4 端点统一写成 socks5（多数接受 socks5 握手）。
- **地区识别分两级**：socks5 没有备注可猜国旗，`probe.detect_regions` 用节点自己访问 cloudflare trace（cloudflare.com https → cp.cloudflare http → 1.1.1.1 https，成功过的源自动排前）取 `loc=XX` 回填 `node.country`；trace 全不通的再用明文 `ip-api.com/line` 兜底（并发压到 2，免费额度 45 次/分钟）。主订阅里备注猜不出国旗的裸 IP 节点由 `detect_ip_regions` 补：`ip-api.com/batch` 一次查 100 个 server IP，**只补空缺、不覆盖备注已猜出的旗帜**，域名/CDN 节点一律跳过（边缘 IP 归属跟真实出口无关）。`assign_names` 优先用 country（`country_flag("HK") -> 🇭🇰`），名字形如 `🇸🇬 SG SOCKS5 | 605ms`。走 httpx 的 socks5 支持，依赖 `requirements.txt` 里的 `httpx[socks]`（少了会抛 ImportError）。**开着本机代理跑这一轮，测出的可用率同样是假的**。
- 支持的协议：vmess / vless / trojan / ss / hysteria2 / tuic / socks5；ssr 及未知 ss 加密方式在采集阶段就被丢弃。
- **Telegram 走公开预览页**：`https://t.me/s/<频道名>` 直接 GET，不需要登录或 TDLib。正文去标签后正则提取 `xxx://`，同时尝试解码 60 字符以上的 base64 片段（TG 常整段贴订阅）。
- **频道从哪来**：靠「节点备注里出现的频道名」反查——扫描采集到的上万个节点备注，正则抽 `t.me/xxx`、`@xxx`、`tg:xxx`，按频次排序后逐个用预览页验证。实测 40 个候选 39 个有产出；靠猜频道名只有 2/51，靠 WebSearch 基本无效（返回无关内容）。
- **TG 翻页**：从 HTML 里的 `data-post="频道/id"` 取最早消息 id，用 `?before=<id>` 往前翻，页数由 `sources.telegram_pages` 控制（默认 2）；id 不再变小时立即停止，防止重复请求同一页。本机 t.me 不可达，只在 Actions 或开代理时有效。

## 注意事项

- 本机若访问不到 `raw.githubusercontent.com`，采集会走 `sources.mirror`；Actions 里直连能通。
- 内核二进制从 GitHub Releases 下载，被墙时用镜像前缀（如 `https://gh-proxy.com/<原始地址>`），或用 `MIHOMO_BIN` 指向任意 Clash 客户端自带的 mihomo。
- 每次运行都会 commit 一次，仓库体积会持续增长；体积成为问题时改成 `git commit --amend` + `force-with-lease`，或只保留 Release 附件。
- 免费节点存活率低，跑出来空订阅是常态，不要把 `output/clash.yaml` 当稳定服务依赖。
