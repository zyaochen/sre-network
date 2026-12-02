# NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘

> **一句话**：公网边界同时面对两股足以抹平可用性的力量——门外是放大 `51,000` 倍的 Tbps 级反射洪峰、打穿内核状态表的千万级 Mpps `SYN` 洪水与绕过流配额的 `398M rps` 七层快重置攻击；门内则是缺少仿真与隔离的一行路由策略或配置快通道推送。高可靠边界必须用 Anycast 摊平、`XDP SYN Proxy` 零内存代答与 `/24` BGP 清洗扛住外部攻击，同时用离线验算、单机死人开关、`75%` 最小宣告底线与异构 AS 独立带外网锁住自身变更。
>
> 🎯 **这篇文档解决什么问题**：把多活流量推上公网边界（见 [NET-11](./11-internet-bgp-anycast.md)、[NET-12](./12-multi-dc-ha.md)）后，SRE 常遇到两类致命现场：一是外部 DDoS 突袭——入向带宽飙至 `1.35 Tbps` 塞死对等口，或几 Gbps 伪造 `SYN` 包数秒内撑爆有状态防火墙 `nf_conntrack` 表，或少量 TLS 连接靠 `HTTP/2` 帧时间差打出上亿 `rps` 压垮网关 CPU；二是内部变更自毁——删错一行 `prefix-list` 把半个骨干网吸进单城，下发畸形 `BGP Flowspec` 触发全球路由器递归崩溃，或一条维护指令连环撤空全部权威 DNS 宣告并锁死机房门禁与带外控制台。本篇打通三层抗 DDoS 数据面与网络可靠性工程（NRE）变更护栏。
>
> 使用方式：第 1 章拆解三四层反射放大、状态表耗尽（`SYN Cookies` 与 `XDP SYN Proxy`）及 `HTTP/2 Rapid Reset`；第 2 章对比 Anycast、RTBH 黑洞、`/24` BGP 清洗 + GRE 回源与 `BGP Flowspec`；第 3 章解剖 Meta、Cloudflare、Fastly 与 AWS 四起全球瘫痪；第 4 章落地 Batfish 仿真、金丝雀、死人开关与独立带外网。线上应急或变更前核查可直接翻到第 5 章 13 项 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **反射放大的根源是公网源 IP 伪造，抗 Tbps 洪峰必须推向 Anycast 边缘与 `/24` 清洗中心**。伪造源 IP 向公网 `UDP 11211`（Memcached）发 `15 B` 请求即可诱发 `750 KiB` 响应，带宽放大达 `51,000` 倍（`51000x`）[[6]](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks)；2018-02-28 GitHub 遭 `1.35 Tbps` / `126.9 Mpps` 攻击，靠 BGP 宣告 `/24` 切入 Akamai 清洗网并经 GRE 回注净流，在 `10 min` 内止损[[7]](https://github.blog/news-insights/company-news/ddos-incident-report/)。只要仍有接入网未落地 BCP 38（RFC 2827）源地址过滤，单机房硬扛必败[[1]](https://datatracker.ietf.org/doc/html/rfc2827)。
- **公网边界开启有状态 `conntrack` 等于预埋自爆引信，抗 `SYN` 洪水必须在网卡 XDP 层实现 `0 B` 内存代答**。百万 Mpps 伪造 `SYN` 数秒即可填满半连接队列或 `nf_conntrack` 表[[2]](https://datatracker.ietf.org/doc/html/rfc4987) [[10]](https://docs.kernel.org/networking/ip-sysctl.html)。边界必须在 `raw` 表标记 `NOTRACK`，开启 `SYN Cookies` 将时间戳与 MSS 编入初始序列号[[2]](https://datatracker.ietf.org/doc/html/rfc4987)，并在网卡驱动层挂载 `XDP SYN Proxy`（如 Cloudflare eBPF 防线与 Meta Katran），在分配 `sk_buff` 前线速弹回伪造握手包[[8]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/) [[9]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。
- **七层攻击已演进为复用单条加密连接压榨流状态机，网关必须同时计量活跃流与累计取消率**。2023 年 8 月 `HTTP/2 Rapid Reset`（CVE-2023-44487）在单条 TLS 连接内连发 `HEADERS` 与 `RST_STREAM`，秒释放 `100` 并发流配额却让后端空转，峰值达 `201M rps`–`398M rps`[[11]](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/) [[12]](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)。网关须限制单连接新建流总数，取消率 `> 50%` 时立即发 `GOAWAY` 断连。
- **RTBH 黑洞、BGP 清洗与 Flowspec 构成三级路由止损梯队，但畸形 Flowspec 本身足以打垮全球骨干**。RFC 7999 黑洞社区 `65535:666` 在 `5–30 s` 内丢弃 `/32` 受害单 IP 全部流量（业务 `100%` 中断）[[4]](https://datatracker.ietf.org/doc/html/rfc7999)；核心网段应走 `/24` 清洗牵引 + GRE 回源（扣 `24 B` 封装头、内层 MTU 钳为 `1476 B`）[[3]](https://datatracker.ietf.org/doc/html/rfc2784)；RFC 8955 `BGP Flowspec` 可在 `5–15 s` 下发五元组 ACL，但 2020-08-30 曾因畸形规则触发 CenturyLink BGP 递归环路，致全球流量跌 `3.5%`、瘫痪 `4.5 h`[[5]](https://datatracker.ietf.org/doc/html/rfc8955) [[13]](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)。
- **打停巨头数小时的往往是自身变更，防全局自锁必须死守四道机械护栏**。Meta 2021-10-04 断网 `6 h`、Cloudflare 2020-07-17 流量跌 `50%` 持续 `27 min`、Fastly 2021-06-08 全球 `85%` 报错持续 `49 min`、AWS `us-east-1` 2021-12-07 管控拥塞 `7 h`，共同指向三大反模式：全网秒级直推的配置快通道、健康检查联动撤空 BGP、带外与生产共网[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/) [[15]](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/) [[16]](https://www.fastly.com/blog/summary-of-june-8-outage) [[17]](https://aws.amazon.com/message/12721/)。唯有落地 Batfish 离线仿真[[18]](https://dl.acm.org/doi/10.1145/2785956.2787472)、`commit confirmed 5` 死人开关[[19]](https://docs.frrouting.org/en/latest/bgp.html)、分波次灰度、`75%` 最小活跃 PoP 底线与独立 AS 带外网，才能锁死爆炸半径。

围绕全书四个核心维度，本篇补齐跨机房与公网多活（[NET-10](./10-dci-backbone-srv6.md)–[NET-12](./12-multi-dc-ha.md)）的防护与护栏闭环：**连通与寻址**拆解 Anycast、`/32` RTBH、`/24` 清洗牵引与 GRE 回注（`1476 B` MTU）；**容量与排队**量化 `51,000x` 反射放大、`nf_conntrack`/`SYN` 队列耗尽与 `398M rps` 流风暴；**故障域与收敛**复盘五起全球瘫痪中单点变更演变为全局撤空或管控死锁的机理；**可观测与护栏**落地 Batfish 建模、渐进灰度、自动回滚与三独立带外逃生网。

![边界存活靠四层防线协同，任何一层打穿都会级联停服](assets/13-edge-ddos-outages/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与机制 | 首选观测与处置命令 |
|---|---|---|---|
| 第 1 章 · 三层 DDoS 攻击形态 | 为什么带宽没满业务却全超时？`XDP SYN Proxy` 与 `Rapid Reset` 各自卡在哪一层？ | RFC 2827/4987、`SYN Cookies`、CVE-2023-44487 | `nstat -az TcpExtTCPReqQFullDoCookies`、`bpftool prog` |
| 第 2 章 · BGP 黑洞与清洗调度 | 被打 `1.35 Tbps` 时该挂 `65535:666` 还是切 `/24` 清洗？GRE 回源为何会引发大包黑洞？ | RFC 7999、RFC 2784 GRE、RFC 8955 Flowspec | `ip tunnel add gre-scrub`、`nft add rule ... maxseg` |
| 第 3 章 · 全球级网络瘫痪解剖 | 一条维护命令或合法客户配置，怎样在几秒内把全球 CDN 与云巨头彻底打停？ | 联动撤流、空 `prefix-list`、配置快通道、管控共网 | 复盘 Meta / Cloudflare / Fastly / AWS 故障链 |
| 第 4 章 · 网络变更护栏（NRE） | 怎样在配置推上路由器前静态抓出路由泄露？万一全网失联靠什么通道进机房救火？ | Batfish、`commit confirmed 5`、`75%` 最小宣告底线 | PyBatfish 断言脚本、独立 AS 带外串口 |
| 第 5 章 · 应急与门禁 Runbook | 告警响起后 `3 min` 内如何区分外部攻击与内部误变更？高危路由变更上线前查哪几项？ | 四象限定界矩阵、13 步标准化执行门禁 | `ethtool -S`、`conntrack -S`、`vtysh` 软刷新 |

---

## 第 1 章 · DDoS 攻击的三层形态：打满带宽（Volumetric）、耗尽协议状态（State-Exhaustion）与打穿应用（L7）

DDoS 攻击的本质是用廉价不对称流量耗尽目标链路中最稀缺的资源。按瓶颈位置划分为三层形态：**塞满物理管道的三四层体积洪峰（Volumetric）**、**填满内核与防火墙状态表的四层协议耗尽（State-Exhaustion）**，以及**榨干网关与业务算力的七层洪泛（L7 Flood）**。

### 1.1 三四层带宽反射放大（Volumetric）：`51,000` 倍 Memcached 洪峰与 BCP 38 根因

现代超大规模体积攻击大多采用**无连接 UDP 反射放大**[[6]](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks)：攻击者利用允许**源 IP 伪造（IP Spoofing）**的肉鸡，把 UDP 请求源地址篡改为受害者 VIP 向全网开放反射器发包，诱导海量膨胀响应砸向受害者。记请求字节数为 $`B_{\text{req}}`$、响应总字节数为 $`B_{\text{resp}}`$，带宽放大倍数定义为 $`\text{BAF} = B_{\text{resp}} / B_{\text{req}}`$。据 CISA / US-CERT 通告 `TA14-017A` 与 `TA18-045A` 实测[[6]](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks)，五类典型协议放大倍率跨越三个数量级：

- **SSDP（`UDP 1900`）**：家用路由与物联网设备反射，平均放大 **`30.8x`**；
- **DNS（`UDP 53` `ANY` + DNSSEC）**：携带长 `RRSIG` 签名与 EDNS0 大包，平均放大 **`54x`**；
- **CLDAP（`UDP 389`）**：目录属性查询反射，平均放大 **`56.8x`**；
- **NTP（`UDP 123` `monlist`）**：单次返回最近 **`600` 条**客户端通信记录，平均放大 **`556.9x`**[[6]](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks)；
- **Memcached（`UDP 11211`）**：旧版默认裸开无鉴权 `UDP 11211`；攻击者预写入大键值后仅发 **`15 B`** `get` 请求即可触发 **`750 KiB`** 分片连吐，带宽放大最高达 **`51,000x`（`51000` 倍）**[[6]](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks) [[7]](https://github.blog/news-insights/company-news/ddos-incident-report/)，仅凭 `27 Mbps` 伪造上行即可撬动 `1.35 Tbps` 洪峰。

![Memcached 反射把带宽放大 51000 倍，源地址伪造是祸根](assets/13-edge-ddos-outages/fig-02.svg)

**GitHub `2018-02-28` `1.35 Tbps` 攻击复盘**[[7]](https://github.blog/news-insights/company-news/ddos-incident-report/)：当日 `17:21 UTC`，逾十万台公网 Memcached 实例同时向 `github.com` 倾泻 `UDP 11211` 反射包，峰值达 **`1.35 Tbps` / `126.9 Mpps`**，瞬间打穿自建边缘上联。`17:26` 值班团队通过 BGP 将前缀切入 Akamai Prolexic 清洗网滤除 `UDP 11211` 流量，至 `17:30`（不到 **`10 min`**）即恢复正常服务[[7]](https://github.blog/news-insights/company-news/ddos-incident-report/)。反射攻击之所以横行，根因在于部分 ISP 未执行 **BCP 38 / RFC 2827（网络入口源地址过滤）**[[1]](https://datatracker.ietf.org/doc/html/rfc2827)——若接入层全部开启严格 uRPF 丢弃源 IP 非本客户合法子网的出向包，伪造包在第一跳就会被清零。

### 1.2 四层协议与状态表耗尽：`conntrack` 灾难、`SYN Cookies` 与 `XDP SYN Proxy`

四层状态耗尽攻击总带宽往往仅 `2 Gbps`–`10 Gbps`，却全由 `64 B` 最小帧伪造 `TCP SYN` 组成（`10 Gbps` 线速达 `14.88 Mpps`，见 [NET-01](./01-l2-l3-mtu.md)），数秒内即可打穿两处有状态内存表[[2]](https://datatracker.ietf.org/doc/html/rfc4987) [[8]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)：

1. **内核 `SYN` 半连接队列溢出**：标准握手收到 `SYN` 需分配约 `256 B`–`304 B` 的 `request_sock` 并重传等待 `63 s`（`tcp_synack_retries = 5`）[[10]](https://docs.kernel.org/networking/ip-sysctl.html)；即便 `tcp_max_syn_backlog = 65,536`，面对 `1 Mpps` 伪造 `SYN` 仅需 **`65.5 ms`** 即 `100%` 塞死。
2. **有状态防火墙 `nf_conntrack` 爆表**：加载 `nf_conntrack` 后（见 [NET-05](./05-linux-netstack.md)），每个随机四元组伪造 `SYN` 都会新建约 `320 B` 表项并驻留 `60 s`。在常见 `nf_conntrack_max = 1,048,576` 下，仅 **`20,000 pps`** 随机 `SYN` 在 **`52.4 s`** 内即可填满全表，刷出 `nf_conntrack: table full` 阻断一切新连接。

边界抗状态耗尽必须剥离 `conntrack`，并用两级无状态握手延迟内存分配：

#### 第一级：无状态 `SYN Cookies`（Bernstein 算法与 Linux `tcp_syncookies`）

开启 `net.ipv4.tcp_syncookies = 2` 后[[2]](https://datatracker.ietf.org/doc/html/rfc4987) [[10]](https://docs.kernel.org/networking/ip-sysctl.html)，内核收到 `SYN` 时**分配 `0 B` 内存**，直接将状态编入 `32 bit` 初始序列号 $`\text{ISN}_c`$ 发回：

$$
\text{ISN}_c = \underbrace{(t \bmod 32)}_{\text{高 } 5\text{ bit 慢时钟}} \ll 27 \;\Big|\; \underbrace{m}_{\text{3 bit MSS 索引}} \ll 24 \;\Big|\; \underbrace{\big(H(K_1, \text{SIP}, \text{DIP}, \text{SPort}, \text{DPort}, t) + \text{ISN}_{\text{client}}\big) \bmod 2^{24}}_{\text{低 } 24\text{ bit SipHash 签名 } s}
$$

其中 `t` 每 `64 s` 递增 `1` 次（限 `2 min` 窗口），`m` 编码 `8` 档常用 MSS，`s` 为四元组哈希签名。唯有真实客户端回传 `ACK`（确认号 $`\text{ack\_seq} = \text{ISN}_c + 1`$）通过验签时，内核才分配 `sock` 结构；伪造源地址永不回 `ISN_c + 1`，占用严格为 **`0 B`**。配合 `tcp_timestamps = 1`，Linux 还将 `WScale`、`SACK` 与 `ECN` 藏入 `TSval` 低 `6 bit`，由客户端 `TSecr` 回显无损还原[[8]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。

#### 第二级：边缘网卡驱动层 `XDP / eBPF SYN Proxy`

若 `20 Mpps` 伪造 `SYN` 涌入内核栈，分配 `sk_buff` 与软中断仍会吃满 CPU（见 [NET-09](./09-microburst-kernel-bypass.md)）。Cloudflare `p0f` + BPF `rakelimit`[[8]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)、Meta Katran[[9]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/) 与 Linux `iptables SYNPROXY` + `xdp_synproxy`[[10]](https://docs.kernel.org/networking/ip-sysctl.html) 将代答前移至网卡 RX Ring 的 XDP 钩子，单核可处理 **`5 Mpps`–`15 Mpps`**：

![XDP SYN Proxy 在驱动层代答握手，伪造包零内存落盘](assets/13-edge-ddos-outages/fig-03.svg)

1. **驱动层原地代答（阶段 1）**：XDP 在 `sk_buff` 分配前解析 `SYN`，剔除异常 `p0f` 指纹包后原地对调 MAC/IP/端口、填入 Cookie $`\text{ISN}_c`$，经 `XDP_TX` 直接弹回 `SYN+ACK`，全程 `0 B` 状态落盘。
2. **Cookie 验签与双向序号缝合（阶段 2）**：真实客户端回传携带 `ISN_c + 1` 的 `ACK` 验签通过后，代理才与后端完成三次握手获取真实服务端序号 $`\text{ISN}_s`$，并在连接期间线速改写序号差 $`\Delta = \text{ISN}_c - \text{ISN}_s \pmod{2^{32}}`$[[10]](https://docs.kernel.org/networking/ip-sysctl.html)：

```bash
# 1. raw 表对公网入向 SYN 标记 notrack 彻底绕开 conntrack
nft add table inet raw_ddos
nft add chain inet raw_ddos prerouting '{ type filter hook prerouting priority raw; policy accept; }'
nft add rule inet raw_ddos prerouting tcp dport '{ 80, 443 }' tcp flags syn / fin,syn,rst,ack notrack
# 2. 常开无状态 SYN Cookies 与时间戳选项编码，观测每秒触发与校验计数
sysctl -w net.ipv4.tcp_syncookies=2 net.ipv4.tcp_timestamps=1 net.netfilter.nf_conntrack_tcp_loose=0
nstat -az TcpExtTCPReqQFullDoCookies TcpExtSyncookiesSent TcpExtSyncookiesValidated TcpExtSyncookiesFailed
```

### 1.3 七层应用洪泛（L7 Flood）：TLS 指纹与 `HTTP/2 Rapid Reset`（`398M rps`）

真实 IP 肉鸡可穿过 `SYN Proxy` 完成 TLS 握手发起七层洪泛，其代表是 **2023 年 8 月爆发的 `HTTP/2 Rapid Reset`（CVE-2023-44487）**[[11]](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/) [[12]](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)。标准 `HTTP/2` 默认下发 `SETTINGS_MAX_CONCURRENT_STREAMS = 100`，正常单连接吞吐受限于 $`R_{\max}^{\text{normal}} = 100 / \text{RTT}`$（如 $`50\text{ ms}`$ RTT 下仅 `2,000 rps`）。攻击者利用流取消与后端执行的时间差彻底绕开了配额：

![HTTP/2 Rapid Reset 靠秒发 RST_STREAM 绕开并发上限](assets/13-edge-ddos-outages/fig-04.svg)

攻击者在 `1` 条已建连 TLS 通道内同包打包成千上万对 `HEADERS` + 紧跟 `RST_STREAM`：前端代理读到 `HEADERS` 立即解压并异步派发后端，微秒后读到 `RST_STREAM` 便将流置为 `closed` **当场释放 `100` 并发配额**，而上游协程仍在空转消耗 CPU。仅约 `20,000` 台肉鸡就在 Cloudflare 打出 **`201M rps`**[[11]](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/)、在 Google Cloud 创下 **`398M rps`** 历史峰值[[12]](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)。边缘网关（见 [NET-16](./16-gateway-service-mesh.md) 与 [nginx 系列](https://zyaochen.github.io/nginx-devops/ops/08-tls-http2-http3/)）须叠加三项防御：① 限制单连接总流数（如 `http2_max_requests 1000`），累计流 `> 100` 且 **`RST_STREAM` 取消比例 `> 50%`** 时直接回 `GOAWAY` 断连；② 提取 `JA3/JA4` TLS 指纹与 `HTTP/2 SETTINGS` 指纹限流压测工具；③ 向后端同步传播上下文取消信号。

---

## 第 2 章 · Anycast 稀释、RTBH 黑洞路由与 BGP Flowspec 清洗调度

当攻击流量攀至数百 Gbps 乃至 Tbps 级时，单机房上联光纤（如双路 `100 Gbps` Transit）会在上游出口队列处率先塞满丢包，突破物理管道瓶颈必须依靠公网 BGP 路由调度。

### 2.1 Anycast 流域稀释算术与源站真实 IP 隔离铁律

**BGP Anycast（RFC 4786）**允许全球数百个边缘 PoP 同时宣告同一 `/24` 前缀（见 [NET-11](./11-internet-bgp-anycast.md)），在遭遇全球僵尸网络围攻时天然化身为分布式海绵。单播源站若仅有 `2 × 100 Gbps = 200 Gbps` 上联，面对 `1.35 Tbps` 洪峰过载达 $`6.75\times`$，丢包率约 $`85.2\%`$；而部署在 $`N = 200`$ 个 PoP（总容量 `40 Tbps`）的 Anycast 网时，公网各反射器按最短 `AS_PATH` 就近入网，即便热点 PoP 承受均值 `3–5` 倍倾斜，单点洪峰也仅 `20 Gbps`–`35 Gbps`，本地网卡 `XDP` 即可线速消化。

Anycast 防护的生死红线是**源站真实单播 IP（Origin IP）绝对保密与硬件白名单锁死**：一旦历史 DNS、证书透明度日志（`crt.sh`）或邮件 `SPF` 头暴露源站单播 IP，攻击者绕过 Anycast 直打 `50 Gbps` 即可破防。源站必须轮换曾暴露网段，并在边界硬件 ACL 中默认丢弃一切非清洗中心 / 非 CDN 回源网段或非专用隧道的公网直连包。

### 2.2 三级 BGP 路由止损对比：RTBH 黑洞、`/24` 清洗牵引 + GRE 与 Flowspec

未自建百 Tbps Anycast 边缘的企业，在公网边界拥有三件标准化 BGP 调度武器：**RTBH 远端黑洞（RFC 7999）**[[4]](https://datatracker.ietf.org/doc/html/rfc7999)、**`/24` BGP 清洗牵引 + GRE 回注（RFC 2784）**[[3]](https://datatracker.ietf.org/doc/html/rfc2784) [[7]](https://github.blog/news-insights/company-news/ddos-incident-report/) 与 **BGP Flowspec（RFC 8955）**[[5]](https://datatracker.ietf.org/doc/html/rfc8955)：

![RTBH 弃车保帅，BGP 清洗牵引与 Flowspec 保业务存活](assets/13-edge-ddos-outages/fig-05.svg)

- **① RTBH 远端触发黑洞（RFC 7999 `65535:666`）**：当非核心单 IP（如 `198.51.100.42`）被打爆上联威胁同机房核心业务时，向上游宣告带 `65535:666` 社区的 `/32` 路由[[4]](https://datatracker.ietf.org/doc/html/rfc7999)。上游在 **`5–30 s`** 内于骨干入向边缘将该 `/32` 指向 `Null0` 线速丢弃，护住同段其余 `255` 个 IP，代价是**受害单 IP 业务 `100%` 中断**。自动化脚本必须硬锁掩码等于 `/32`（IPv6 `/128`），严禁误标 `/24` 生产段。
- **② `/24` BGP 清洗牵引 + GRE 回注**：保护核心主入口 VIP 的标准架构[[3]](https://datatracker.ietf.org/doc/html/rfc2784) [[7]](https://github.blog/news-insights/company-news/ddos-incident-report/)。平时源站仅发 `/20` 汇总；遇袭时签约清洗中心在全球 Anycast 节点广播 **`/24` 明细前缀**，借 LPM 在 **`1–10 min`** 内吸走全部流量（如 GitHub `2018-02-28` 在 `10 min` 内切走 `1.35 Tbps` / `126.9 Mpps` 洪峰）。清洗池滤除 `UDP 11211` 等脏包后，经 **GRE 隧道（RFC 2784）**将净流直送源站，源站解封装后经本地公网**非对称直连回包**：

![清洗中心靠 /24 明细吸走洪峰，洗净流量经 GRE 回源](assets/13-edge-ddos-outages/fig-06.svg)

注意 **GRE 封装 `24 B` MTU 陷阱**（`20 B` 外层 IP 头 + `4 B` GRE 头，见 [NET-01](./01-l2-l3-mtu.md)）：`1,500 B` 公网路径下隧道内层 MTU 降至 $`1{,}500 - 24 = 1{,}476\text{ B}`$，内层 TCP MSS 须同步钳至 $`1{,}476 - 40 = 1{,}436\text{ B}`$，且因入向走隧道、出向走物理口非对称转发，必须关闭隧道口 `rp_filter`：

```bash
ip tunnel add gre-scrub mode gre remote 203.0.113.10 local 192.0.2.10 ttl 64
ip link set gre-scrub mtu 1476 up && ip addr add 10.254.254.2/30 dev gre-scrub
sysctl -w net.ipv4.conf.gre-scrub.rp_filter=0
nft add rule ip filter forward iifname "gre-scrub" tcp flags syn / syn,rst tcp option maxseg size set 1436
```

### 2.3 BGP Flowspec（RFC 8955）与 CenturyLink `2020-08-30` 全球 `4.5 h` 瘫痪

**RFC 8955（BGP Flowspec，SAFI `133`）**允许在 **`5–15 s`** 内把五元组、包长、TCP 标志位等规则及 `traffic-rate 0` 丢弃/限速 $`X\text{ bps}`$ 动作直接推入全网边界路由器硬件 **TCAM**，无需搭隧道即可精准滤除 `UDP 11211` 并保留同 IP 的 `TCP 443`[[5]](https://datatracker.ietf.org/doc/html/rfc8955) [[19]](https://docs.frrouting.org/en/latest/bgp.html)。但 TCAM 容量有限，且缺乏门禁的 Flowspec 极度危险：**2020-08-30 `10:04 UTC`**，CenturyLink / Level(3)（`AS3356`）因一条缺失严格前缀约束的畸形通配 Flowspec 规则波及骨干 `TCP 179` 控制面，触发路由器 BGP 进程递归查找环路与连环重启风暴，致全球互联网流量骤降 **`3.5%`**，耗费 **`4.5 h`** 才彻底冷启动恢复[[13]](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)。

---

## 第 3 章 · 四起全球级网络瘫痪解剖：打垮大厂的往往是自己发出去的一行变更

面对外部 `1.35 Tbps` 或 `398M rps` 攻击，头部平台通常在 `10 min` 内即可化解；真正造成数十分钟乃至 **`6–7 h`** 全球停摆的灭顶之灾，几乎无一例外源于自身发出的维护指令、路由删改或绕过灰度的配置推送。将 CenturyLink 与 **2020–2021 年四起著名全球瘫痪**并置，可清晰看清爆炸半径失控的共性机理：

![五起全球级网络瘫痪均因单点变更缺乏爆炸半径隔离](assets/13-edge-ddos-outages/fig-07.svg)

### 3.1 Meta `2021-10-04`（约 `6 h`）：骨干断连触发权威 DNS 全局撤流与带外门禁自锁

2021-10-04 `15:39 UTC`，Facebook、Instagram 与 WhatsApp 域名及路由前缀从全球互联网 **`100%` 蒸发**，断网约 **`6 h`**[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)：
1. **维护指令误斩全网骨干**：例行评估全球骨干带宽容量的命令触发审计工具潜伏缺陷，绕过安全拦截，瞬间断开了所有核心数据中心与边缘骨干网的全部互联链路[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。
2. **权威 DNS 全局联动撤回（Global Correlated Withdrawal）**：边缘 Anycast 权威 DNS 设有自愈逻辑——「若连不上核心数据中心则自动撤回对公网的 BGP 宣告」。当天骨干全断导致全球 `100%` 边缘节点同时判定失联，同步向上游发送 BGP `WITHDRAW`，全球递归 DNS 彻底丢失 Meta 权威解析[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。
3. **带外与物理门禁死锁**：内部运维工具、SSO 鉴权、远程带外（OOB）跳板机全依赖同一套已瘫痪的内部 DNS 与骨干网；工程师赶赴机房现场串口抢修时，连智能工牌门禁也因无法连回内部网络鉴权而锁死，动用物理破拆才进入机柜恢复路由[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。

### 3.2 Cloudflare `2020-07-17`（`27 min`，流量跌 `50%`）：删匹配条件留裸 `accept` 吸干骨干网

2020-07-17 `21:12`–`21:39 UTC`，纽瓦克（`EWR`）光纤故障抢修期间，工程师计划在亚特兰大（`ATL`）JUNOS 路由器停用本地前缀通告项（本应执行 `deactivate ... term 6-atl-prefixes`），却误删了内部的 `from prefix-list 6-atl-prefixes` 条件行[[15]](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)：

```text
/* 误删 from 条件后：在 JUNOS 语义中等价于无条件匹配全网所有路由并赋权重 200 */
term 6-atl-prefixes {
    then { local-preference 200; accept; }
}
```

缺失 `from` 的策略项默认匹配全部路由并打上高于全网默认值（`100`）的 `local-preference 200`，亚特兰大瞬间向全骨干宣告「全网所有机房最佳出口都在 `ATL`」，吸干跨洲流量压垮单城路由器 CPU，致全球流量下跌 **`50%`** 达 **`27 min`**[[15]](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)。

### 3.3 Fastly `2021-06-08`（约 `49 min`，`85%` 报错）：合法客户配置经快通道秒级引爆潜伏缺陷

2021 年 5 月合入边缘 VCL 编译器的冷门指针缺陷熬过了三周分波次代码灰度并铺满全网；`2021-06-08 09:47 UTC`，单一客户提交一次完全合法的配置更新，经绕过分区域灰度的**秒级全局配置快通道（Config Fast-Path）**瞬间激活全网节点崩溃，导致全球 **`85%`** 请求返回 `503` 错误，历时约 **`49 min`**[[16]](https://www.fastly.com/blog/summary-of-june-8-outage)。这证明**任何秒级直推全网的动态规则与配置，其爆炸半径等同于全网强推二进制补丁**。

### 3.4 AWS `us-east-1` `2021-12-07`（约 `7 h`）：内部扩容连接风暴塞死运维与 DNS 承载网

`2021-12-07 15:30 UTC`，美东 `us-east-1` 托管内部网络服务自动扩容超出客户端交互预期，引发海量节点同步重连风暴，将连接主生产网与**内部承载网（Internal Network）**的转发设备彻底塞满[[17]](https://aws.amazon.com/message/12721/)。因内部 DNS 转发器、监控告警与工程师排障切流工具全部共享这张拥塞的内部网络，陷入「修网工具连不上拥塞网络」的自锁循环，耗时约 **`7 h`** 才排空恢复[[17]](https://aws.amazon.com/message/12721/)。

---

## 第 4 章 · 网络变更护栏（Network Reliability Engineering）：仿真验算、金丝雀与全局熔断下限

靠人工仔细核对防不住凌晨抢修失误。网络可靠性工程（NRE）必须把静态验算、单机死人开关、渐进金丝雀与全局熔断底线铸成四道机械门禁：

![四道递进门禁把高危路由变更锁在单台设备爆炸半径内](assets/13-edge-ddos-outages/fig-08.svg)

### 4.1 第 1 关：推送前离线形式化验算（Batfish 全网数学建模）

路由器自带语法检查拦不住亚特兰大裸 `accept` 语义灾难[[15]](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)。基于 ACM SIGCOMM `2015` 提出的开源框架 **Batfish**[[18]](https://dl.acm.org/doi/10.1145/2785956.2787472)，可在推送前将多厂商配置离线编译为统一 RIB/FIB 符号模型，在 CI 流水线强制执行四项断言：① 零未定义/空 `prefix-list` 引用与零无 `from` 裸 `accept`；② eBGP 导出前缀严格匹配本 AS 白名单；③ `BGP Flowspec` 目的掩码 `>= 24`（丢弃动作限 `/32`）且严禁触碰 `TCP 179`、权威 `UDP/TCP 53` 与管控段[[13]](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)；④ 零转发环路与无关区域下一跳零漂移：

```python
from pybatfish.client.session import Session
bf = Session(host="127.0.0.1")
bf.set_network("edge-prod")
bf.init_snapshot("./snapshots/candidate_change", name="candidate", overwrite=True)
assert bf.q.undefinedReferences().answer(snapshot="candidate").frame().empty
assert bf.q.detectLoops().answer(snapshot="candidate").frame().empty
```

### 4.2 第 2 关：单设备「死人开关（Dead-Man's Switch）」自动回滚

网络变更一旦配错 ACL 或路由会当场掐断 SSH/NETCONF 会话，使外部平台发不出回滚指令。实机变更严禁直接敲永久 `commit`，必须启用内核级两阶段自动回滚——如 JUNOS **`commit confirmed 5`**（IOS-XR `commit confirmed 300`）[[19]](https://docs.frrouting.org/en/latest/bgp.html)：生效后启动本地 **`5 min`** 倒计时，流水线必须重新连入设备校验 BGP 邻居与探针正常并下发二次确认才会固化；一旦失联，到点自动还原旧配置自愈。

### 4.3 第 3–4 关：分波次金丝雀与全局 `75%` 最小宣告底线

1. **配置视同代码的分波次灰度**：废除全网秒级广播直推[[16]](https://www.fastly.com/blog/summary-of-june-8-outage)，固定走 **沙箱编译回放 → `1` 台设备 → `1` 个边缘 PoP（烤机观测 `>= 15 min` 的 `5xx`、CPU 与 BGP 抖动）→ 单大区 → 跨洲分批**。
2. **全局 `75%` 最小活跃 PoP 硬底线与独立带外网（True OOB）**：
   - 边缘权威 DNS 探活仅检查本机网卡与进程，**严禁依赖远端核心机房连通性**[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)；中心调度器硬锁 **`75%` 最小活跃 PoP 底线**，一旦自动撤流请求超 `25%` 立即熔断 `WITHDRAW` 转入 `Fail-Open`。
   - 建设**物理、ASN 与鉴权三独立的带外管理网**：申请独立 OOB ASN 与地址块，串口服务器接入独立宽带 ISP + **4G/5G LTE** + **低轨卫星（LEO）**，预置不依赖中心 SSO/内部 DNS 的离线破玻璃凭据，并每季度演练机房断网离线门禁开启[[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/) [[17]](https://aws.amazon.com/message/12721/)。

---

## 第 5 章 · Runbook：DDoS 应急止损与高危网络路由变更门禁清单

接到「全网流量暴跌」「边界丢包飙升」或「网关大面积 `502/503`」告警时，最忌讳在尚未分清是外部攻击还是内部误变更的情况下慌乱修改 BGP 路由。值班工程师必须在告警触发后的 **`3 min`（`3` 分钟）内先对照下方四象限矩阵完成定界**，再按对应分支逐项执行 13 步标准化检查清单（前 `7` 项用于 DDoS 实战应急止损，后 `6` 项用于高危网络路由变更上线门禁）：

![按外部流量形态与控制面状态四象限锁定应急止损动作](assets/13-edge-ddos-outages/fig-09.svg)

### A. 外部 DDoS 洪峰应急止损执行清单（第 1–7 项）

- [ ] **1. `3 min` 内核对变更时间线与外部路由状态排除乌龙误判**：立即核查最近 `30 min` 内本网是否有任何 BGP 策略、Flowspec 或网关配置发布；同时在外部跳板机执行 `whois -h bgp.tools " -v <受影响VIP>"` 并从异地探针跑 `mtr -rwzbc 100 <受影响VIP>`。**判据**：若近期刚有内部变更落地且入向带宽并未暴涨（落入象限 III），**严禁开启黑洞或切清洗**，立刻冻结发布流水线并回滚最近 `1` 次提交；唯有确认内部零变更且边界入向 bps / Mpps 出现数倍异常激增（象限 I），才启动下方 DDoS 处置剧本。
- [ ] **2. 取证攻击所属层级（体积反射 vs 四层 `SYN` 洪水 vs 七层 `Rapid Reset`）**：在边界网关并行采样网卡物理计数 `ethtool -S eth0 | grep -E "rx_packets|rx_bytes|rx_missed"`、协议栈计数 `nstat -az TcpExtSyncookiesSent TcpExtSyncookiesFailed` 与快速抓包采样 `tcpdump -ni eth0 -c 500 "udp or (tcp[tcpflags] & tcp-syn != 0)"`。**判据**：若带宽逼近上联线速且源端口集中于 `UDP 11211` / `123` / `389` / `53` / `1900`，定性为三四层反射放大；若带宽不高但 `rx_packets` 达数百万 Mpps 且 `TcpExtSyncookiesSent` 暴增，定性为伪造 `SYN` 状态耗尽；若四层握手正常而网关 CPU `100%` 且日志刷满新建流取消，定性为七层应用洪泛。
- [ ] **3. 紧急旁路有状态 `conntrack` 救活被打满的边界防火墙/网关**：执行 `conntrack -S` 与 `sysctl net.netfilter.nf_conntrack_count net.netfilter.nf_conntrack_max` 检查连接跟踪水位。**判据**：使用率必须 `< 70%` 且 `drop` / `insert_failed` 计数为 `0`；一旦发现 `nf_conntrack: table full`，立即在 `nftables` / `iptables` 的 `raw` 表 `PREROUTING` 与 `OUTPUT` 链对公网监听端口（`80/443`）下发 `notrack` 规则，将单包内存开销强制降为 `0 B`。
- [ ] **4. 校验 `SYN Cookies` 与网卡驱动层 `XDP SYN Proxy` 线速卸载状态**：执行 `sysctl net.ipv4.tcp_syncookies net.ipv4.tcp_timestamps` 与 `bpftool net show dev eth0`（或查 Katran / `xdp_synproxy` 丢包与代答计数器）。**判据**：`tcp_syncookies` 已置为 `2`、`tcp_timestamps` 为 `1`，网卡原生驱动模式（`xdpdrv`）已成功挂载 `SYN Proxy` 程序，`ksoftirqd` 单核 CPU 占用率回落至 `< 60%`，真实客户端三次握手建连成功率恢复 `> 99.9%`。
- [ ] **5. 阻断七层 `HTTP/2 Rapid Reset` 与异常 TLS 机器指纹洪流**：巡检七层接入网关（Nginx / Envoy）连接级流统计指标（如 Envoy `http2.tx_reset`、`http2.streams_active` 与新建流速率）。**判据**：确认网关已开启单连接请求上限与快速重置熔断（单连接超过 `100` 流且 `RST_STREAM` 取消比例 `> 50%` 时立即回 `GOAWAY` 强拆连接），并对命中异常 `JA3/JA4` 压测栈指纹的源子网下发边缘令牌桶限速。
- [ ] **6. 核心业务切换 `/24` BGP 清洗牵引并核验 GRE `1476 B` MTU 防黑洞**：当体积洪峰突破本网物理上联容量 `80%` 时，通知签约清洗中心宣告受保护业务所在的 `/24` 明细前缀，同时在源站边界执行 `ip -s link show gre-scrub` 与抓包校验。**判据**：`1–10 min` 内本网直连公网口入向脏流量回落至安全水位，净流经 `gre-scrub` 正常注入且隧道口 `rp_filter=0`、内层 `MTU = 1476 B`、双向 `TCP MSS <= 1436 B`，大尺寸 HTTPS 握手与文件上传 `0` 卡死。
- [ ] **7. 极端过载下对非核心受害单 IP 精确挂载 `65535:666` RTBH 弃车保帅**：若某单一非核心 IP 遭遇超大规模攻击威胁同机房核心租户且无清洗配额，在边界路由器宣告该受害主机的 `/32` 路由并挂载 RFC 7999 社区 `65535:666`。**判据**：下发前脚本强制断言前缀掩码长度严格等于 **`/32`**（IPv4）或 **`/128`**（IPv6），严禁对 `/24` 及更短掩码执行黑洞；下发后 `5–30 s` 内上联端口利用率回落至 `< 50%`，邻近同网段业务恢复零丢包。

### B. 高危网络与路由变更上线前门禁清单（第 8–13 项）

- [ ] **8. 执行 Batfish 离线全网配置仿真与空条件静态扫描**：任何涉及 BGP `route-map` / `policy-statement`、`prefix-list` 或 ACL 的变更合并前，在 CI 中运行 `PyBatfish` 全量快照建模。**判据**：`undefinedReferences`（未定义引用）与 `detectLoops`（转发环路）结果集严格为 `0` 行，绝无任何缺失 `from` 匹配条件的裸 `accept` 策略项，且外部 eBGP 导出前缀集合与预期白名单 `100%` 吻合。
- [ ] **9. 审计 `BGP Flowspec` 下发规则的掩码下限与控制面端口禁区**：在下发任何 RFC 8955 Flowspec 规则前执行静态策略校验与 `vtysh -c "show bgp ipv4 flowspec detail"` 复核。**判据**：目的前缀掩码长度必须 `>= 24`（全丢弃规则强制为 `/32`），绝对不包含匹配 `TCP 179`、权威 `UDP/TCP 53` 或内部管理网段的通配条目，且目标路由器硬件 TCAM 剩余空闲表项 `> 30%`。
- [ ] **10. 强制启用单设备 `commit confirmed 5` 死人开关自动回滚**：登录或自动化推送核心/边界路由器配置时，核查提交指令语法。**判据**：`100%` 采用 `commit confirmed 5`（或等效 `5 min` 自动回滚事务定时器），严禁直接敲立即固化的裸 `commit`；待新配置生效后重新探测管理会话、BGP `Established` 邻居数与转发延迟均无异常，再下发二次确认固化。
- [ ] **11. 严格执行 `1 台 → 1 PoP → 单区` 分波次金丝雀烤机**：核查路由策略、WAF 规则与边缘编译器/配置分发流水线的波次编排（见 [SRE-RunBook · 变更管理](https://zyaochen.github.io/sre-runbook/09-change-management/)）。**判据**：严禁任何规则跳过灰度秒级直推全球 `100%` 节点；单台设备与首个边缘 PoP 烤机停留时间 `>= 15 min`，期间 `HTTP 5xx` 波动 `< 0.05%`、无任何进程异常重启（`coredump = 0`）方可推进下一波次。
- [ ] **12. 校验全局 Anycast 与权威 DNS 的 `75%` 最小活跃 PoP 硬底线**：巡检边缘 BGP 健康检查守护进程与中心 GSLB 自动摘流配置。**判据**：权威 DNS 节点的 BGP 宣告仅绑定本机网卡与本机进程健康，**零远端核心机房或中心数据库依赖**；且全局控制器已硬锁最少 **`75%`** 活跃 PoP 在线阈值，超限立即自动冻结 `WITHDRAW` 转入 `Fail-Open` 模式。
- [ ] **13. 定期盲测物理、ASN 与鉴权三独立的带外（OOB）破玻璃通道**：每季度模拟切断某核心机房全部生产上联与内部承载网，演练通过独立 OOB ASN（经独立运营商 / 4G·5G LTE / 卫星链路）直连设备串口服务器。**判据**：在不依赖任何生产 DNS、中心 SSO 或内部聊天/文档系统的前提下，值班工程师凭离线手册与本地应急凭据可在 **`10 min` 内**成功打开串口终端并验证机房离线门禁开启流程。

---

## 延伸阅读

- 📎 [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：深入拆解 `sk_buff` 内存分配、`ksoftirqd` 软中断调度以及 `nf_conntrack` 哈希表在高并发伪造包冲击下的锁竞争与爆表机理。
- 📎 [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：网卡驱动层 `XDP_DROP` / `XDP_TX` 零拷贝数据面的运行原理，以及单核处理千万级 Mpps 线速报文的底层性能边界。
- 📎 [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：DFZ `/24` 最小通告粒度、RPKI ROA 路由防劫持验签，以及 Anycast 机房内连接保持（Unimog / Maglev）的完整实现。
- 📎 [NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md)：横向汇总全书从物理光模块、数据中心 Clos、跨洲骨干到云原生与 GPU 集群的标准排障决策树及公开故障时间线索引。
- 📎 [SRE-RunBook · 变更管理与渐进式发布](https://zyaochen.github.io/sre-runbook/09-change-management/)：为何生产事故绝大多数源于自身变更，以及如何把「配置视同代码」、分波次灰度烤机与自动回滚门禁落地为组织级工程纪律。
- 📎 [SRE-RunBook · 应急排障 Runbook 总索引](https://zyaochen.github.io/sre-runbook/27-runbook-index/)：跨网络、计算、存储与控制面亚稳态雪崩的通用止血总表与值班指挥协同规范。

---

## 参考文献

[1] Paul Ferguson & Daniel Senie. Network Ingress Filtering: Defeating Denial of Service Attacks which employ IP Source Address Spoofing (BCP 38). RFC 2827 (2000) [https://datatracker.ietf.org/doc/html/rfc2827](https://datatracker.ietf.org/doc/html/rfc2827)

[2] Wesley Eddy. TCP SYN Flooding Attacks and Common Mitigations. RFC 4987 (2007) [https://datatracker.ietf.org/doc/html/rfc4987](https://datatracker.ietf.org/doc/html/rfc4987)

[3] Darin Farinacci, Tony Li, Stan Hanks, David Meyer & Paul Traina. Generic Routing Encapsulation (GRE). RFC 2784 (2000) [https://datatracker.ietf.org/doc/html/rfc2784](https://datatracker.ietf.org/doc/html/rfc2784)

[4] Thomas King, Christoph Dietzel, Job Snijders, Gert Doering & Greg Hankins. BLACKHOLE Community. RFC 7999 (2016) [https://datatracker.ietf.org/doc/html/rfc7999](https://datatracker.ietf.org/doc/html/rfc7999)

[5] Christoph Loibl, Susan Hares, Robert Raszuk, Danny McPherson & Martin Bacher. Dissemination of Flow Specification Rules (BGP Flowspec). RFC 8955 (2020) [https://datatracker.ietf.org/doc/html/rfc8955](https://datatracker.ietf.org/doc/html/rfc8955)

[6] CISA / US-CERT. Alert (TA18-045A): Memcached-Enabled Amplification Attacks & UDP-Based Amplification Reference (2018) [https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks](https://www.cisa.gov/news-events/alerts/2018/03/05/memcached-enabled-amplification-attacks)

[7] Sam Kottler. February 28th DDoS Incident Report (1.35 Tbps Memcached Amplification Attack). GitHub Engineering Blog (2018) [https://github.blog/news-insights/company-news/ddos-incident-report/](https://github.blog/news-insights/company-news/ddos-incident-report/)

[8] Marek Majkowski. SYN Packet Handling in the Wild (p0f, eBPF/XDP & SYN Cookies). Cloudflare Blog (2018) [https://blog.cloudflare.com/syn-packet-handling-in-the-wild/](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)

[9] Nikita Shirokov & Ranjeeth Dasineni. Open-Sourcing Katran, a Scalable Network Load Balancer. Meta Engineering Blog (2018) [https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)

[10] Linux Kernel Documentation. IP Sysctl (`tcp_syncookies`, `tcp_max_syn_backlog`) & Netfilter `SYNPROXY` / `xdp_synproxy` Reference (2025) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[11] Celso Martinho & Grant Bourzikas. HTTP/2 Rapid Reset: Deconstructing the Record-Breaking 201M rps DDoS Attack (CVE-2023-44487). Cloudflare Blog (2023) [https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/)

[12] Juho Snellman & Daniele Iamartino. How It Works: The Novel HTTP/2 'Rapid Reset' DDoS Attack (398M rps Peak, CVE-2023-44487). Google Cloud Blog (2023) [https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)

[13] Matthew Prince & John Graham-Cumming. Analysis of Today's CenturyLink / Level(3) Global Outage (August 30, 2020 BGP Flowspec Incident). Cloudflare Blog (2020) [https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)

[14] Santosh Janardhan. More Details About the October 4 Outage (Backbone Disconnection & Authoritative DNS BGP Withdrawal). Meta Engineering Blog (2021) [https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

[15] John Graham-Cumming. Cloudflare Outage on July 17, 2020 (Atlanta Backbone Route Leak Postmortem). Cloudflare Blog (2020) [https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)

[16] Nick Rockwell. Summary of June 8 Outage (Global VCL Configuration Trigger Incident). Fastly Blog (2021) [https://www.fastly.com/blog/summary-of-june-8-outage](https://www.fastly.com/blog/summary-of-june-8-outage)

[17] Amazon Web Services. Summary of the AWS Service Event in the Northern Virginia (US-EAST-1) Region (December 7, 2021) [https://aws.amazon.com/message/12721/](https://aws.amazon.com/message/12721/)

[18] Ari Fogel et al. A General Approach to Network Configuration Analysis (Batfish). ACM SIGCOMM (2015) [https://dl.acm.org/doi/10.1145/2785956.2787472](https://dl.acm.org/doi/10.1145/2785956.2787472)

[19] FRRouting & Juniper JUNOS Operational Documentation. BGP Flowspec & Commit Confirmed Automatic Rollback Configuration Guide (2025) [https://docs.frrouting.org/en/latest/bgp.html](https://docs.frrouting.org/en/latest/bgp.html)

---

上一篇：[NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md) · [目录](./README.md) · 下一篇：[NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)


