# NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3

> 客户端发出首个 HTTP 业务字节前，必须完成 DNS 解析、传输建连与加密协商三个阶段。Linux 默认 `resolv.conf` 的 `timeout:5` 会让主 DNS 静默丢包直接拖慢请求 `5–10 s`；EDNS0 超过 `1232 B` 会落入 IPv6 `1280 B` 分片黑洞；在跨区 `50 ms` RTT 链路上，从 `TCP + TLS 1.2`（`4 RTT = 200 ms`）到 `TLS 1.3`（`3 RTT = 150 ms`）再到 `QUIC / HTTP/3`（首连 `2 RTT = 100 ms`、恢复 `1 RTT = 50 ms`），核心改进在于合并串行握手并在用户态消除传输层队头阻塞。
>
> 本篇沿域名解析、加密握手与多路复用流的路径，拆解 UDP 报头契约、DNS 缓存韧性、TLS 1.3 协商与 OCSP Stapling、QUIC/HTTP/3 机制及边缘落地配置，不展开权威 DNS 全球 GSLB 调度与 Kubernetes 内部 DNS 竞态细节。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **默认 DNS 超时是单节点故障放大为秒级卡顿的常见根因**。glibc `resolv.conf` 缺省 `timeout:5` 与 `attempts:2` [[3]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。首台递归 DNS 静默丢包时，每次未命中缓存的查询会等待 `5 s` 才切备，单节点全丢包则耗满 `10 s` 报错；叠加高 `ndots` 搜索域还会串行放大多次 `UDP 53` 探测 [[2]](https://datatracker.ietf.org/doc/html/rfc1035)。
- **DNS 包长上限须锁在 EDNS0 `1232 B`，且防火墙必须同步放通 `UDP 53` 与 `TCP 53`**。经典 UDP `512 B` 容易触发 DNSSEC 截断 `TC=1` [[2]](https://datatracker.ietf.org/doc/html/rfc1035)，而 EDNS0 `4096 B` [[4]](https://datatracker.ietf.org/doc/html/rfc6891) 超出 IPv6 `1280 B` 最小 MTU 会触发分片丢包。`1232 B`（$`1280\text{ B} - 48\text{ B}`$ 包头）兼顾零分片与低 TCP 回退 [[5]](http://web.archive.org/web/20261201141523/https://dnsflagday.net/2020/)。
- **TLS 1.3 靠首包预带 `key_share` 将加密握手从 `2 RTT` 压至 `1 RTT`，但 `0-RTT` 不得直接开放给非幂等接口**。RFC 8446 允许首个 `ClientHello` 通过 `key_share` 预携带密钥共享公钥（常见为 `X25519`/`P-256`，亦支持 FFDHE）[[9]](https://datatracker.ietf.org/doc/html/rfc8446)。曲线猜测命中时 1 个 RTT 即可发请求，未命中或留空则经 `HelloRetryRequest` 退回 2 RTT。`0-RTT Early Data` 缺少服务端实时随机数防重放，必须限定幂等 `GET`/`HEAD` 并配合 `425 Too Early` 退避。
- **对仍提供 OCSP 服务的 CA 证书须开启服务端 `OCSP Stapling`，将外部 CA 移出握手关键路径**。实时拉取数 MiB 的 CRL（RFC 5280 [[10]](https://datatracker.ietf.org/doc/html/rfc5280)）耗时数百 ms，在线 OCSP（RFC 6960 [[12]](https://datatracker.ietf.org/doc/html/rfc6960)）增加 `+1` 至 `3 RTT` 且耦合 CA 可用性。OCSP Stapling 由网关后台预取签名凭据并随握手捎带，附加耗时 `0 ms` [[11]](https://datatracker.ietf.org/doc/html/rfc6066)；Let's Encrypt 等已于 2025 年关停 OCSP 改走 CRL 的 CA 证书则无需配置该项。
- **QUIC 在 UDP 之上实现 `0 队头阻塞` 与连接迁移，但生产落地依赖 GSO/GRO 卸载与 CID 感知转发**。RFC 9000 用可变长（`0–20 B`，生产常约定 `8 B`）Connection ID 解耦四元组，并内置未验地址 $`3 \times 1200\text{ B} = 3600\text{ B}`$ 防放大限额 [[13]](https://datatracker.ietf.org/doc/html/rfc9000)。宿主机须启用 `UDP_SEGMENT`（GSO）与 `UDP_GRO` 降低 CPU 占用 [[19]](https://docs.kernel.org/networking/segmentation-offloads.html)，四层负载均衡须按 Server CID 路由。

本文按四个网络运维维度展开数据报与握手链路分析。连通与寻址追踪域名经 Stub、递归与权威映射为 IP 及 QUIC CID 迁移寻址；容量与排队核算 EDNS0 包长、握手累计 RTT、QUIC `3` 倍防放大水位与 UDP 批处理开销；故障域与收敛框定主 DNS 黑洞、Serve-Stale 兜底、CA 抖动隔离与 `UDP 443` 黑洞回退；可观测与防护用 `curl -w`、`dig +trace`、`openssl s_client` 将毛刺定界到具体阶段。

![业务首包发出前要过三道握手，任一环节都能卡秒级](assets/04-udp-quic-dns-tls/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · UDP 与 DNS 完整解析路径 | 主 DNS 挂掉为何请求卡 `5–10 s`？为何大记录偶发解析超时？ | RFC 768 / 1035 / 6891 / 2308 / 8767、EDNS0 `1232 B` | `dig +trace`、`resolvectl`、`tcpdump port 53` |
| 第 2 章 · TLS 1.3 握手与吊销 | TLS 1.3 如何省掉 1 个 RTT？为何 `0-RTT` 会重放、CA 抖动会拖慢建连？ | RFC 5246 / 8446 / 6066、`key_share`、OCSP Stapling | `openssl s_client -status`、`curl --tls-max` |
| 第 3 章 · QUIC 与 HTTP/3 核心 | HTTP/2 为何仍有队头阻塞？QUIC 包号为什么严格单调递增？ | RFC 9000 / 9001 / 9002 / 9114 / 9204、QPACK | `curl --http3-only`、qlog / Wireshark |
| 第 4 章 · QUIC 生产落地防护 | 开启 HTTP/3 后为何 CPU 上涨、切网断连或企业网打不开？ | `UDP_SEGMENT` (GSO)、`3` 倍防放大、CID 路由、RFC 7838 | `ethtool -k`、`ss -uap`、`conntrack -S` |
| 第 5–6 章 · 现场排障与 Runbook | `240 ms` 请求如何一眼定界哪一段慢？上线前逐项核查什么？ | `curl -w` 相邻差分、三起典型故障复盘、12 项量化清单 | `curl -w`、`dig +bufsize=1232`、`nstat -az` |

## 第 1 章 · UDP 极简契约与 DNS 端到端解析：从 resolv.conf 5 秒陷阱到 Serve-Stale

TCP 为交付保序可靠的字节流，在内核绑定了三次握手、滑动窗口与重传状态机（见 [NET-03](./03-tcp-congestion.md)）。当负载只是几十字节的名字查询，或上层协议需要自主掌控流级重传与加密边界时，UDP（RFC 768）把内核职责裁剪到只剩端口复用与校验和，将超时、重传、分片规避与安全验证全部交还给应用层 [[1]](https://datatracker.ietf.org/doc/html/rfc768)。

### 1.1 UDP 8 字节报头：把状态机从内核搬回应用层的利弊边界

RFC 768 定义的 UDP 报头固定仅 `8 B`，紧跟在 `20 B` IPv4 或 `40 B` IPv6 报头之后 [[1]](https://datatracker.ietf.org/doc/html/rfc768)：

- **Source / Destination Port（各 `2 B`）**：提供与 TCP 独立的 `0–65535` 端口寻址空间；
- **Length（`2 B`）**：含 `8 B` 报头与载荷的总字节数，理论上限 `65535 B`。超出路径 MTU 且应用层未切包时，内核会直接触发 IP 分片（见 [NET-01](./01-l2-l3-mtu.md)）；
- **Checksum（`2 B`）**：覆盖伪首部（源/目的 IP、协议号 `17`、UDP 长度）、UDP 头与载荷。IPv4 标准允许置 `0`，但 IPv6 强制启用校验和，置 `0` 的普通包会被接收端丢弃并计入 `Udp6InCsumErrors`。

这 `8 B` 极简契约带来三条推论：

1. **保留报文边界，无粘包也无内核分段**：一次 `sendto()` 对应 1 个独立数据报。若单次写入 `4096 B` 穿越 `1500 B` MTU 链路，IP 层强制切分片后只要任一片丢失，接收端重组超时整包即作废。
2. **无接收窗口反压，缓冲区满即静默丢包**：突发流量超出 `net.core.rmem_max` 时，内核在 `sk_receive_queue` 入口直接丢包并累加 `UdpRcvbufErrors`（详见 [NET-05](./05-linux-netstack.md)）。
3. **协议无状态，但中间防火墙会维护「伪连接状态」**：Netfilter `conntrack` 与 NAT 网关按五元组为 UDP 建表，单向默认存活 `30 s`、双向存活 `120–180 s`，超时或 NAT 重绑定后回包会被拦截。现代底层隧道（[NET-08](./08-overlay-evpn-dpu.md) VXLAN `UDP 4789`、[NET-19](./19-rdma-rocev2-pfc.md) RoCEv2 `UDP 4791`）与公网协议（DNS `UDP 53`、QUIC `UDP 443`）均构筑在 UDP 之上，并各自补齐了分片控制与连接标识。

### 1.2 Stub 解析器陷阱：`ndots` 搜索域放大与默认 `timeout:5` 的秒级卡顿

业务进程调用 `getaddrinfo()` 时，进程内的 Stub 解析器（glibc / musl）读取 `/etc/resolv.conf`，把查询封装成 `UDP 53` 数据报发往递归解析器 [[2]](https://datatracker.ietf.org/doc/html/rfc1035) [[3]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。线上大量偶发 `5 s` 延迟尖刺直接源于默认配置：

```text
nameserver 10.96.0.10
nameserver 10.96.0.11
search prod.svc.cluster.local svc.cluster.local cluster.local
options ndots:5
```

按 `man 5 resolv.conf` [[3]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)，glibc 缺省 `timeout:5`（单次超时 `5 s`）、`attempts:2`（尝试 `2` 轮）。未开 `rotate` 时解析器每次都从第 1 台主节点查起，且进程内不缓存主节点故障状态。当主节点掉电或静默丢包时：

- **单节点全丢包**：`0–5 s` 第 1 次等待 `5 s`，`5–10 s` 第 2 次再等 `5 s`，满 `10 s` 才抛出 `EAI_AGAIN` 报错；
- **默认主挂切备（`timeout:5 attempts:2`）**：`0–5 s` 在主节点静默超时 `5 s`，`t = 5 s` 切备节点并在 `5–6 s` 窗口拿到响应。解析最终成功，但每笔新建连接请求都多出 `5,000 ms` 延迟；
- **调优快速切备（`timeout:1 attempts:2 rotate`）**：`rotate` 先把 50% 流量均摊至备节点；命中故障主节点时仅等 `1 s` 即在 `1–2 s` 窗口切备恢复，故障耗时压缩 `80%`。

![默认 5 s 超时让主 DNS 静默丢包直接拖慢整条请求](assets/04-udp-quic-dns-tls/fig-02.svg)

叠加容器默认的 `ndots:5` 后放大更明显（详见 [NET-17](./17-netpol-ebpf-observability.md)）。凡点号少于 `5` 个的域名（如含 `3` 个点的 `api.pay.example.com`），解析器会依次拼接 `3` 个 `search` 后缀试探 `3` 轮 `NXDOMAIN`（每轮并发 `A` + `AAAA` 共 `2` 包），第 `4` 轮才查真实根域名，累计发出 `8` 个 UDP 包。此外 glibc 默认在同一 UDP 源端口并发发送 `A` 与 `AAAA`，容易触发 Netfilter `conntrack` 并行插入竞态丢包。生产基线应固定配置（外部固定域名末尾补根点写为 FQDN）：

```text
options timeout:1 attempts:2 ndots:2 rotate single-request-reopen
```

其中 `single-request-reopen` 在异常或分开发送时更换源端口重开 socket，可避开同五元组碰撞 [[3]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。

### 1.3 递归与权威交互：EDNS0 `1232 B` 上限、IP 分片黑洞与 TCP 53 回退

递归解析器缓存未命中时，会从根（`.`）经顶级域（`.com.`）至权威域逐级迭代回源，典型耗时 `1–150 ms` [[2]](https://datatracker.ietf.org/doc/html/rfc1035)。此阶段最常见的问题是响应包长与路径 MTU 冲突。

RFC 1035 将经典 UDP DNS 上限限制在 `512 B` [[2]](https://datatracker.ietf.org/doc/html/rfc1035)。一旦多 IP 记录或 DNSSEC 签名超限，权威端会置位截断标志 `TC=1`，要求解析器改走 `TCP 53`（上限 `65535 B`，额外增加 `+1 RTT` 三次握手）。RFC 6891 引入 EDNS0 允许通过 `OPT` 伪记录协商更大 UDP 载荷 [[4]](https://datatracker.ietf.org/doc/html/rfc6891)，但早期软件默认 `4096 B` 会触发公网分片黑洞：IPv6 最小链路 MTU 为 `1280 B`（见 [NET-01](./01-l2-l3-mtu.md)），超长 UDP 响应被切为 IP 分片后，许多运营商与企业防火墙会静默丢弃非首片分片包，导致既无完整包也无 `TC=1`，只能等待超时。

为此 DNS Flag Day 2020 确立了行业推荐值 `1232 B` [[5]](http://web.archive.org/web/20261201141523/https://dnsflagday.net/2020/)，即 IPv6 最小 MTU `1280 B` 扣除 `40 B` IPv6 头与 `8 B` UDP 头（预留 `48 B` 包头）：

$$1280\text{ B} - 40\text{ B (IPv6)} - 8\text{ B (UDP)} = 1232\text{ B}$$

![EDNS0 设 1232 B 避开分片黑洞且减少 TCP 回退](assets/04-udp-quic-dns-tls/fig-03.svg)

运维落地需落实两条基线：自建 Unbound 设 `edns-buffer-size: 1232`、CoreDNS 配 `bufsize 1232` 插件统一锁在 `1232 B`（`0 RTT` 额外握手且零分片）；安全组与防火墙须同时放行 `UDP 53` 与 `TCP 53`，确保超大记录置 `TC=1` 后能正常回退 TCP。

### 1.4 正缓存 TTL 切换下界、RFC 2308 负缓存与 RFC 8767 Serve-Stale

DNS 缓存直接决定故障收敛速度与上游抗毁能力：

1. **正缓存 `TTL` 决定切流下界**：以 GSLB 健康检查间隔 `30 s`、连续 `3` 次失败摘除、记录 `TTL 60 s` 为例（见 [NET-11](./11-internet-bgp-anycast.md)），运行 `python3 tools/arith.py dnswait 30 3 60`（见 [NET-22](./22-network-arithmetic.md)）可得合规客户端缓存自然过期的切换下界：

$$T_{\text{failover}} = 30\text{ s} \times 3 + 60\text{ s} = 150\text{ s}\ (2.50\text{ min})$$

生产入口 `TTL` 宜设 `30–60 s`，切流时网关需配合发送 `GOAWAY` 或配置 `keepalive_time` 强制长连接重解析，并核查 JVM `networkaddress.cache.ttl`。

2. **RFC 2308 负缓存与发布顺序陷阱** [[6]](https://datatracker.ietf.org/doc/html/rfc2308)：`NXDOMAIN` 与 `NODATA` 否定应答同样会被递归器缓存，时长取权威区 `SOA` 记录 `TTL` 与末尾 `MINIMUM` 字段的较小值。若保留默认 `3600 s`，而新服务先启动客户端查询、几秒后才注册域名，这几秒内的 `NXDOMAIN` 会被缓存 `1 小时`。生产权威区应将负缓存 TTL 压至 `30–60 s`。
3. **RFC 8767 `Serve-Stale` 兜底权威故障** [[7]](https://datatracker.ietf.org/doc/html/rfc8767)：权威 DNS 遭 DDoS 或故障时后端业务 IP 往往完好。在 CoreDNS 开启 `serve_stale 24h verify 1800ms 30s`（或 `immediate 30s`）、Unbound 开启 `serve-expired: yes` 后，记录过期且回源超时（RFC 8767 推荐 `1.8 s`）或报 `SERVFAIL` 时，递归器会以 `30 s` `TTL` 返回内存旧记录保活业务，后台异步重试权威。

## 第 2 章 · TLS 1.3 加密握手：1-RTT 密钥协商、0-RTT 重放风险与 OCSP 装订

传输建连完成后，TLS 握手同时承担密钥协商、通过 SNI 路由虚拟主机，以及通过 ALPN（`h2` / `http/1.1` / `h3`）敲定应用层协议的职责 [[9]](https://datatracker.ietf.org/doc/html/rfc8446) [[11]](https://datatracker.ietf.org/doc/html/rfc6066)。

### 2.1 从 TLS 1.2 的 `2 RTT` 到 TLS 1.3 的 `1 RTT`：`key_share` 抢跑与前向安全强制化

对比 TLS 1.2（RFC 5246）与 TLS 1.3（RFC 8446）的报文往返 [[8]](https://datatracker.ietf.org/doc/html/rfc5246) [[9]](https://datatracker.ietf.org/doc/html/rfc8446)：

- **TLS 1.2 串行两轮协商（耗费 `2 RTT`）**：第 1 个 RTT 客户端发 `ClientHello` 列版本与套件，服务端回 `ServerHello + 证书 + ServerKeyExchange` 选定椭圆曲线。第 2 个 RTT 客户端生成并发送 `ClientKeyExchange + Finished`，等服务端回传 `Finished` 后（连同 TCP 握手累计 `3 RTT`）才能发 HTTP 请求 [[8]](https://datatracker.ietf.org/doc/html/rfc5246)。
- **TLS 1.3 首包预带 `key_share`（压至 `1 RTT`）**：RFC 8446 移除了静态 RSA、静态 DH、CBC 与握手套件中的 SHA-1，要求所有公钥密钥交换具备临时前向安全（ECDHE 或 FFDHE；纯 PSK 恢复模式 `psk_ke` 与 `0-RTT` 数据除外）。§4.2.7 定义了 `P-256`、`P-384`、`P-521`、`X25519`、`X448` 五条椭圆曲线及五组 FFDHE，并由 §9.1 将 `P-256`（MUST）与 `X25519`（SHOULD）定为互操作基线 [[9]](https://datatracker.ietf.org/doc/html/rfc8446)。客户端直接在首个 `ClientHello` 的 `key_share` 扩展中附带临时公钥，服务端当场算出共享密钥并一轮回传 `ServerHello + key_share` 及密文证书链与 `Finished`。客户端验签后在回传 `Finished` 的同一报文内拼接 HTTP 请求，加密握手仅需 `1 RTT`。

![TLS 1.3 首包带密钥共享，握手压到 1 个 RTT](assets/04-udp-quic-dns-tls/fig-04.svg)

网关配置需同时开启 `X25519:P-256`（如 `ssl_ecdh_curve X25519:prime256v1;`），避免客户端猜测曲线不匹配而触发 `HelloRetryRequest` 退化回 `2 RTT` [[9]](https://datatracker.ietf.org/doc/html/rfc8446)。

### 2.2 `0-RTT` Early Data 重放攻击原理与非幂等接口的工程禁区

TLS 1.3 支持老客户端利用前次会话票据导出的预共享密钥 PSK，在首个 `ClientHello + PSK` 包中夹带加密业务请求（`0-RTT Early Data`）[[9]](https://datatracker.ietf.org/doc/html/rfc8446)。RFC 8446 §8 明确指出 `0-RTT` 不具备天然防重放能力：`1-RTT` 密钥混入了服务端实时生成的 `ServerRandom`，而 `0-RTT` 密钥完全由静态 PSK 与客户端信息单向派生。攻击者截获搭载 `POST /transfer` 的 `ClientHello + 0-RTT` 后，原样重发给共享 Ticket 私钥的多台网关节点即可造成重复扣款。

生产启用 `0-RTT` 需要实施三层防护措施：

1. **严格限定幂等方法**：仅放行无状态副作用的 `GET` / `HEAD`，网关必须向后端透传 `Early-Data: 1` 请求头；
2. **`425 Too Early` 拒收退避**：非幂等接口见到 `Early-Data: 1` 立即返回 HTTP `425 Too Early`，由客户端在 `1-RTT` 正式通道自动重发；
3. **票据时间窗与单次登记**：校验 `obfuscated_ticket_age` 偏差，敏感网关用分布式缓存或布隆过滤器拦截重复 `ClientHello`。

### 2.3 证书链完整度与 OCSP Stapling：把吊销查询移出握手关键路径

证书部署首先需防漏配中间 CA。桌面浏览器会走 `AIA` 补拉中间证书，但 `curl`、Go、Java 与移动端 SDK 缺失中间证书会直接报 `unable to get local issuer certificate` 断连，服务端 `.pem` 必须按「叶子证书 + 中间 CA」完整拼接。

在证书吊销校验上，三种机制的线上表现差异明显 [[10]](https://datatracker.ietf.org/doc/html/rfc5280) [[11]](https://datatracker.ietf.org/doc/html/rfc6066) [[12]](https://datatracker.ietf.org/doc/html/rfc6960)：

1. **CRL 吊销列表（RFC 5280）**：客户端需拉取数 MiB 全量列表，附加耗时数百 ms，已退出实时握手 [[10]](https://datatracker.ietf.org/doc/html/rfc5280)。
2. **在线 OCSP 查询（RFC 6960）**：客户端握手途中实时连外部 CA 查询 [[12]](https://datatracker.ietf.org/doc/html/rfc6960)，既额外增加 `+1` 至 `3 RTT` 跨网耗时，又会在 CA 故障时触发硬失败断连或软失败秒级卡顿，同时向 CA 暴露用户访问站点。
3. **OCSP Stapling（RFC 6066 §8）**：由服务端网关后台定期预取带 CA 签名的 OCSP 状态，并在握手回包中随路装订下发 [[11]](https://datatracker.ietf.org/doc/html/rfc6066)。握手附加耗时为 `0 ms`，缓存有效期内不受 CA 宕机影响，客户端也不直连 CA。Nginx 开启 `ssl_stapling on;` 自动拉取时须配齐 `resolver`（首个请求仍有未预热窗口）；若用外部脚本定时预拉取 DER 响应并配 `ssl_stapling_file`，则直接读本地文件不再访问 CA。对 Let's Encrypt 等已于 2025 年关停 OCSP、仅发 CRL 的 CA 证书则无需配置 Stapling。

![OCSP Stapling 把吊销查询移出用户握手关键路径](assets/04-udp-quic-dns-tls/fig-05.svg)

## 第 3 章 · 从 HTTP/2 到 QUIC 与 HTTP/3：消除传输层队头阻塞与重构丢包恢复

从 HTTP/1.1 到 HTTP/2 再到基于 QUIC 的 HTTP/3，三代协议演进的核心是将「应用层并发流」与「传输层重传边界」对齐 [[13]](https://datatracker.ietf.org/doc/html/rfc9000) [[16]](https://datatracker.ietf.org/doc/html/rfc9114) [[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。

### 3.1 协议僵化（Ossification）与 QUIC 搬进用户态的架构分层

- **HTTP/1.1 应用层队头阻塞**：单连接串行一问一答，浏览器被迫对单域名开 `6` 条 TCP 连接，握手与慢启动成本翻 `6` 倍；
- **HTTP/2 受困于 TCP 传输层队头阻塞**：HTTP/2 虽在单条 TCP 连接内复用了多个应用 `Stream`，但内核 TCP 只维护单一连续字节流（见 [NET-03](./03-tcp-congestion.md)）。只要 `Stream 1` 丢了 `1` 个包，后续已到达 `ofo_queue` 的其他正常流数据都会被内核滞留等待重传，高丢包链路下多路复用延迟与吞吐反而恶化 [[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。

之所以不在内核直接改造 TCP，是因为全网防火墙、NAT 与负载均衡器普遍存在中间盒僵化（Middlebox Ossification）[[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。新 IP 协议号往往在出口被丢弃，新增 TCP 选项也常被剥离或触发 `RST`，而全球终端内核升级周期以年计。QUIC（RFC 9000 / 9001）因此采用四层解耦设计 [[13]](https://datatracker.ietf.org/doc/html/rfc9000) [[14]](https://datatracker.ietf.org/doc/html/rfc9001)：底层封装在 `UDP 443` 穿越现网 NAT；在用户态实现多路复用流、单调包号与拥塞控制以支持热升级；内嵌 TLS 1.3 对载荷加密认证，并对包号及首字节低位标志做包头保护，将外露字段（如 CID、版本号）纳入 AEAD 认证以防中间设备篡改。

![QUIC 在 UDP 之上内置流与加密，拆掉传输层队头阻塞](assets/04-udp-quic-dns-tls/fig-06.svg)

### 3.2 跨区 `50 ms` RTT 首包算术、独立流级流控与 QPACK 解耦

在单次往返 `RTT = 50 ms` 的跨区链路上（计入请求到首个响应字节的 `1 RTT` 业务往返），四代建连栈的首字节累计耗时对比如下 [[9]](https://datatracker.ietf.org/doc/html/rfc8446) [[13]](https://datatracker.ietf.org/doc/html/rfc9000)：

- **`TCP + TLS 1.2`（共 `4 RTT` = `200 ms`）**：`1` TCP + `2` TLS + `1` HTTP = `200 ms`；
- **`TCP + TLS 1.3`（共 `3 RTT` = `150 ms`）**：`1` TCP + `1` TLS + `1` HTTP = `150 ms`；
- **`HTTP/3` 首次建连（共 `2 RTT` = `100 ms`）**：`1` QUIC 合并握手（同步交换传输参数与 TLS 1.3 `key_share`）+ `1` HTTP = `100 ms`，比 TLS 1.2 快 `100 ms`、比 TLS 1.3 快 `50 ms`；
- **`HTTP/3 0-RTT` 恢复（共 `1 RTT` = `50 ms`）**：首包同步携带 PSK 与幂等 HTTP/3 请求，仅剩物理往返 `50 ms`。

![跨区 50 ms RTT 下 HTTP/3 比 TLS 1.2 快 100 ms](assets/04-udp-quic-dns-tls/fig-07.svg)

进入稳态传输后，HTTP/3（RFC 9114）靠两项机制实现 `0 队头阻塞` [[16]](https://datatracker.ietf.org/doc/html/rfc9114) [[17]](https://datatracker.ietf.org/doc/html/rfc9204)：

1. **独立字节流与双层流控**：每个 `STREAM` 帧自带 `[Stream ID, Offset, Length]`，单包丢失仅阻塞所属流，其余流照常解密上交应用；并通过单流 `MAX_STREAM_DATA` 与连接级 `MAX_DATA` 双重窗口防止单流耗尽缓冲 [[13]](https://datatracker.ietf.org/doc/html/rfc9000)。
2. **QPACK（RFC 9204）解耦头部压缩** [[17]](https://datatracker.ietf.org/doc/html/rfc9204)：HTTP/2 的 HPACK 强依赖按序同步更新动态表，乱序即无法解码；QPACK 改用独立的单向编解码流异步同步字典，未确认动态项前可安全回退静态表，解除了跨流序耦合。

### 3.3 单调递增包号与流偏移量分离：根除重传 RTT 歧义与 PTO 探测

TCP 用同一个 `Sequence Number` 既标字节位置又标重传包，收到 `ACK` 时分不清确认的是迟到原包还是重传包（Karn 重传歧义）。RFC 9000 与 RFC 9002 将二者拆离 [[13]](https://datatracker.ietf.org/doc/html/rfc9000) [[15]](https://datatracker.ietf.org/doc/html/rfc9002)：

- **包号（Packet Number）严格单调递增，永不复用**：原包 `PN=42`（携带 `Stream 4, Offset 0..1000`）丢失后，重传同一段数据时分配新包号 `PN=57`。对端回 `ACK` 时可区分原包与重传包，并显式扣除 `ACK` 帧携带的用户态驻留耗时 `ACK Delay`，提高 RTT 采样与 BBR 带宽估算精度；
- **三层独立包号空间 + PTO（探测超时）**：`Initial`、`Handshake`、`1-RTT` 各自维护包号空间，并用无 `200 ms` 硬下限束缚的 PTO 替代传统 RTO [[15]](https://datatracker.ietf.org/doc/html/rfc9002)：

$$\text{PTO} = \text{smoothed\_rtt} + \max(4 \times \text{rttvar},\ 1\text{ ms}) + \text{max\_ack\_delay}$$

PTO 到期时主动发出 `1–2` 个新包号探测包。QUIC 的 `ACK` 帧用变长整数 `ACK Range Count` 上报多段不连续确认区间，远超 TCP SACK 的 `3–4` 段上限；Google 早期 gQUIC 实现即支持多达 `256` 段，降低了弱网误重传率 [[13]](https://datatracker.ietf.org/doc/html/rfc9000) [[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。

## 第 4 章 · QUIC 生产落地防护：UDP GSO/GRO 卸载、3 倍防放大与 CID 四层路由

将 QUIC 推上高并发边缘网关，必须补齐内核卸载、防反射放大与四层路由三项工程配置。

### 4.1 为什么朴素 UDP 比 TCP 多耗 `2–3` 倍 CPU：`UDP_SEGMENT`（GSO）与 `UDP_GRO`

早期生产评测中 QUIC 在同流量下消耗约 TLS/TCP 的 `2–3.5` 倍 CPU：Google 早期 YouTube 实测约 `3.5` 倍，经加密、UDP 收发与状态优化后 Web 流量仍约 `2` 倍 [[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。关键差距之一在内核批处理卸载（详见 [NET-05](./05-linux-netstack.md)）[[19]](https://docs.kernel.org/networking/segmentation-offloads.html)：TCP 写 `64 KiB` 可借 TSO/GSO 仅走 1 次系统调用与协议栈遍历，到网卡口再切为 `45` 帧；朴素 UDP 若逐包发 `1280 B` 数据报，则要触发 `50+` 次系统调用、路由查找与锁竞争。

Linux `4.18+`（`UDP_SEGMENT`）与 `5.0+`（`UDP_GRO`）在 socket 接口层补齐了对称的 UDP 批处理卸载 [[19]](https://docs.kernel.org/networking/segmentation-offloads.html)：

- **发送端 `UDP_SEGMENT`（UDP GSO）**：用户态将多达 `40` 个等长 `1280 B` QUIC 包拼成连续内存，仅调用 `1` 次 `sendmsg()` 并设置 `cmsg` `UDP_SEGMENT = 1280`，由内核出口或网卡硬件 `tx-udp-segmentation`（`NETIF_F_GSO_UDP_L4`）统一分包，减少系统调用与协议栈逐包开销；
- **接收端 `UDP_GRO`**：内核接收路径聚合连续到达的同流等长 UDP 包后一次经 `recvmsg()` 上交用户态，压低协议栈逐包遍历与用户态唤醒次数。生产网关建议运行在 `Linux 5.15 LTS` / `6.1+` 并核验 `ethtool -k` 卸载开关。

### 4.2 `1200 B` Initial 垫片、`3` 倍防反射放大限额与 CID 连接迁移路由

为防止攻击者伪造源 IP 利用大证书链打反射放大 DDoS（详见 [NET-13](./13-edge-ddos-outages.md)），RFC 9000 §8.1 与 §14.1 规定了两条硬约束 [[13]](https://datatracker.ietf.org/doc/html/rfc9000)：

1. **客户端 `Initial` 首包强制填充至 `≥ 1200 B`**：不足 `1200 B` 时服务端直接静默丢弃，同时借此验证正向路径最小 MTU；
2. **未完成地址验证前，服务端回传字节数严格不超过已收字节的 `3` 倍**：收到 `1200 B` 首包后，在客户端回传 `Handshake` 或 `Retry` Token 验证地址前，服务端最多只能回发 `3 × 1200 B = 3600 B`。若服务端证书链过长突破 `3600 B`，握手将被迫多等 `1 RTT`，因此生产网关宜用紧凑的 ECDSA 双层证书链（控制在 `2800 B` 内）。

当客户端从 Wi-Fi 切向 5G（源 IP 变化）或遭遇 NAT 重绑定时，QUIC 依靠外层包头的 Connection ID（CID，允许 `0–20 B`，生产常约定为 `8 B` 定长）并配合 `PATH_CHALLENGE` / `PATH_RESPONSE` 验证新路径以保持不断连。按 RFC 9000 §9.5，客户端主动切换本地地址迁移时不得复用旧 CID，必须换用服务端经 `NEW_CONNECTION_ID` 预发的未使用 CID 以防跨路径关联，仅被动 NAT 重绑定才沿用当前 CID [[13]](https://datatracker.ietf.org/doc/html/rfc9000)。在多实例网关集群前，四层负载均衡器（L4 LB）必须升级为 CID 感知路由：后端将自身 `Server ID` 编码进签发的全部 Server CID，L4 LB 提取该字段直投原后端，否则源 IP 变化后会被传统四元组哈希误投到其他节点并触发 Stateless Reset 断流。

![QUIC 未验地址限发 3 倍字节，连接迁移靠 CID 保活](assets/04-udp-quic-dns-tls/fig-08.svg)

### 4.3 `Alt-Svc` 渐进升级、`UDP 443` 防火墙黑洞竞速回退与 `conntrack` 超时调优

客户端通常先走 `TCP 443` 访问，再通过网关响应头 `Alt-Svc: h3=":443"; ma=86400`（RFC 7838）或 DNS `HTTPS` 记录获知 HTTP/3 能力 [[18]](https://datatracker.ietf.org/doc/html/rfc7838)。Google 2016 年 11 月大规模视频客户端实测显示，仍有约 `4.4%` 的客户端无法建立 QUIC 连接（多因企业防火墙拦截 UDP 或路径 MTU 过小），另有 `0.3%` 遭遇 UDP 限速 [[20]](https://dl.acm.org/doi/10.1145/3098822.3098842)。因此客户端 SDK 必须开启双栈竞速回退（如 Chrome 延迟 `TLS/TCP` 最多 `300 ms` 与 QUIC 竞速），探测受阻即回落 `TCP + TLS 1.3`。同时 Linux `nf_conntrack_udp_timeout` 默认仅 `30 s`（双向流 `120 s`），高并发边缘 QUIC 网关应对 `UDP 443` 配置 `raw notrack` 免除状态跟踪，长连接客户端保活 `PING` 间隔宜设为 `20–25 s`。

## 第 5 章 · 端到端握手观测现场与典型故障复盘

### 5.1 `curl -w` 四段计时拆解、`dig +trace` 权威追踪与 `openssl s_client` 逐项定界

排障首包慢的第一刀，是用 `curl -w` 打印四个累积时间戳并将相邻两项相减：

```bash
$ curl -o /dev/null -sS -w \
  "dns_lookup:    %{time_namelookup}s\ntcp_connect:   %{time_connect}s\ntls_handshake: %{time_appconnect}s\nttfb_start:    %{time_starttransfer}s\ntotal_time:    %{time_total}s\nhttp_version:  %{http_version}\n" \
  https://api.example.com/v1/health
dns_lookup:    0.120142s
tcp_connect:   0.148210s
tls_handshake: 0.180305s
ttfb_start:    0.240118s
total_time:    0.240490s
http_version:  2
```

对这笔总耗时 `240 ms`（刻度 `0`、`60`、`120`、`148`、`180`、`240 ms`）的样本逐段作差：

- **DNS 解析阶段** = `120 - 0` = `120 ms`（跨网递归回源耗时异常放大；若跳出 `1.0 s` / `5.0 s` 则是首台 DNS 丢包超时）；
- **TCP 三次握手** = `148 - 120` = `28 ms`（即客户端到机房的物理 `1 RTT = 28 ms`）；
- **TLS 1.3 握手** = `180 - 148` = `32 ms`（约 `1 RTT` + `4 ms` 验签，确认 `1-RTT` 正常且无在线 OCSP 阻塞）；
- **请求与首包** = `240 - 180` = `60 ms`（含业务处理与 `1 RTT` 回传）。一眼即可锁定 `120 ms` 瓶颈出在 DNS。

![curl 相邻时间戳相减，一眼锁定 120 ms 卡在 DNS](assets/04-udp-quic-dns-tls/fig-09.svg)

第二刀用 `dig` 验明 EDNS0、`TCP 53` 回退与权威委派链 [[2]](https://datatracker.ietf.org/doc/html/rfc1035) [[5]](http://web.archive.org/web/20261201141523/https://dnsflagday.net/2020/)：

```bash
$ dig @10.96.0.10 api.example.com A +bufsize=1232 +dnssec
$ dig @10.96.0.10 api.example.com TXT +tcp
$ dig +trace +nodnssec api.example.com A
```

第三刀用 `openssl s_client` 一次性核验完整证书链、`X25519` 密钥共享与 `OCSP Stapling` 状态 [[9]](https://datatracker.ietf.org/doc/html/rfc8446) [[11]](https://datatracker.ietf.org/doc/html/rfc6066)：

```bash
$ openssl s_client -connect api.example.com:443 -servername api.example.com \
    -tls1_3 -alpn h2 -status </dev/null 2>/dev/null | \
    grep -E 'depth=|Protocol|Cipher|Server Temp Key|ALPN|OCSP Response Status|Cert Status|Next Update'
depth=2 C = US, O = Example Trust Services, CN = Example Root CA
depth=1 C = US, O = Example Trust Services, CN = Example TLS Intermediate CA
depth=0 CN = api.example.com
    Protocol  : TLSv1.3
    Cipher    : TLS_AES_128_GCM_SHA256
Server Temp Key: X25519, 253 bits
ALPN protocol: h2
OCSP Response Status: successful (0x0)
    Cert Status: good
    Next Update: Dec  8 11:59:58 2026 GMT
```

### 5.2 三起典型握手与解析故障复盘

#### 【示意】案例一：主 CoreDNS 宿主机静默黑洞撞上默认 `timeout:5` 与 `ndots:5` 引发网关积压

- **现象**：集群某宿主机网卡静默挂死导致其上 1 个 CoreDNS 副本失联，其余 7 个副本完好，但出向支付调用 P99 骤升至 `5.04 s` 与 `10.05 s`，连接池耗尽。
- **定位**：故障容器 `/etc/resolv.conf` 将失联节点排首位，且保留默认 `timeout:5`（无 `rotate`）与 `ndots:5` [[3]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。请求外部三级域名 `gw.pay-partner.com`（`2` 个点 `< 5`）时，每拼接一个 `search` 后缀（共 `3` 个后缀）都先向首台失联节点等满 `5 s` 再切备拿 `NXDOMAIN`，仅搜索域试探就耗时 `15 s`。第 `4` 轮查原始域名同样先在失联节点超时 `5 s` 再切备，尚未发 `SYN` 已累计耗时 `20 s`。
- **处置**：全节点部署 NodeLocal DNSCache（开启 `Serve-Stale` [[7]](https://datatracker.ietf.org/doc/html/rfc8767)），基线注入 `options timeout:1 attempts:2 ndots:2 rotate single-request-reopen` 并将外部域名改为末尾带根点的 FQDN，单副本掉电下 P99 波动 `< 3 ms`。

#### 【公开事故】案例二：Let's Encrypt OCSP 双斜杠修复击穿 CDN `12 h` 缓存引发约 `80%` 请求失败（`2017-05-19`）

- **现象**：`2017-05-18 17:25 UTC` 起，Let's Encrypt 先对部分合规 OCSP 客户端持续返回 HTTP `400`；至 `2017-05-19 06:05 UTC` 恶化为 OCSP 与 ACME 签发 API 的全面故障，约 `80%` 请求失败，直至 `22:58 UTC` 才完全恢复 [[21]](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922)。
- **定位**：OCSP 的 `GET` 请求采用标准 base64 编码（字符集含 `/`），Let's Encrypt 为修复少量含连续双斜杠的 base64 解码失败，在 Go 代码、内部 Web 服务器与 CDN 三处陆续关闭了 HTTP 重复斜杠折叠。但证书内嵌的 AIA OCSP URL 末尾带斜杠（`http://ocsp.int-x3.letsencrypt.org/`），严格按 RFC 6960 拼接 `{url}/{request}` 的客户端会发出形如 `GET //MFMw...` 的请求（占 `GET` 请求近半数） [[12]](https://datatracker.ietf.org/doc/html/rfc6960) [[21]](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922)。此前斜杠折叠掩盖了该缺陷；关闭折叠后这类请求全部解码失败并返回不可缓存的 HTTP `400`。随着 CDN 原有 `12 h` 缓存于部署满 `12 h` 后集中过期（`06:05 UTC`），大量 CDN 回源瞬间压垮源站，同时被两级上游 ISP 误判为 DDoS 开启清洗，导致即便 `11:32 UTC` 完成代码回滚，用户流量仍被阻断逾 `11 h` [[21]](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922)。
- **处置**：去掉证书配置中 OCSP URL 末尾斜杠，为 OCSP `4xx` 激增与总请求量建独立告警，并将 OCSP 与 ACME API 流量做隔离；服务端运维侧则应开启 `OCSP Stapling` 或采用仅 CRL 路线，避免客户端握手强依赖外部 CA OCSP 可用性。

#### 【公开事故】案例三：Cloudflare `1.1.1.1` 公共 DNS 全局前缀撤回中断 `62 min`（`2025-07-14`）

- **现象**：`2025-07-14 21:52`–`22:54 UTC`，Cloudflare `1.1.1.1` 公共递归 DNS 服务全球不可达达 `62 min`（`22:55 UTC` 闭单），使用 `1.1.1.1`、`1.0.0.1`、`2606:4700:4700::1111` 等地址的 UDP、TCP 与 DNS-over-TLS（DoT）查询流量同步骤降 [[22]](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)。
- **定位**：事件源于遗留服务拓扑管理系统的内部配置错误，而非攻击或 BGP 劫持。早在 `2025-06-06 17:38 UTC`，一次面向未投产数据本地化（DLS）服务的发布误将 `1.1.1.1` 解析器前缀关联进该测试拓扑，因当时未触发生产路由变更而静默潜伏逾五周。`07-14 21:48 UTC`，工程师为该未投产测试拓扑挂载一个离线测试机房，触发全局网络配置刷新，将 `1.1.1.0/24`、`1.0.0.0/24`、`2606:4700:4700::/48` 等前缀的发布范围瞬间缩减至单一离线站点并从全球生产边缘撤回 [[22]](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)。值得注意的是，使用域名 `cloudflare-dns.com` 的 DNS-over-HTTPS（DoH）流量因解析到另一组独立 IP 前缀而基本未受影响；同时，原前缀撤回还短暂暴露了 `AS4755` 对 `1.1.1.0/24` 的无关路由通告 [[22]](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)。
- **处置**：`22:01 UTC` 告警定级，`22:20 UTC` 启动配置回滚并在测试点验证手动恢复动作，至 `22:54 UTC` 全网路由与查询量恢复正常；事后推进废弃硬编码机房列表的旧拓扑同步系统，全面改用带健康监控的分阶段灰度发布 [[22]](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)。

## 第 6 章 · Runbook：DNS 解析、TLS 1.3 握手与 QUIC/HTTP/3 排障清单

线上遭遇「服务端内部耗时极低但客户端首包（TTFB）秒级跳刺」、证书报错或 HTTP/3 流量异常时，按以下 12 条量化检查项自上而下排查：

- [ ] **1. 用 `curl -w` 四阶段时间戳相减锁定慢环节**：执行第 5.1 节 `curl -w` 命令连续采样 10 次，分别计算 `namelookup`、`connect - namelookup`、`appconnect - connect` 与 `starttransfer - appconnect`。判据：本地缓存命中下 DNS 应 `< 5 ms`；TCP 握手应约等于 `1 RTT`；TLS 1.3 握手应约等于 `1 RTT + < 10 ms`；哪一段差值异常凸起就只查哪一层。
- [ ] **2. 审计 `/etc/resolv.conf` 超时、搜索域与端口碰撞参数**：检查宿主机与容器内 `/etc/resolv.conf`。判据：严禁保留默认 `timeout:5` 无 `rotate`；生产基线设为 `options timeout:1 attempts:2 ndots:2 rotate single-request-reopen`，高频外部域名在配置中补齐末尾根点（FQDN）以跳过无效搜索域拼接。
- [ ] **3. 校验 EDNS0 `1232 B` 缓冲与 `UDP 53` / `TCP 53` 双栈连通性**：执行 `dig @<dns_ip> <domain> +bufsize=1232 +dnssec` 与 `dig @<dns_ip> <domain> +tcp`。判据：自建递归与权威服务器 EDNS0 缓冲上限必须设为 `1232 B`（Unbound `edns-buffer-size: 1232`、CoreDNS `bufsize 1232`、BIND `edns-udp-size 1232`），以避开 IPv6 `1280 B` 分片黑洞；安全组、NetworkPolicy 与出口防火墙必须同时放通 `UDP 53` 与 `TCP 53` 以承接 `TC=1` 截断回退。
- [ ] **4. 核查权威区负缓存 `SOA MINIMUM` 与递归器 `Serve-Stale` 兜底**：执行 `dig +noall +authority nonexistent.<domain>` 查看末尾负缓存 TTL，并检查 CoreDNS / Unbound 配置。判据：权威 `SOA` 负缓存 TTL 应控制在 `30–60 s`，防止发布顺序倒置锁住 `NXDOMAIN` 数十分钟；递归缓存层启用 RFC 8767 `Serve-Stale`（过期容忍 `24 h`、回客户端 `30 s` TTL），隔离上游权威故障。
- [ ] **5. 验证 TLS 1.3 协商率与首包 `key_share` 曲线匹配**：执行 `openssl s_client -connect <host>:443 -servername <host> -tls1_3 </dev/null` 检查 `Protocol` 与 `Server Temp Key`。判据：网关同时启用 `X25519:P-256` 曲线，确保 `ClientHello` 首包 `key_share` 一次命中完成 `1 RTT` 握手，不触发退化至 `2 RTT` 的 `HelloRetryRequest`。
- [ ] **6. 巡检证书链完整度与 `OCSP Stapling` 预热状态**：执行 `openssl s_client -connect <host>:443 -servername <host> -status </dev/null`。判据：`depth=` 必须包含叶子证书（`depth=0`）与完整中间 CA（`depth>=1`），不要依赖浏览器 AIA 补拉。对仍提供 OCSP 服务的 CA 证书，应输出 `OCSP Response Status: successful (0x0)` 且 `Cert Status: good`；Let's Encrypt 等已关停 OCSP、仅发 CRL 的 CA 无 OCSP 响应属正常，从而确保握手路径 `0 ms` 外部 CA 依赖。
- [ ] **7. 严守 `0-RTT Early Data` 幂等白名单与 `425 Too Early` 防护**：若网关开启 `ssl_early_data on` 或 QUIC `0-RTT`，核查反向代理转发配置与后端拦截中间件。判据：必须向后端透传 `Early-Data: 1` 请求头；一切非幂等写接口（`POST`/`PUT`/`DELETE`、扣费、发券）收到 `Early-Data: 1` 必须拒绝执行并返回 HTTP `425 Too Early` 强制客户端走 `1-RTT` 重试。
- [ ] **8. 监控宿主机 UDP 缓冲区溢出并开启 `UDP GSO / GRO` 卸载**：间隔 10 秒执行 `nstat -az | grep -E 'UdpRcvbufErrors|UdpSndbufErrors|UdpInErrors'`，并跑 `ethtool -k <iface> | grep udp`。判据：`UdpRcvbufErrors` 增量必须为 `0`（若增长则调大 `net.core.rmem_max` 与 `SO_RCVBUF`）；运行高吞吐 QUIC 的宿主机需采用 Linux `5.15+` 并开启 `UDP_SEGMENT`（GSO）与 `UDP_GRO`。
- [ ] **9. 核对 QUIC `1200 B` 首包垫片路径 MTU 与 `3600 B` 防放大证书体积**：用 `ping -M do -s 1252 <peer>`（IPv4）或 `curl --http3-only -v` 测试路径无分片可达性，并统计服务端握手回包总字节数。判据：端到端路径必须放行至少 `1200 B` QUIC `Initial` 载荷；服务端证书链 + OCSP 装订总大小宜精简在 `2800 B` 以内，避免触及未验地址 `3 × 1200 B = 3600 B` 防放大上限而多耗 `1 RTT`。
- [ ] **10. 验证多实例网关前置 L4 LB 的 Server CID 路由保持**：在连接持续传输期间模拟客户端源端口或源 IP 切换，或查看网关 `stateless_reset_sent` 指标。判据：四层负载均衡器必须从 QUIC 短包头的 Server CID（允许 `0–20 B`，生产多约定 `8 B` 定长）提取后端实例编号转发，禁止对 `UDP 443` 仅做静态四元组哈希。
- [ ] **11. 检查 `Alt-Svc` 通告、防火墙 `UDP 443` 放行与客户端竞速回退**：核查网关响应头 `Alt-Svc: h3=":443"; ma=86400` 及安全组入向 `UDP 443` 规则，并审视客户端 SDK 配置。判据：服务端双栈同时监听 `TCP 443` 与 `UDP 443`；客户端须开启双栈竞速回退（如 Chrome 延迟 `TLS/TCP` 最多 `300 ms` 与 QUIC 竞速，生产禁用 `--http3-only`），以兼容约 `4%–5%` 拦截或限速 UDP 的受限路径。
- [ ] **12. 校准有状态防火墙 `nf_conntrack` UDP 超时与边缘 `notrack` 规则**：执行 `sysctl net.netfilter.nf_conntrack_udp_timeout net.netfilter.nf_conntrack_udp_timeout_stream` 与 `conntrack -S`。判据：高并发边缘 QUIC 网关对 `UDP 443` 配置 `nftables / iptables raw notrack` 防流表打满；需要长保活的 QUIC 客户端将 `PING` 帧间隔设为 `20–25 s`（小于默认 `30 s` NAT UDP 超时）。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：IPv6 `1280 B` 最小链路 MTU 与 IP 分片丢包机制，解释为何 EDNS0 选定 `1232 B`、QUIC 首包选定 `1200 B`。
- [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：TCP 序列号重传歧义、`200 ms` `TCP_RTO_MIN` 与 HTTP/2 单连接 `ofo_queue` 队头阻塞的内核根因。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：TSO/GSO/GRO 分段聚合卸载、`UdpRcvbufErrors` 接收队列溢出与 `nf_conntrack` 表项生命周期。
- [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：权威 DNS 与 EDNS Client Subnet（ECS）在跨地域 GSLB 流量调度与 Anycast 容灾切流中的协同。
- [NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)：南北向边缘网关终止 HTTP/3 与 TLS 1.3、东西向服务网格 mTLS 证书轮换的工程落地。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：Kubernetes Pod `ndots:5` 搜索风暴、同源端口 `conntrack` 插入竞态与 NodeLocal DNSCache 架构。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：DNS 故障切换收敛时间 `dnswait`、握手往返预算与 `tools/arith.py` 复算方法。
- 外部参考：[nginx 系列 · TLS 1.3、HTTP/2 与 HTTP/3 网关生产配置](https://zyaochen.github.io/nginx-devops/ops/08-tls-http2-http3/)：Nginx `listen 443 quic`、`ssl_stapling` 与 `0-RTT` 防重放完整配置模板。

## 参考文献

[1] Jon Postel. User Datagram Protocol. RFC 768 (1980) [https://datatracker.ietf.org/doc/html/rfc768](https://datatracker.ietf.org/doc/html/rfc768)

[2] Paul Mockapetris. Domain Names — Implementation and Specification. RFC 1035 (1987) [https://datatracker.ietf.org/doc/html/rfc1035](https://datatracker.ietf.org/doc/html/rfc1035)

[3] Linux man-pages project. resolv.conf(5) — Linux manual page (man7.org) [https://man7.org/linux/man-pages/man5/resolv.conf.5.html](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)

[4] Joao Damas, Michael Graff & Paul Vixie. Extension Mechanisms for DNS (EDNS(0)). RFC 6891 (2013) [https://datatracker.ietf.org/doc/html/rfc6891](https://datatracker.ietf.org/doc/html/rfc6891)

[5] DNS-OARC & DNS Community. DNS flag day 2020 (2020; Wayback archive) [http://web.archive.org/web/20261201141523/https://dnsflagday.net/2020/](http://web.archive.org/web/20261201141523/https://dnsflagday.net/2020/)
[6] Mark Andrews. Negative Caching of DNS Queries (DNS NCACHE). RFC 2308 (1998) [https://datatracker.ietf.org/doc/html/rfc2308](https://datatracker.ietf.org/doc/html/rfc2308)

[7] David Lawrence, Warren Kumari & Puneet Sood. Serving Stale Data to Improve DNS Resiliency. RFC 8767 (2020) [https://datatracker.ietf.org/doc/html/rfc8767](https://datatracker.ietf.org/doc/html/rfc8767)

[8] Tim Dierks & Eric Rescorla. The Transport Layer Security (TLS) Protocol Version 1.2. RFC 5246 (2008) [https://datatracker.ietf.org/doc/html/rfc5246](https://datatracker.ietf.org/doc/html/rfc5246)

[9] Eric Rescorla. The Transport Layer Security (TLS) Protocol Version 1.3. RFC 8446 (2018) [https://datatracker.ietf.org/doc/html/rfc8446](https://datatracker.ietf.org/doc/html/rfc8446)

[10] David Cooper, Stefan Santesson, Stephen Farrell, Sharon Boeyen, Russell Housley & Tim Polk. Internet X.509 Public Key Infrastructure Certificate and Certificate Revocation List (CRL) Profile. RFC 5280 (2008) [https://datatracker.ietf.org/doc/html/rfc5280](https://datatracker.ietf.org/doc/html/rfc5280)

[11] Donald Eastlake 3rd. Transport Layer Security (TLS) Extensions: Extension Definitions. RFC 6066 (2011) [https://datatracker.ietf.org/doc/html/rfc6066](https://datatracker.ietf.org/doc/html/rfc6066)

[12] Stefan Santesson, Michael Myers, Rich Ankney, Ambarish Malpani, Slava Galperin & Carlisle Adams. X.509 Internet Public Key Infrastructure Online Certificate Status Protocol — OCSP. RFC 6960 (2013) [https://datatracker.ietf.org/doc/html/rfc6960](https://datatracker.ietf.org/doc/html/rfc6960)

[13] Jana Iyengar & Martin Thomson (Eds.). QUIC: A UDP-Based Multiplexed and Secure Transport. RFC 9000 (2021) [https://datatracker.ietf.org/doc/html/rfc9000](https://datatracker.ietf.org/doc/html/rfc9000)

[14] Martin Thomson & Sean Turner (Eds.). Using TLS to Secure QUIC. RFC 9001 (2021) [https://datatracker.ietf.org/doc/html/rfc9001](https://datatracker.ietf.org/doc/html/rfc9001)

[15] Jana Iyengar & Ian Swett (Eds.). QUIC Loss Detection and Congestion Control. RFC 9002 (2021) [https://datatracker.ietf.org/doc/html/rfc9002](https://datatracker.ietf.org/doc/html/rfc9002)

[16] Mike Bishop (Ed.). HTTP/3. RFC 9114 (2022) [https://datatracker.ietf.org/doc/html/rfc9114](https://datatracker.ietf.org/doc/html/rfc9114)

[17] Charles Krasic, Mike Bishop & Alan Frindell (Ed.). QPACK: Field Compression for HTTP/3. RFC 9204 (2022) [https://datatracker.ietf.org/doc/html/rfc9204](https://datatracker.ietf.org/doc/html/rfc9204)

[18] Mark Nottingham, Patrick McManus & Julian Reschke. HTTP Alternative Services. RFC 7838 (2016) [https://datatracker.ietf.org/doc/html/rfc7838](https://datatracker.ietf.org/doc/html/rfc7838)

[19] Linux Kernel Organization. Segmentation Offloads (Documentation/networking/segmentation-offloads.rst) [https://docs.kernel.org/networking/segmentation-offloads.html](https://docs.kernel.org/networking/segmentation-offloads.html)

[20] Adam Langley et al. The QUIC Transport Protocol: Design and Internet-Scale Deployment. ACM SIGCOMM (2017) [https://dl.acm.org/doi/10.1145/3098822.3098842](https://dl.acm.org/doi/10.1145/3098822.3098842)

[21] Josh Aas (Let's Encrypt). May 19, 2017: OCSP and Issuance Outage Postmortem. Let's Encrypt Community Support (2017) [https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922)

[22] Ash Pallarito & Joe Abley. Cloudflare 1.1.1.1 Incident on July 14, 2025. Cloudflare Blog (2025) [https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)

---

上一篇：[NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md) · [目录](./README.md) · 下一篇：[NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)


