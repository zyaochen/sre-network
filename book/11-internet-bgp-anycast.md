# NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB

> **一句话**：公网是由 `75,000+` 个自治系统（AS）靠商业合同与外部 BGP 拼成的松散联邦——BGP 选路只算策略权重与 AS 跳数、完全无视时延与丢包；高可用公网边界应用 `LOCAL_PREF` 与 PNI/IXP 控出向成本，用 RPKI ROA（固定 `maxLength`）与 IRR/ASPA 防子前缀劫持和无谷路由泄露，再把抗洪的 BGP Anycast（配 Unimog/Maglev 保连接）与感知实测 RTT 的 GeoDNS + ECS + RUM 捏合成闭环，并维持最少活跃 PoP 防自锁底线。
>
> 🎯 **这篇文档解决什么问题**：走出受控机房与私有骨干网踏入公网无默认路由区（DFZ）后，SRE 常撞上一连串棘手现场：机房内部监控 `100%` 绿灯，某个国家或单一运营商访客却大面积连接超时；某条免费对等口晚高峰出现 `8%` 丢包，BGP 会话依然 `Established` 也不切流；第三方小运营商配错路由优化器泄露 `/21` 明细前缀，在数分钟内吸收全球 `15%` 生产流量；上了全球 Anycast 后，新加坡访客反而绕道 `14,000 km` 跑去美西机房，或者一次上游路由收敛直接震断存量长连接。本篇从商业互联拓扑、BGP 决策链、路由密码学验签到全局流量调度逐层拆解。
>
> 使用方式：第 1 章拆解 Tier-1/IXP/PNI 商业结算与 BGP 选路规则；第 2 章复盘 2008 年与 2019 年重大劫持泄露事故并推导 RPKI ROA 与 ASPA 防御边界；第 3 章对比 Anycast、Unimog/QUIC 保活与 GeoDNS + ECS + RUM 协同调度；第 4 章建立 RIPE RIS、RouteViews 与 `mtr -z` 外部观测网；第 5 章给出晚高峰拥塞双向逃生与防自锁预案。正在处理线上跨网告警可直接翻到第 6 章 12 步排障 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **公网 BGP 是商业合同翻译器，选路只认本地权重与 AS 跳数，对 `8%` 丢包和跨洋绕远完全失明**。RFC 4271 决策链按 `LOCAL_PREF > AS_PATH > ORIGIN > MED > eBGP 优于 iBGP > IGP 开销` 逐级决胜[[1]](https://datatracker.ietf.org/doc/html/rfc4271)：控制出向流量在本网边界改 `LOCAL_PREF`（`300 PNI > 200 IXP > 100 Transit`）即可一步把 `70%–90%` 流量卸到免流量结算链路；控制入向流量只能靠拆解 `/24` 明细（`256` 个 IPv4 地址）、`AS_PATH` Prepend 或发送 BGP Community 请求对端配合，最终裁决权永远握在对端 AS 手中。
- **最长前缀匹配（LPM）压倒一切 BGP 属性，ROA 的 `maxLength` 填宽一格就会给子前缀劫持留后门**。无论合法源站路径多短，只要未加过滤并扩散至下游路由器，攻击者或故障优化器宣告的更细 `/24` 或 `/21` 前缀就会在接收到该路由的网络中借 LPM 压倒原有聚合前缀、截走大量流量[[6]](https://datatracker.ietf.org/doc/html/rfc7908) [[15]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/) [[16]](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)。签发 RPKI ROA（RFC 6480 / RFC 6811）必须遵守 RFC 9319 最小权限铁律：实际只宣告 `/22` 时，`maxLength` 严禁偷懒填成 `24`[[3]](https://datatracker.ietf.org/doc/html/rfc6480) [[4]](https://datatracker.ietf.org/doc/html/rfc6811) [[10]](https://datatracker.ietf.org/doc/html/rfc9319)；同时叠加 IRR 入站白名单、`max-prefix` 熔断与 ASPA 无谷路径校验才能堵住路由泄露[[11]](https://datatracker.ietf.org/doc/html/draft-ietf-sidrops-aspa-verification) [[18]](https://www.manrs.org/netops/guide/)。
- **Anycast 赢在抗 DDoS 摊平与免 DNS 缓存收敛，但必须配机房内一致性哈希代转与 GSLB 纠偏**。BGP Anycast（RFC 4786）按拓扑跳数就近吸流，遇跨洲少点互联易走出 `14,000 km`（`137.11 ms` RTT）的「长号绕远」[[2]](https://datatracker.ietf.org/doc/html/rfc4786)；工程上需在机房内部署 Cloudflare Unimog 或 Google Maglev 代转重收敛期间的存量 TCP 包、辅以 QUIC Connection ID 迁移[[13]](https://research.google/pubs/maglev-a-fast-and-reliable-software-network-load-balancer/) [[14]](https://blog.cloudflare.com/unimog-cloudflares-edge-load-balancer/) [[20]](https://datatracker.ietf.org/doc/html/rfc9000)，并在外层用 GeoDNS + ECS（`/24` 子网）结合终端 RUM 拨测与 EPE 出向工程实时绕开拥塞口[[5]](https://datatracker.ietf.org/doc/html/rfc7871) [[12]](https://dl.acm.org/doi/10.1145/3098822.3098854) [[17]](https://dl.acm.org/doi/10.1145/3098822.3098853)。
- **远端运营商黑洞时源站监控永远显示 `100%` 正常，公网可观测性必须建在机房围墙之外**。被劫持或被错误 ROA `Invalid` 丢弃的 `SYN` 包根本到不了边界网卡；必须把 RIPE RIS、RouteViews、BGPStream、`bgp.tools`、RIPE Atlas 全球探针以及提前 `14` 天的 ROA 证书续签告警接入核心值班台[[19]](https://stat.ripe.net/docs/data_api)。
- **公网故障逃生切忌盲目硬撤前缀，自动化摘流必须锁死最少 `75%` 活跃 PoP 防自锁底线**。晚高峰对等口 `8%` 丢包会把 `60 ms` RTT 的单流 TCP 吞吐压垮至 `0.69 Mbps`；切流前先校验备选链路余量，出向降 `LOCAL_PREF`、入向挂降权 Community 与调 GSLB 权重，严禁用 `65535:666` 黑洞标签扫射 `/24` 生产网段[[7]](https://datatracker.ietf.org/doc/html/rfc7999) [[8]](https://datatracker.ietf.org/doc/html/rfc8326)，并硬编码最少在线 PoP 比例防止级联雪崩。

围绕全书一贯的四个核心维度，本篇将视野从 [NET-10](./10-dci-backbone-srv6.md) 的受控跨机房骨干推向无中心管辖的全球公网：连通与寻址拆解 `75,000+` 个公网 AS、全球 DFZ `100 万+` 条 IPv4 路由表、`/24` 最小通告粒度与 Anycast/ECS 寻址；容量与排队量化 95 峰值计费成本模型、`100 Gbps` / `400 Gbps` PNI 卸载比，以及晚高峰 `8%` 跨网丢包对长肥管道吞吐的毁灭性打击；故障域与收敛对比子前缀劫持、无谷路由泄露、`90 s` DNS 故障切换窗口与 Anycast 秒级重收敛下的长连接存活机制；可观测与护栏落地外部路由采集器、RPKI ROA / IRR / `max-prefix` 门禁以及防全局自锁熔断器。

![公网边界横跨商业互联、密码学验签与全局调度四层](assets/11-internet-bgp-anycast/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · AS 商业互联与 BGP 选路 | 为什么对等口丢包 `8%` 流量还不切走？出向和入向流量各自靠什么杠杆调度？ | RFC 4271、Tier-1/IXP/PNI、`LOCAL_PREF` | `vtysh -c "show bgp ipv4 unicast <pfx>"` |
| 第 2 章 · BGP 劫持、泄露与 RPKI | 第三方配错优化器为何能吸走本网 `15%` 流量？签了 ROA 为何还会被劫持？ | RFC 6480/6811/7908/9319、ASPA、IRR | `bgpq4`、RIPE Stat RPKI API |
| 第 3 章 · Anycast 与 GSLB 协同 | 新加坡访客为何被 Anycast 路由到美西？BGP 抖动怎样做到不断 TCP/QUIC 连接？ | RFC 4786、RFC 7871 ECS、Unimog、Espresso | `dig +subnet=x.x.x.0/24` |
| 第 4 章 · 外部公网边界可观测 | 源站监控 `100%` 正常但海外某国全断，怎么在 `3` 分钟内查清断在哪个 AS？ | RIPE RIS、RouteViews、`bgp.tools` | `mtr -rwzbc 100`、`whois -h bgp.tools` |
| 第 5–6 章 · 边界逃生与 Runbook | 晚高峰互联口拥塞怎样平滑双向摘流？怎样防止健康检查抖动撤空全球节点？ | RFC 7999、RFC 8326、最少 `75%` PoP 底线 | `vtysh` 策略路由与 12 步排障清单 |

---

## 第 1 章 · 互联网不是一张网，是七万多个自治系统（AS）靠商业合同拼起来的

在受控机房（[NET-07](./07-dc-bgp-bfd.md)）和自建骨干网（[NET-10](./10-dci-backbone-srv6.md)）中，单一团队可统一规划 IGP 代价与 SRv6 显式路径。跨出机房踏入公共互联网后，全局调度中心不复存在：截至 2026 年，全球无默认路由区（DFZ）活跃着 `75,000+` 个自治系统（AS），承载 `100 万+` 条 IPv4 前缀与逾 `22 万`条 IPv6 前缀。每个 AS 是一个拥有独立路由主权的商业实体，没有任何技术义务免费替他网转发流量。

### 1.1 Tier-1、区域运营商、眼球网络与内容网络的商业生态

按商业结算地位与流量流向，公网参与者分为四类：

1. **Tier-1 全球骨干网（Transit-Free Mesh）**：全球仅十余家（如 Lumen `AS3356`、Arelion `AS1299`、NTT `AS2914`、GTT `AS3257`、Cogent `AS174`、Zayo `AS6461`、Verizon `AS701`、Tata `AS6453`）。其严格定义是不向任何网络购买 IP Transit 即可到达全球每个合法前缀：全体 Tier-1 之间签署免结算对等协议（Settlement-Free Peering）组成全互联网格，任意两家撕毁对等合同（De-peering）都会导致双方单挂客户失联。
2. **Tier-2 / 区域运营商**：向上游 Tier-1 购买全球转接，与同体量网络对等互联，再向下游企业与宽带网出售带宽。
3. **眼球网络（Eyeball Networks）**：连接家庭宽带与蜂窝终端的接入 ISP（如 Comcast `AS7922`、Deutsche Telekom `AS3320`），流量高度入向大于出向，把控触达用户的「最后一公里」。
4. **内容与云网络（Content / CDN Networks）**：大型云与 CDN（如 Cloudflare `AS13335`、Google `AS15169`、Akamai `AS20940`、Fastly `AS54113`），流量高度出向大于入向，核心诉求是贴近眼球边缘直连以省去转接费并压低跳数。

### 1.2 三类外部互联形态：IP Transit、IXP 公共对等与 PNI 私有直连

多机房边界路由器对外拉通 eBGP 主要有三种形态：

- **付费 IP Transit（上游全表转接）**：按保底带宽加 95 峰值计费（$/Mbps）向上游购买全球可达服务——每 `5` 分钟采样一次速率，自然月约 `8,640` 个点剔除最高 `5%`（约 `36` 小时洪峰豁免）后取第 `95%` 分位计费。Transit 提供 `100 万+` 条 DFZ 全表兜底，但单价最高且与他网共享上游骨干队列。
- **IXP 公共对等互联（Public Peering）**：双方接入中立交换中心（如法兰克福 DE-CIX、伦敦 LINX、阿姆斯特丹 AMS-IX、Equinix IX）的共享二层交换矩阵，按 `10 Gbps` / `100 Gbps` / `400 Gbps` 端口付固定月租，成员间流量免结算。与 IXP Route Server 建单条多边会话即可学到同中心数百个 AS 路由，也可按需建立双边会话。
- **PNI 私有物理直连（Private Network Interconnect）**：双边互访突破 `10 Gbps`–`20 Gbps` 后，双方在同栋托管机房直接跳接独占 `100 Gbps` 或 `400 Gbps`（`100/400 Gbps`）单模光纤，仅付跳纤月租、流量免结算，物理队列完全隔离。

![大流量优先走 PNI 与 IXP，付费 Transit 兜底全球长尾可达](assets/11-internet-bgp-anycast/fig-02.svg)

成熟边界的标准结构是：用至少两家异构 Tier-1 Transit 兜底全球长尾可达，靠 `LOCAL_PREF` 阶梯（`300 PNI > 200 IXP > 100 Transit`）把 `70%–90%` 出向流量卸载到免结算的 PNI 与 IXP。

### 1.3 BGP 最优路径决策链：为什么它只算跳数与商业合同，对时延丢包失明

RFC 4271 §9.1（第 9.1 节）[[1]](https://datatracker.ietf.org/doc/html/rfc4271)定义的 BGP-4 决策过程不包含任何带宽、利用率、RTT 或丢包率字段。只要 `TCP 179` 的 `KEEPALIVE` 未在 Hold Time 内彻底断绝（RFC 4271 §10 建议默认 Hold Time `90 s`、Keepalive `30 s`，Cisco IOS 与 FRRouting 等常见实现默认为 `180 s` / `60 s`），哪怕某对等口已出现 `8%` 丢包，会话仍停在 `Established`，BGP 绝不会自动切流。同一前缀存在多条有效路径时，路由器严格按 6 步顺序决出唯一胜者（跨厂商从标准属性排起）[[1]](https://datatracker.ietf.org/doc/html/rfc4271)：

1. **最高 `LOCAL_PREF`（默认 `100`）**：仅在本 AS 内部 iBGP 传递，是控制出向流量（Outbound TE）的最高铁腕——设 `300 PNI > 200 IXP > 100 Transit`，全网无条件优先走 PNI 出网。
2. **最短 `AS_PATH`**：`LOCAL_PREF` 平局时数途经 ASN 跳数。它只数机构个数而非公里数：跨 `1` 个海缆商绕行 `14,000 km`（`1` 跳）无条件击败同城跨 `3` 家本地网（`3` 跳）。
3. **最低 `ORIGIN`**：显式宣告 `IGP` 优于 `EGP`，再优于重分发 `Incomplete`（`?`）。
4. **最低 `MED`（多出口鉴别器）**：向同一邻居 AS 的多口提示入向优先级（冷土豆路由），但跨不同 AS 默认不比，且多数上游入站直接将其重置为 `0`。
5. **eBGP 优于 iBGP（热土豆路由 Hot-Potato）**：尽早从最近边界口把包推出本网，把长途传输成本转嫁对端。
6. **最低内部 IGP 开销与 `Router ID`**：选距离最近的出口 `NEXT_HOP`，最后靠最小 `Router ID` 打破平局。

![BGP 选路只看策略权重与 AS 跳数，对丢包与时延完全失明](assets/11-internet-bgp-anycast/fig-03.svg)

### 1.4 出向与入向的非对称控制杠杆，以及 `/24` 最小通告粒度铁律

公网路径天然非对称（见 [NET-02](./02-ip-routing-ecmp.md)）：出向改本网 `LOCAL_PREF` 秒级生效；入向取决于远端各 AS 决策链，合法杠杆仅三项：

1. **前缀拆细与 `/24` 生死线**：硬件 FIB 最长前缀匹配（LPM）压倒一切 BGP 属性——美东、美西同发 `198.51.100.0/22`（$`2^{32-22} = 1{,}024`$ 个 IP），若美东再单发 `198.51.100.0/24`（$`2^{32-24} = 256`$ 个 IP），全球发往该子网的流量 `100%` 被美东吸走。但为控制全球路由表规模，公网运营商普遍按惯例过滤过细前缀（参见 [RFC 7454 §6.1.3](https://datatracker.ietf.org/doc/html/rfc7454)）：IPv4 通常不接受长于 `/24` 的前缀，IPv6 通常不接受长于 `/48` 的前缀。
2. **`AS_PATH` Prepending**：向备选口重复压入自身 ASN（如 `set as-path prepend 64500 64500 64500`）拉长跳数。但若远端 ISP 给备选口所在客户设了更高 `LOCAL_PREF`（第 1 步压死第 2 步），压入 `20` 次也无法撼动流向。
3. **上游 Action Communities**：按上游手册挂载特定标签（如请求上游在其内部把本路由 `LOCAL_PREF` 降为备份档），这是最干净的不拆细入向调控手段。

---

## 第 2 章 · BGP 劫持与路由泄露：为什么一条错误宣告能把半个互联网吸进黑洞

RFC 4271 诞生于早期学术互信网，本身不含任何起源归属或路径防篡改签名[[1]](https://datatracker.ietf.org/doc/html/rfc4271)。在 `75,000+` 个 AS 混联环境下，一次掩码误配或优化器失控就能在几十秒内把全球流量吸进窄带黑洞。

### 2.1 【公开事故】源站劫持与子前缀劫持：2008 年巴基斯坦电信黑洞 YouTube 全球事故

BGP 劫持（Prefix Hijack）指未获授权擅自宣告他网前缀，按掩码长短分为两级：

- **同长源站劫持（Origin Hijack）**：合法源 `AS_A` 发 `198.51.100.0/24`，异常源 `AS_X` 也发同长 `/24`；全球各 AS 按 `AS_PATH` 跳数就近分流，离 `AS_X` 拓扑更近的区域流量被截走。
- **子前缀劫持（Sub-Prefix Hijack）**：借 LPM 最长前缀匹配实施全量截胡。2008 年 2 月 24 日 `18:47 UTC`，巴基斯坦电信（`AS17557`）在境内屏蔽 YouTube 时向公网发出了未经授权的 `/24` 前缀宣告（`208.65.153.0/24`，`256` 个 IP），经上游 PCCW Global（`AS3491`）向互联网传播[[16]](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)。当时 YouTube（`AS36561`）对外宣告的是更宽的汇总块 `208.65.152.0/22`（`1,024` 个 IP）。因 `/24` 比 `/22` 更长，短短两分钟内该路由即扩散至 RIPE RIS 观测到的最大范围（但未覆盖与 `/22` 同样多的对等体），将大量发往 YouTube 的流量重定向至巴基斯坦；YouTube 于 `20:07 UTC` 宣告同长 `/24`、并于 `20:18 UTC` 进一步宣告两个 `/25` 夺回流量，直至 `21:01 UTC` PCCW 撤回 `AS17557` 全部前缀，主要事件历时约两小时[[16]](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)。

### 2.2 【公开事故】无谷路由原则（RFC 7908）与 2019 年 Verizon / BGP 优化器泄露事故

比劫持更频发的是违背 RFC 7908 无谷路由铁律（Valley-Free Routing）的路由泄露（Route Leak）[[6]](https://datatracker.ietf.org/doc/html/rfc7908)。商业链路分上坡（Customer $`\to`$ Provider）、平走（Peer $`\leftrightarrow`$ Peer，至多 `1` 跳）与下坡（Provider $`\to`$ Customer）：合法路径只能呈倒 V 字峰形，严禁把从上游 Transit 或免费 Peer 学到的外部路由，再倒卖通告给另一家上游 Transit 或 Peer。

2019-06-24 `10:30 UTC` 起 Cloudflare 全球掉流峰值约 `15%` 的事故即无谷违例叠加明细拆解的典型案例[[15]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)：美国宾夕法尼亚一家区域 ISP——DQE Communications（`AS33154`）在网内使用 Noction BGP 优化器将收到的前缀拆分成更细路由（例如将 Cloudflare `AS13335` 的 `104.20.0.0/20` 拆为 `104.20.0.0/21` 与 `104.20.8.0/21`，每块 `2,048` 个 IP），并将这些明细通告给了客户 Allegheny Technologies（`AS396531`）；该客户又将这些路由传给了自己的另一家上游转接商 Verizon（`AS701`）。`AS701` 未做有效过滤便将更细前缀广播至全球 DFZ，`/21` 借 LPM 压制合法 `/20` 后，海量互联网访问流量经 Verizon 涌入容量不足的链路，致 Cloudflare 峰值损失约 `15%` 全球流量，持续近两小时[[15]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)。

![2019 年路由泄露借 /21 明细前缀吸干 Cloudflare 15% 流量](assets/11-internet-bgp-anycast/fig-04.svg)

### 2.3 密码学护栏：RPKI ROA（RFC 6480/6811）、`maxLength` 陷阱与 ASPA

现代公网边界依靠三层硬防线阻断路由污染：

1. **RPKI ROA 与源站验证 ROV（RFC 6480 / RFC 6811）**：地址持有者在五大 RIR 签发绑定 `{Prefix, maxLength, Origin AS}` 的密码学 ROA[[3]](https://datatracker.ietf.org/doc/html/rfc6480)；运营商跑 `Routinator` 等校验器经 RTR 协议（[RFC 8210](https://datatracker.ietf.org/doc/html/rfc8210) 标准端口 `323`，常见非特权监听端口如 Routinator 常用的 `3323` 或 GoRTR 的 `8282`）喂给边界路由器执行 ROV[[4]](https://datatracker.ietf.org/doc/html/rfc6811)——前缀与源 AS 匹配且长度 $`\le \text{maxLength}`$ 判 `Valid`；无 ROA 判 `NotFound`；源 AS 不符或超 `maxLength` 判 `Invalid` 并当场丢弃。务必警惕 RFC 9319 `maxLength` 过宽陷阱[[10]](https://datatracker.ietf.org/doc/html/rfc9319)：若线上只宣告 `198.51.100.0/22`，却把 ROA 偷懒签成 `maxLength = 24`，攻击者只需伪造末尾含合法源 AS 的 `1` 跳假路径宣告 `/24` 子块，即可骗过 ROV 拿到 `Valid` 截走全部流量。铁律：实际宣告 `/22` 时 `maxLength` 必须锁死为 `22`。
2. **ASPA 无谷路径验签**：不拆细掩码的路由泄露保留了合法源 AS，单靠 ROA 会判 `Valid` 漏放。IETF ASPA（`draft-ietf-sidrops-aspa-verification`）[[11]](https://datatracker.ietf.org/doc/html/draft-ietf-sidrops-aspa-verification)让客户 AS 签发授权上游 Provider 列表，路由器离线比对整条 `AS_PATH` 的上下坡相容性，无需在线算 BGPsec 签名即可拦截伪造中间跳与违背无谷原则的泄露。
3. **RFC 8212、IRR 白名单与 `max-prefix` 熔断**[[9]](https://datatracker.ietf.org/doc/html/rfc8212) [[18]](https://www.manrs.org/netops/guide/)：开启 RFC 8212 `bgp ebgp-requires-policy`（未绑策略默认全拒）；每日用 `bgpq4` 拉取 IRR 生成对等口严格 `prefix-list`；配置 `maximum-prefix 300 80 restart 15` 防止对端误灌 `100 万+` 全表撑爆 FIB。

![RPKI ROA 能拦伪造源站，防路由泄露须叠加前缀过滤与 ASPA](assets/11-internet-bgp-anycast/fig-05.svg)

---

## 第 3 章 · Anycast 与 Unicast + GSLB（GeoDNS / EDNS Client Subnet）怎么配合

在全球铺开数十至数百座边缘 PoP 后，接入调度分两条路线：靠三层 BGP 自动就近吸流的 Anycast，与靠七层权威解析指派单播地址的 Unicast + GSLB。超大规模边缘网络把两者组合为互补闭环。

### 3.1 BGP Anycast（RFC 4786）的运行机理与「长号绕远（Trombone Routing）」陷阱

按 RFC 4786，全球数十座 PoP 同时向当地上游宣告完全相同的 `/24` IPv4（如 `198.51.100.0/24`）与 `/48` IPv6 前缀[[2]](https://datatracker.ietf.org/doc/html/rfc4786)，全球 AS 按 BGP 拓扑跳数自动把包送往拓扑最近的 PoP（如 `1.1.1.1`、`8.8.8.8`）。Anycast 有两大天然优势：一是把全球数 `Tbps` 的 DDoS 洪水在源头切碎摊平到数十座机房就地吸收（见 [NET-13](./13-edge-ddos-outages.md)）；二是免受客户端 DNS 缓存拖累——单播 DNS 故障切换受探测周期与 TTL 制约（`python3 tools/arith.py dnswait 10 3 60` 得 `10 s × 3 + 60 s = 90 s` 合规下限，见 [NET-04](./04-udp-quic-dns-tls.md)），而 Anycast 机房断电撤路由后上游数秒即可重收敛。

但裸跑 Anycast 会撞上长号绕远（Trombone Routing）与容量盲区：假设新加坡访客距离本地 PoP 仅 `5 km`（本地 PNI 直连 `8 ms` RTT），但其小运营商在新加坡未接入 IXP/PNI，国际出口拉回美国洛杉矶才与本网对等。数据包被迫往返太平洋海缆飞越 `14,000 km`——由 `python3 tools/arith.py fiber 14000` 可知，仅单模光纤光速延迟就达单向 `68.55 ms`、往返 `137.11 ms` RTT，比近在咫尺的 `8 ms` 本地节点慢近二十倍。同时 BGP 不感知机房负载，微型 PoP 过载时仍会被持续灌爆。

### 3.2 Anycast 路由抖动为何没震断 TCP/QUIC 连接：Unimog、Maglev 与 Connection ID

若上游 BGP 或机房 ECMP 轻微抖动，同一条连接后续包漂移到无该四元组 Socket 的服务器会触发 `TCP RST` 断连。现代边缘靠两级状态保持化解：

1. **机房内一致性哈希与 XDP 旧流代转（Google Maglev & Cloudflare Unimog）**：Google Maglev（NSDI 2016）[[13]](https://research.google/pubs/maglev-a-fast-and-reliable-software-network-load-balancer/)用 `65537` 槽位置换表做四层一致性哈希并配合连接表减少重排冲击；Cloudflare Unimog[[14]](https://blog.cloudflare.com/unimog-cloudflares-edge-load-balancer/)在每台边缘主机网卡挂载 XDP（eBPF）执行四层负载均衡（见 [NET-09](./09-microburst-kernel-bypass.md)）：入口主机先查 2 的幂次大小的转发表（每桶含当前 first-hop 与前任 second-hop 两个目标槽位），通过 GUE（基于 UDP 的三/四层封装）将包发往 first-hop 主机并携带 second-hop 地址；目标主机上挂载在 Linux TC 分类器的 `cls-redirect` 检查报文是否匹配本机活跃 TCP Socket，未匹配时再代转至 second-hop 主机，在后端变更期间尽量保持存量连接不断开（实测走第二跳的包通常低于 `1%`）。
2. **跨 PoP 漂移与 QUIC Connection ID（RFC 9000）迁移**：客户端切换 Wi-Fi/5G 或跨节点重路由时，QUIC（RFC 9000）[[20]](https://datatracker.ietf.org/doc/html/rfc9000)在明文包头携带独立于四元组的 `Connection ID`（CID），边缘网关将原宿主实例 ID 编码进服务端 CID，直接经内部骨干网（[NET-10](./10-dci-backbone-srv6.md)）把包摆渡回原进程不断流。

### 3.3 GeoDNS + EDNS Client Subnet（RFC 7871）与 RUM / EPE 智能闭环

为纠正绕远与过载，平台为各 PoP 额外配置专属单播（或区域受限）VIP 池，由权威 GeoDNS 结合两项机制实时调度：

- **EDNS Client Subnet（ECS，RFC 7871，Option Code `8`）**[[5]](https://datatracker.ietf.org/doc/html/rfc7871)：传统权威 DNS 只能看见公共递归解析器（如 `8.8.8.8`）出口 IP；开启 ECS 后，递归解析器透传隐私截断后的客户端子网（IPv4 截断至 `/24`、IPv6 至 `/56`），权威 GeoDNS 据此识别新加坡宽带段并精准返回本地 `8 ms` VIP（回写 `scope prefix-length = 24` 分桶缓存）。
- **终端 RUM 拨测 + SDN 出向工程（Meta Cartographer / Citrix Radar & Google Espresso）**：静态 GeoIP 库常滞后于路由变化。入向侧，业界（如 Meta Cartographer、Citrix Radar 等系统）通过客户端侧拨测周边候选 PoP 的真实 `RTT` 与丢包，结合机房水位动态调整 GeoDNS 返回结果以绕开 `137.11 ms` 慢路；出向侧，Google Espresso（SIGCOMM 2017）[[12]](https://dl.acm.org/doi/10.1145/3098822.3098854)与 Facebook Edge Fabric（SIGCOMM 2017）[[17]](https://dl.acm.org/doi/10.1145/3098822.3098853)借助 SDN 控制器结合边缘实时性能与容量状态动态调整出向对等路径，一旦某对等口晚高峰劣化，即将回程流量导向备选出口。

![Anycast 抗洪配 Unimog 保连接，GSLB 借 RUM 绕开绕远与拥塞](assets/11-internet-bgp-anycast/fig-06.svg)

---

## 第 4 章 · 从外部看清自己的公网边界：RIPE RIS、RouteViews 与 BGPStream

公网故障排障的第一条反直觉定律是：当远端运营商把你的路由劫持、泄露或误判 `Invalid` 丢弃时，你机房内部的 Prometheus、网关 `5xx` 错误率、服务器 CPU 与网卡丢包计数器会整齐划一地显示 `100%` 健康绿灯（唯独业务总 QPS 缺了一角，若恰逢凌晨低谷甚至连流量跌落曲线都看不出异常）。原因不言自明：远端访客发出的第一个 `TCP SYN` 或 `QUIC Initial` 包在万里之外的运营商路由器上就已经进了黑洞，你的边界防火墙连半个比特都没收到，何谈报错？

因此，任何面向全球提供服务的 SRE 团队都必须构建一套独立于自有基础设施之外的四维公网观测网。

![源站监控 100% 正常时，必须从外部采集器看清全球路由真相](assets/11-internet-bgp-anycast/fig-07.svg)

### 4.1 全球控制面采集器：RIPE RIS、RouteViews、BGPStream 与 `bgp.tools`

要想知道「此刻在柏林、圣保罗、孟买和东京的运营商眼里，去往本网 `198.51.100.0/24` 的最优路径长什么样、起源 AS 是不是本网合法 ASN」，依靠的是两大非营利全球路由观测基础设施：

- **RIPE RIS（Routing Information Service）与俄勒冈大学 RouteViews**[[19]](https://stat.ripe.net/docs/data_api)：它们在全球各大核心 IXP（DE-CIX、LINX、AMS-IX、Equinix 等）部署了数十台只收不发的路由收集器（Route Collectors，如 `rrc00`–`rrc26`），与全球逾千家 Tier-1、Tier-2 和区域 ISP 建立多跳 eBGP 观测会话，实时归档全量 RIB 快照与每秒产生的 `UPDATE` / `WITHDRAW` 报文流。
- **CAIDA BGPStream 与 RIPE RIS Live**：将上述收集器的原始 MRT 数据封装为秒级延迟的实时 WebSocket / Python 事件流。你在守护进程里订阅本网所有自有前缀与 ASN：一旦地球上任何一个角落的收集器看见某个陌生 ASN 突然宣告了你的 `/24`（或在你 `/22` 内部拆出了非法 `/24`），`10` 秒内即可拉响最高级别劫持告警。
- **命令行秒查利器 `bgp.tools` 与 RIPE Stat API**：排障现场无需打开厚重网页，直接用标准 `whois` 或 `curl` 即可在终端拉出全球可见性、起源 AS、上游邻接图与 RPKI 验签结论[[19]](https://stat.ripe.net/docs/data_api)：

```bash
# 1. 用 bgp.tools WHOIS 接口秒查某 IP 归属前缀、当前公网可见 Origin AS 与持有机构
$ whois -h bgp.tools " -v 1.1.1.1"
AS      | IP               | BGP Prefix          | CC | Registry | Allocated  | AS Name
13335   | 1.1.1.1          | 1.1.1.0/24          | AU | apnic    | 2011-08-11 | CLOUDFLARENET, US

# 2. 调 RIPE Stat API 核查本网前缀在全球数百个观测点的起源 AS 一致性（揪出局部劫持或明细拆解）
$ curl -fsSL "https://stat.ripe.net/data/bgp-state/data.json?resource=198.51.100.0/24" \
  | jq -r '.data.bgp_state[] | "\(.source_id)\tpath=\(.path | join(" "))"' | head -n 5

# 3. 调 RIPE Stat RPKI Validation API 核验前缀与 Origin AS 的密码学状态（Valid / Invalid / NotFound）
$ curl -fsSL "https://stat.ripe.net/data/rpki-validation/data.json?resource=AS13335&prefix=1.1.1.0/24" \
  | jq '.data | {status: .status, validating_roas: .validating_roas}'
```

### 4.2 数据面主动探针与 `mtr -z`：看懂跨 AS 边界跳变与假性丢包陷阱

控制面路由正确，不代表数据面不丢包（第 1 章已证 BGP 感知不到接口拥塞）。定位跨运营商丢包与绕远靠三件利器：

1. **RIPE Atlas 全球分布式硬件/软件探针网**：全球志愿者与运营商托管了逾 `12,000` 个真实驻留在家庭宽带与城域网边缘的探针，支持通过 API 指定目标国家与目标眼球 ASN（如「选取德国 `AS3320` 内部 `10` 个探针」），向你的 VIP 发起真实 ICMP / TCP / TLS / DNS 测量，一眼看穿究竟是全网故障还是单一运营商接入环故障。
2. **对等体公开 Looking Glass（LG）**：由于正反向路由非对称，你在本机跑 `mtr` 只能看到出向（源站 $`\to`$ 客户端）经过哪些跳；要想看入向（客户端或上游 $`\to`$ 源站）怎么走，必须打开 Lumen、NTT、Arelion、Cogent 或各大 IXP 提供的公开 Looking Glass（如 `lg.ring.nlnog.net`），从远端路由器视角反向执行 `bgp route <本网 VIP>` 与 `traceroute`。
3. **`mtr -rwzbc 100` 跨 AS 边界精确判读法**：在 Linux 终端跑单向路由追踪时，务必加上 `-z`（逐跳反查并打印对应的公网 ASN）、`-b`（同时显示主机名与数字 IP）、`-r -w -c 100`（连发 `100` 个探测包输出宽幅统计报告）：

```bash
$ mtr -rwzbc 100 198.51.100.10
Start: 2026-12-02T13:45:00+0800
HOST: probe-sg-eyeball              Loss%   Snt   Last   Avg  Best  Wrst StDev
  1. AS64511 100.64.0.1              0.0%   100    1.2   1.4   1.0   3.1   0.3
  2. AS4773  203.0.113.17            0.0%   100    3.5   3.8   3.1   8.2   0.7
  3. AS2914  129.250.4.89           35.0%   100    4.1   4.5   3.9  12.4   1.1
  4. AS2914  129.250.2.142           0.0%   100    4.3   4.4   4.0   6.8   0.4
  5. AS64500 198.51.100.1            8.0%   100   60.2  62.8  58.9  94.5   7.9
  6. AS64500 198.51.100.10           8.0%   100   60.5  63.1  59.1  96.2   8.1
```

读懂上面这张 `mtr` 报表是网络 SRE 的基本功，必须严格区分两种截然不同的「红字丢包」：
- **第 3 跳 `35.0%` 丢包是无害的控制面限速（Control-Plane Policing，CoPP）**：注意看它的下一跳（第 4 跳）丢包率立刻恢复为 `0.0%`。这说明第 3 跳核心路由器硬件 ASIC 转发过路业务流量完全零丢包，仅仅是因为它给送往慢速管理 CPU 生成 `ICMP Time Exceeded` 超时回包的通道设了每秒几百包的硬限速。拿着中间单跳丢包找运营商开故障工单会被当场退回。
- **第 5 跳开始出现 `8.0%` 丢包、且一路延续到最终第 6 跳终点也是 `8.0%`，同时伴随 `AS2914 -> AS64500` 的跨 AS 跳变与 RTT 陡增（`4.4 ms -> 62.8 ms`）**：这才是铁板钉钉的真实转发面互联口拥塞或光模块 CRC 错包。而且发生位置精准锁定在 `AS2914` 与 `AS64500` 交界的那根跨洲/互联电路上（`StDev` 同步放大至 `7.9 ms` 印证队列打满抖动）。

### 4.3 RPKI ROA 过期黑洞与社区标签误挂巡检

自己把自己送进全球黑洞的惨剧在公开故障史上屡见不鲜：
- **ROA 证书静默过期或改 ASN 漏更 ROA**：RIR 签发的 RPKI 资源证书与 ROA 对象均带有硬性截止时间戳（`notAfter`），或者团队并购迁移启用了新 ASN 对外发路由，却留着绑定旧 ASN 的老 ROA 未补签。一旦新宣告触发全球 ROV 判定 `Invalid`，所有开启严格校验的 Tier-1 与 IXP 会在几分钟内整齐划一地拒收你的路由，造成媲美全球拔网线的灾难。监控系统必须每日拉取全量自有前缀的 RPKI 验签状态，并对距离到期不足 `14` 天的 ROA 触发高优告警。
- **误挂 `65535:666`（RFC 7999 BLACKHOLE）标签**[[7]](https://datatracker.ietf.org/doc/html/rfc7999)：抗 DDoS 脚本本该只对受攻击的单台高防 IP（`/32`）打上知名黑洞社区标签 `65535:666` 通知上游在源头丢弃，若掩码校验缺失误挂到了核心业务 `/24` 前缀上，上游路由器会忠实地把你整个生产网段直接指向 `Null0` 黑洞接口。

---

## 第 5 章 · 边界路由逃生实战：拥塞绕行、社区标签（Blackhole / No-Export）与防自锁

理论最终要落回晚高峰的止血键盘上。假设周三晚 `20:30` 流量洪峰，监控大盘报警：某亚太核心 PoP 与当地头部宽带运营商之间的 `100 Gbps` 免费 PNI 对等口被打满，跨网边界出现持续 `8%` 丢包，端到端 `RTT` 均值 `60 ms`，而此时双端 eBGP 会话稳稳停在 `Established`，流量丝毫没有自动切走。

### 5.1 为什么 `8%` 跨网丢包等同于业务瘫痪：Mathis 吞吐塌方复算

切勿轻视 `8%` 这个百分比——在 `60 ms` 跨国或跨网 `RTT`（标准以太网 `MSS = 1460 B`）下，调用全书算术工具复算单条基于丢包反馈的 TCP 连接吞吐上限（见 [NET-03](./03-tcp-congestion.md)）：

```bash
# 正常态：0.01% 背景微丢包下，单流 TCP 吞吐上限近 20 Mbps
$ python3 tools/arith.py mathis 1460 60 0.01
Mathis TCP upper bound 19.47 Mbps

# 拥塞态：晚高峰对等口 8% 丢包下，单流 TCP 吞吐雪崩近 30 倍！
$ python3 tools/arith.py mathis 1460 60 8
Mathis TCP upper bound 0.69 Mbps
```

由 Mathis 宏观公式 $`\text{BW} \le \frac{\text{MSS} \times 8}{\text{RTT} \times \sqrt{p}}`$ 可见，丢包率从 `0.01%` 恶化到 `8%` 时，单流吞吐直接从 `19.47 Mbps` 降至 `0.69 Mbps`（即便边缘已开启 BBR 抗随机丢包，持续 `8%` 的队列尾丢包也会触发频繁尾丢包重传与队头阻塞，高清视频流与大语言模型 Token 流大面积卡死）。必须在 `3` 分钟内完成双向无损绕行。

### 5.2 双向摘流实战剧本：先核余量、先挪出向、再排入向

面对单条 PNI 拥塞，鲁莽地直接 `shutdown` 物理端口或敲 `clear bgp` 硬断会话会造成两个恶果：一是队列里正在传输的数万条连接瞬间吃满黑洞丢包，二是若备选付费 Transit 剩余容量不足，流量瞬间砸过去会把备选口也一并打爆。对应下文图 08 的六步闭环，核心绕行操作按三步推进（配 5.3 节防自锁底线与外部探针验收）：

#### 第 1 步：备选通道与邻近 PoP 容量水位预检（`N-1` 护栏）

假设该大区共有 `4` 座边缘 PoP（或 `4` 组主力出口平面），按 `python3 tools/arith.py headroom 4` 计算，日常稳态最高安全水位红线为 `75.0%`。切流前先核验本机房两家备选付费 Transit 端口及同区邻近 PoP 的实时带宽利用率低于 `75%`（确认吃得下从该 PNI 迁出的 `80 Gbps` 晚高峰流量），再动手改路由策略。

#### 第 2 步：秒级切走出向流量（调低 `LOCAL_PREF` 或注入 EPE）

内容与 API 服务往往出向字节数占总流量的 `85%` 以上，往往只需先把本网发往该眼球 ISP 的出向回包挪到付费 Transit，原 PNI 双工光纤的出向队列瞬间清空，如果拥塞原本就发生在出向方向，故障当场解除。在边界路由器 FRRouting（`vtysh`）中将故障 PNI 的入站 `LOCAL_PREF` 从 `300` 压低至 `50`（低于付费 Transit 的默认 `100`），并执行软重配（`soft-reconfiguration` / Route Refresh）免断连生效：

```
! FRRouting 边界逃生策略：将拥塞 PNI 入站 LOCAL_PREF 从 300 降至 50，把出向包切往 Transit (100)
route-map RM-PEER-ISP-A-IN permit 10
 match ip address prefix-list PL-ISP-A-CONE
 set local-preference 50
exit
!
router bgp 64500
 address-family ipv4 unicast
  neighbor 192.0.2.25 route-map RM-PEER-ISP-A-IN in
 exit-address-family
exit
! 触发无损软刷新（绝不敲硬重置 clear ip bgp *！）
do clear bgp ipv4 unicast 192.0.2.25 soft in
```

#### 第 3 步：平滑排空入向流量（标准 Community 标签与 GSLB 联动）

若 `mtr` 与端口速率证实是对端 ISP 发往本网的入向方向拥塞（或整条海缆劣化需彻底双向排空），则需组合三把手术刀温和引导对端改道，切记分清三大知名 BGP Community 的严苛用途边界：

| 社区标签名称 | 标准编码与出处 | 精确协议语义 | 适用逃生场景与禁用红线 |
|---|---|---|---|
| `GSHUT`（优雅停机） | `65535:0`（RFC 8326） | 通知对端将本条路径的 `LOCAL_PREF` 设为低值（常见做法为 `0`）[[8]](https://datatracker.ietf.org/doc/html/rfc8326) | 首选排空利器：在计划维护或拥塞绕行时保留兜底可达，待流量降至 `< 1%` 后再断会话 |
| `NO_EXPORT` | `65535:65281`（RFC 1997） | 允许直连邻居 AS 本网自用，严禁再向任何第三方 AS 传播 | 控制区域对等范围、防本网明细路由被对等体二次泄露至全球 DFZ |
| `BLACKHOLE`（远程黑洞） | `65535:666`（RFC 7999） | 请求上游路由器在入网第一跳将发往该目标的包直接全部丢弃[[7]](https://datatracker.ietf.org/doc/html/rfc7999) | 仅限单 IP（`/32`）抗超大 DDoS 保命。严禁挂在 `/24` 生产业务段上（见 [NET-13](./13-edge-ddos-outages.md)） |

实操排空入向流量时：先在权威 GSLB 上将该拥塞入口专属单播 VIP 的权重平滑下调至 `0`（等待 `90 s` DNS 窗口自然迁走合规客户端）；同时在故障 PNI 的出站 `route-map` 上挂载 `65535:0`（`GSHUT`）加 `3` 次 `AS_PATH` Prepend，并触发 `clear bgp ipv4 unicast 192.0.2.25 soft out`。待接口入向流量回落、RIPE Atlas 探针确认端到端丢包率恢复至 `< 0.1%` 后，再决定是否临时挂起会话报修光路。

### 5.3 防自锁生死线（Anti-Self-Lockout）：永远不许健康检查撤空最后 `75%` 节点

自动化 Anycast 与 GSLB 中最致命的灾难是控制面级联自锁（Global Self-Lockout）：假设全球 `4` 座核心 PoP 各跑一套 `ExaBGP`/`gobgp` 守护进程，探活后端 `/healthz` 连续 `3` 次返回 `500` 即自动撤销本机房 `/24` Anycast 宣告。一旦共享配置中心推送 Bug 导致 `4` 座机房同时返回 `500`（或单站撤流后洪峰连环冲垮其余站点），全球 `4` 座 PoP 会同时撤销公网宣告——整段业务 IP 与权威 DNS 从全球路由表彻底蒸发，连应急修复通道都一并锁死。

防止全局自锁必须在自动化层写死三条铁律：
1. **硬编码全局最少活跃 PoP 底线（Minimum Active PoPs / Fail-Open）**：强制全球最少保持 `75%`（或 `N-2` 座）核心 PoP 持续宣告路由；触及底线后自动进入 `Fail-Open` 冻结态，哪怕本地探活全红也禁止继续撤路由（宁可在边缘返回降级页，绝不从 DFZ 抹除三层可达）。
2. **探活解耦全局依赖**：BGP 撤流探针只准检查本机四/七层代理进程与网卡连通性，严禁耦合跨洲数据库或中心鉴权服务。
3. **带外管理网段（OOB）双独立**：应急跳板机与路由器管理口必须使用独立管理 `/24` 前缀与独立付费 Transit，与业务 Anycast 平面 `100%` 物理及路由隔离。

![晚高峰 8% 丢包逃生：双向迁流必须锁死最少活跃 PoP 防自锁](assets/11-internet-bgp-anycast/fig-08.svg)

---

## 第 6 章 · Runbook：公网局部地区不可达、跨运营商丢包与 BGP 异常排障清单

接到「海外某国打不开」「某运营商晚高峰极慢」或「全球流量突降」告警时，切忌一上来就登录业务容器翻应用日志。先在 `3` 分钟内对照下方四象限矩阵定界故障落在控制面还是数据面、局部还是全局，再逐条执行 12 步标准化核查：

![按控制面状态与受损范围四象限快速定界公网边界故障](assets/11-internet-bgp-anycast/fig-09.svg)

- [ ] **1. 核查全球公网 RIB 可见性与起源 AS 一致性**：执行 `whois -h bgp.tools " -v <本网VIP>"` 与 `curl -fsSL "https://stat.ripe.net/data/bgp-state/data.json?resource=<本网前缀>" | jq '.data.bgp_state | length'`。判据：全球收集器可见节点数正常（通常 `> 300` 个对等观测视角），所有路径最右侧起源 AS 均为本网合法 ASN，且本网汇总块下未冒出任何未知第三方宣告的 `/24` 或 `/21` 明细子前缀。
- [ ] **2. 校验 RPKI ROA 密码学状态与剩余有效期**：执行 `curl -fsSL "https://stat.ripe.net/data/rpki-validation/data.json?resource=AS<本网ASN>&prefix=<宣告前缀>"` 并巡检 RIR 证书到期日。判据：状态必须为 `Valid`（绝不可为 `Invalid`），ROA 的 `maxLength` 严格等于实际宣告掩码长度（如宣告 `/22` 则 `maxLength = 22`），且证书距离过期 `>= 14` 天。
- [ ] **3. 检查本端边界 eBGP 会话状态与 `max-prefix` 熔断**：在边界路由器执行 `vtysh -c "show bgp summary"`。判据：所有 Transit、IXP 与 PNI 邻居均处于 `Established`（显示正整数收包前缀数），`InQ/OutQ` 为 `0`；若卡在 `Idle (PfxCt)`，说明对端泄露超量路由触发了 `maximum-prefix` 保护熔断，核实对端恢复正常前严禁盲目放开上限。
- [ ] **4. 双向 `mtr -z` 定位跨 AS 丢包跳点与排除假性限速**：从受损区域探针（如 RIPE Atlas）与本端边界双向执行 `mtr -rwzbc 100 <目标IP>`。判据：中间单跳丢包但下一跳为 `0.0%` 属路由器 ICMP CoPP 限速，直接忽略；唯有从某跨 AS 交界跳开始出现持续丢包（如 `>= 1%`）且一路延续至终点最后一跳，才判定为真实转发面互联口拥塞或光路劣化。
- [ ] **5. 核查公网通告前缀掩码门槛（IPv4 `/24`、IPv6 `/48`）**：执行 `vtysh -c "show bgp ipv4 unicast neighbors <peer> advertised-routes"`。判据：确认对外宣告的所有 IPv4 前缀长度 `<= 24`（至少 `256` 个 IP）、IPv6 前缀长度 `<= 48`，无任何 `/25`–`/32` 主机明细或 RFC 6996 私有 ASN（`64512–65534`、`4200000000+`）漏出公网边界。
- [ ] **6. 审计 BGP 社区标签防止误挂 `65535:666` 黑洞**：执行 `vtysh -c "show bgp ipv4 unicast <本网/24前缀>"` 检查 `Community:` 行。判据：生产 `/24`–`/20` 业务前缀上严禁存在 `65535:666`（`BLACKHOLE`）或误挂的 `65535:65281`（`NO_EXPORT`）；黑洞标签仅允许出现在经掩码强校验的受攻击 `/32` 单 IP 上。
- [ ] **7. 用 `dig +subnet` 验证权威 GeoDNS 与 ECS `/24` 分流精度**：针对不同地区客户端网段执行 `dig @<权威NS> <业务域名> +subnet=<受损客户端/24>` 与 `dig @8.8.8.8 <业务域名>`。判据：返回的 `SCOPE` 掩码符合预期（如 `/24`），且下发的 VIP 对应物理就近且健康的 PoP，未因 GeoIP 库陈旧把亚太用户指派至欧美机房。
- [ ] **8. 识别并消除 Anycast「长号绕远（Trombone Routing）」**：请求边缘诊断接口（如 Cloudflare 站点的 `curl -s https://<域名>/cdn-cgi/trace` 读取正文 `colo=` 字段，或 `curl -sI https://<域名>` 检查 `cf-ray` / `X-Edge-PoP` 响应头）比对客户端所在城市与实际命中的 PoP 代码。判据：同城或邻国访问 `RTT <= 30 ms`；若新加坡客户端命中洛杉矶 PoP（`RTT >= 130 ms`），立即在 GSLB 中为该眼球 ASN/子网覆写指向本地单播/PNI VIP。
- [ ] **9. 审计上游 IRR `route` 对象同步与 RFC 8212 策略绑定**：执行 `bgpq4 -4 -l PL-SELF AS<本网ASN>` 对照 RADb / RIPE / APNIC 注册记录，并查 `bgp ebgp-requires-policy`。判据：新启用的全部公网前缀均已在 RIR/IRR 创建匹配的 `route` / `route6` 对象（防上游夜间自动刷新过滤器时误拦），且全部 eBGP 会话均显式绑定出入站 `route-map`。
- [ ] **10. 验证 Anycast 重收敛期间的四层长连接存活率**：在机房内模拟单台边缘节点排空或 BGP 路径切换，采集边缘网关 `TCP RST` 发送率与 `Unimog` / `Maglev` 代转包计数（`ethtool -S` / XDP map 统计）。判据：节点上下线或 ECMP 扰动期间，存量活跃 TCP 与带 `Connection ID` 的 QUIC 流异常断连率 `< 0.01%`。
- [ ] **11. 晚高峰拥塞执行先检余量、先出后入平滑逃生**：当某 PNI/IXP 丢包 `>= 1%` 或排队时延上升时，先查备选 Transit 与邻近 PoP 利用率。判据：确认备选容量水位 `< 75%` 后，先将拥塞口入站 `LOCAL_PREF` 压至 `50` 切走出向包，再挂 `65535:0`（`GSHUT`）与下调 GSLB 权重排空入向包，全程执行 `clear bgp ... soft` 软刷新，严禁硬拍端口。
- [ ] **12. 巡检全局自动撤流防自锁熔断阈值**：核查 Anycast 健康检查守护进程与 GSLB 全局控制器配置。判据：已硬编码最少 `75%` 核心 PoP 强制在线（`Fail-Open`）底线，探活脚本无任何跨机房数据库或中心鉴权外部依赖，且带外管理 `/24` 具备物理与 AS 双独立逃生通道。

---

## 延伸阅读

- 📎 [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：硬件 FIB 最长前缀匹配（LPM）为什么能在微秒级压倒一切路由协议属性，以及非对称路径下的内核 `rp_filter` 陷阱。
- 📎 [NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)：递归与权威 DNS 解析链路、TTL 缓存失效下限公式，以及 QUIC `Connection ID` 抗四元组漂移的底层报文结构。
- 📎 [NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md)：流量进入边缘 Anycast PoP 后，如何借自建海陆光缆与 SRv6 流量工程低延迟回源至核心数据中心。
- 📎 [NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md)：在 GSLB 与网关层之上，业务数据与有状态会话如何完成跨地域单元化切流与容灾演练。
- 📎 [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：Anycast 清洗中心硬抗 Tbps 级攻击的数据面实现，以及公开全球级 BGP 配置撤空事故深度复盘。
- 📎 [SRE-RunBook · 流量调度与故障切换](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)：跨层流量逃逸决策矩阵、止血切换剧本与防雪崩容量门禁。

---

## 参考文献

[1] Yakov Rekhter, Tony Li & Susan Hares (Eds.). A Border Gateway Protocol 4 (BGP-4). RFC 4271 (2006) [https://datatracker.ietf.org/doc/html/rfc4271](https://datatracker.ietf.org/doc/html/rfc4271)

[2] Joe Abley & Kurtis Lindqvist. Operation of Anycast Services. RFC 4786 (2006) [https://datatracker.ietf.org/doc/html/rfc4786](https://datatracker.ietf.org/doc/html/rfc4786)

[3] Matt Lepinski & Stephen Kent. An Infrastructure to Support Secure Internet Routing. RFC 6480 (2012) [https://datatracker.ietf.org/doc/html/rfc6480](https://datatracker.ietf.org/doc/html/rfc6480)

[4] Pradosh Mohapatra et al. BGP Prefix Origin Validation. RFC 6811 (2013) [https://datatracker.ietf.org/doc/html/rfc6811](https://datatracker.ietf.org/doc/html/rfc6811)

[5] Carlo Contavalli, Wilmer van der Gaast, David Lawrence & Warren Kumari. Client Subnet in DNS Queries. RFC 7871 (2016) [https://datatracker.ietf.org/doc/html/rfc7871](https://datatracker.ietf.org/doc/html/rfc7871)

[6] Kotikalapudi Sriram, Doug Montgomery, Danny McPherson, Eric Osterweil & Brian Dickson. Problem Definition and Classification of BGP Route Leaks. RFC 7908 (2016) [https://datatracker.ietf.org/doc/html/rfc7908](https://datatracker.ietf.org/doc/html/rfc7908)

[7] Thomas King, Christoph Dietzel, Job Snijders, Gert Doering & Greg Hankins. BLACKHOLE Community. RFC 7999 (2016) [https://datatracker.ietf.org/doc/html/rfc7999](https://datatracker.ietf.org/doc/html/rfc7999)

[8] Pierre Francois, Bruno Decraene, Cristel Pelsser, Keyur Patel & Clarence Filsfils. Graceful BGP Session Shutdown. RFC 8326 (2018) [https://datatracker.ietf.org/doc/html/rfc8326](https://datatracker.ietf.org/doc/html/rfc8326)

[9] Jared Mauch, Job Snijders & Greg Hankins. Default External BGP (EBGP) Route Propagation Behavior without Policies. RFC 8212 (2017) [https://datatracker.ietf.org/doc/html/rfc8212](https://datatracker.ietf.org/doc/html/rfc8212)

[10] Yossi Gilad, Sharon Goldberg, Kotikalapudi Sriram, Job Snijders & Ben Maddison. The Use of maxLength in the Resource Public Key Infrastructure (RPKI). RFC 9319 (2022) [https://datatracker.ietf.org/doc/html/rfc9319](https://datatracker.ietf.org/doc/html/rfc9319)

[11] Alexander Azimov, Eugene Bogomazov, Randy Bush, Keyur Patel, Job Snijders & Kotikalapudi Sriram. BGP AS_PATH Validation Based on Autonomous System Provider Authorization (ASPA) Objects. IETF Internet-Draft (Active) [https://datatracker.ietf.org/doc/html/draft-ietf-sidrops-aspa-verification](https://datatracker.ietf.org/doc/html/draft-ietf-sidrops-aspa-verification)

[12] Kok-Kiong Yap et al. Taking the Edge off with Espresso: Scale, Reliability and Programmability for Global Internet Peering. ACM SIGCOMM (2017) [https://dl.acm.org/doi/10.1145/3098822.3098854](https://dl.acm.org/doi/10.1145/3098822.3098854)

[13] Danielle E. Eisenbud et al. Maglev: A Fast and Reliable Software Network Load Balancer. USENIX NSDI (2016) [https://research.google/pubs/maglev-a-fast-and-reliable-software-network-load-balancer/](https://research.google/pubs/maglev-a-fast-and-reliable-software-network-load-balancer/)

[14] David Wragg. Unimog - Cloudflare's edge load balancer. Cloudflare Blog (2020) [https://blog.cloudflare.com/unimog-cloudflares-edge-load-balancer/](https://blog.cloudflare.com/unimog-cloudflares-edge-load-balancer/)

[15] Tom Strickx. How Verizon and a BGP Optimizer Knocked Large Parts of the Internet Offline Today. Cloudflare Blog (2019) [https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)

[16] RIPE NCC. YouTube Hijacking: A RIPE NCC RIS Case Study (2008) [https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)

[17] Brandon Schlinker et al. Engineering Egress with Edge Fabric: Steering Oceans of Content to the World. ACM SIGCOMM (2017) [https://dl.acm.org/doi/10.1145/3098822.3098853](https://dl.acm.org/doi/10.1145/3098822.3098853)

[18] Internet Society / MANRS. MANRS Implementation Guide for Network Operators [https://www.manrs.org/netops/guide/](https://www.manrs.org/netops/guide/)

[19] RIPE NCC. RIPEstat Data API Documentation [https://stat.ripe.net/docs/data_api](https://stat.ripe.net/docs/data_api)
[20] Jana Iyengar & Martin Thomson (Eds.). QUIC: A UDP-Based Multiplexed and Secure Transport. RFC 9000 (2021) [https://datatracker.ietf.org/doc/html/rfc9000](https://datatracker.ietf.org/doc/html/rfc9000)

---

上一篇：[NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md) · [目录](./README.md) · 下一篇：[NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md)


