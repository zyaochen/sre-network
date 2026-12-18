# NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞

> 数据包离开网卡前依次经过物理成帧、二层交换、邻居解析与路径 MTU 裁切四道环节。最小 64B 以太网帧在线缆上实占 84B，把 10 Gbps 链路包率限制在 14.88 Mpps；二层帧无 TTL 字段，单点成环即可打满上联；Linux 默认 `gc_thresh3=1024` 会在大子网或高密容器节点拒建新邻居项；隧道封装占用 24–60B 后，若防火墙拦截 ICMP 差错报文，就会导致握手正常但 TLS 证书大包长期超时的 PMTUD 黑洞。
>
> 本篇聚焦单机网卡到跨子网第一跳网关的链路层与路径 MTU 边界，覆盖物理帧开销与 CRC 校验、VLAN 与生成树故障域、ARP/NDP 状态机与内核参数、隧道 MTU/MSS 算术及 PMTUD 黑洞排障，不展开内核软中断调优与多跳路由协议细节。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **网卡跑不满带宽，先看包率（pps）是否触及物理成帧上限**。IEEE 802.3 规定最小二层帧为 64B，叠加前导码 7B、帧起始符 1B 与帧间距 12B 后线缆实占 84B（672 bit），10 Gbps 链路的理论极限包率仅为 14.88 Mpps [[1]](https://standards.ieee.org/ieee/802.3/10422/)。
- **二层帧头没有 TTL 字段，广播域边界就是故障影响范围**。802.1Q 用 4B 标签切出 4094 个可用 VLAN [[4]](https://standards.ieee.org/ieee/802.1Q/10323/)，生成树（STP/RSTP）靠阻塞冗余口破环 [[5]](https://standards.ieee.org/ieee/802.1D/3387/)。一旦光模块闪断连续漏收 3 个 BPDU 成环，广播帧即按线速增殖，因此现代机房普遍在机柜顶（ToR）终结二层并转向三层路由 [[6]](https://datatracker.ietf.org/doc/html/rfc7938)。
- **ARP 与 NDP 负责三层到二层的地址映射，默认邻居表容量在大子网容易溢出**。IPv4 ARP 靠全网广播寻址 [[7]](https://datatracker.ietf.org/doc/html/rfc826)，Linux 默认 `gc_thresh1/2/3` 仅为 `128 / 512 / 1024` [[9]](https://docs.kernel.org/networking/ip-sysctl.html)，在 `/16` 子网或高密容器节点触及 1024 硬上限即直接丢包。IPv6 NDP 改用请求节点组播 `ff02::1:ffXX:XXXX` 匹配后 24 位，消除了全子网广播唤醒 [[10]](https://datatracker.ietf.org/doc/html/rfc4861)。
- **隧道封装叠加「禁 ICMP」防火墙，是「小包通、大包卡死」的常见成因**。VXLAN 固定占用 50B [[16]](https://datatracker.ietf.org/doc/html/rfc7348)，在 1500B 链路上将内层 MTU 压至 1450B、MSS 压至 1410B。若路径拦截 ICMP Type 3 Code 4 或 ICMPv6 `Packet Too Big` [[14]](https://datatracker.ietf.org/doc/html/rfc1191) [[15]](https://datatracker.ietf.org/doc/html/rfc8201)，60B 握手可正常通过，1500B 的 TLS 证书大包则会反复重传直至超时断开 [[17]](https://datatracker.ietf.org/doc/html/rfc2923) [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。
- **MSS 钳制只覆盖 TCP，UDP 与 QUIC 必须依赖包化层探测或端到端巨型帧**。改写 SYN 包 MSS 对 UDP/QUIC 无效。根治需要双向放行差错 ICMP，并在主机启用 RFC 4821 / RFC 8899 探测（`tcp_mtu_probing=1`）[[19]](https://datatracker.ietf.org/doc/html/rfc4821) [[20]](https://datatracker.ietf.org/doc/html/rfc8899)，或在数据中心端到端对齐 9000B 巨型帧。

本文按四个网络运维维度展开底层接口分析。连通与寻址说明 IP 如何经 ARP/NDP 映射为 48 位 MAC，以及 VLAN 与 MTU 如何决定单帧可达性；容量与排队量化 38B 物理帧外框对线速包率与串行化时延的约束；故障域与收敛剖析未知单播洪泛、STP 破环与免费 ARP 切流的失效边界；可观测与防护给出 `ethtool -S`、`ip -s neigh`、`ping -M do` 与 `tracepath` 的定量判据。

![包出网卡过三道本地关卡，每层失效表现截然不同](assets/01-l2-l3-mtu/fig-01.svg)

| 章节 | 回答的线上问题 | 关键协议与内核参数 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · 以太网物理帧 | 为什么 10G 网卡跑不到 10 Gbps 就丢包？CRC 拦得住所有损坏吗？ | IEEE 802.3 前导码 / IFG、FCS CRC-32 | `ethtool -S`、`ip -s link` |
| 第 2 章 · 二层交换与 VLAN | 同网段跨交换机为何不通？二层环路怎样瘫痪整片 VLAN？ | MAC 老化、802.1Q VID / Native VLAN、RSTP | `bridge fdb show`、`tcpdump -e` |
| 第 3 章 · ARP 与 IPv6 NDP | 为何报 `Neighbour table overflow`？多网卡为何回错 MAC？ | RFC 826 / 4861、`gc_thresh1/2/3`、`arp_ignore` | `ip -4/-6 -s neigh`、`sysctl` |
| 第 4 章 · MTU、MSS 与 PMTUD | VXLAN 吃掉多少字节？为何 MSS 钳制救不了 QUIC 和 UDP？ | RFC 1191 / 8201、VXLAN 50B、`tcp_mtu_probing` | `ss -i`、`nft list ruleset` |
| 第 5–6 章 · 反模式与 Runbook | 握手成功但 TLS 卡死怎么定位？非对称 MTU 怎么抓现行？ | ICMP 3/4、ICMPv6 PTB、SVI MTU 对齐 | `ping -M do -s`、`tracepath` |

## 第 1 章 · 以太网帧的物理开销决定了线速包率上限

评估网卡水位只看 `10 Gbps` 或 `100 Gbps` 比特率是典型盲区：线缆上传输的每一帧都带有物理时钟同步头、二层头、校验尾和静默间距，这 38B 固定开销决定了网络设备往往先撞上包率（pps）天花板。

### 1.1 线缆字节构成：从 64B 最小帧到 84B 线缆占用

`tcpdump` 只展示目的 MAC 到三层载荷，而在 IEEE 802.3 光电通道上，每个以太网帧都包含 6 段不可省略的字节 [[1]](https://standards.ieee.org/ieee/802.3/10422/)：

1. **前导码（Preamble，7 B）**：7 字节 `10101010` 交替信号，供接收端网卡 PHY 锁相环恢复时钟。
2. **帧起始符（SFD，1 B）**：固定 `10101011`，标志紧随其后的是目的 MAC 首比特。
3. **二层帧头（L2 Header，14 B）**：由目的 MAC（6B）、源 MAC（6B）与 `EtherType`（2B）组成，常见 `EtherType` 包括 `0x0800` IPv4、`0x0806` ARP、`0x86DD` IPv6 与 `0x8100` 802.1Q 标签。
4. **三层载荷与填充（Payload + Pad，46–1500 B）**：标准 MTU 上限为 1500B。若三层包不足 46B（如纯 TCP ACK 仅 40B），硬件自动补零至 46B，保证目的 MAC 到 FCS 总长不低于 64B [[1]](https://standards.ieee.org/ieee/802.3/10422/)。
5. **帧校验序列（FCS，4 B）**：覆盖二层头至填充末尾的 CRC-32 硬件校验值。
6. **帧间距（IFG，12 B）**：两帧间至少 96 bit（12B）的静默恢复期。

![最小 64B 帧在线上实占 84B，把 10G 包率锁在 14.88 Mpps](assets/01-l2-l3-mtu/fig-02.svg)

除三层载荷外，每帧在线缆上的固定开销恒为 $`7 + 1 + 14 + 4 + 12 = 38\text{ B}`$。发送最小 64B 二层帧时，线缆实占 $`64 + 20 = 84\text{ B}`$（672 bit），10 Gbps 链路的理论极限包率为：

$$\text{PPS}_{\max}(10\text{ Gbps}, 64\text{ B}) = \frac{10 \times 10^9\text{ bit/s}}{672\text{ bit/frame}} \approx 14,880,952\text{ pps} \approx 14.88\text{ Mpps}$$

此时即便物理线缆 100% 跑满，监控采集到的二层帧速率仅 $`14.88\text{ Mpps} \times 64\text{ B} \times 8 \approx 7.62\text{ Gbps}`$，三层有效载荷只有 $`5.48\text{ Gbps}`$。相比之下，满载 1500B 大帧在线缆占 $`1500 + 38 = 1538\text{ B}`$（12,304 bit），跑满 10 Gbps 仅需 $`0.813\text{ Mpps}`$。同样跑满万兆，64B 小包每秒触发的描述符与软中断次数是大包的 18.3 倍（详见 [NET-05](./05-linux-netstack.md)）。这正是 Redis 小包与 SYN Flood（见 [NET-13](./13-edge-ddos-outages.md)）在低带宽水位下就能耗尽 CPU 的物理根源。

### 1.2 串行化时延：高速链路消除了巨型帧队头阻塞

网卡把整包比特依次推上线缆的单向耗时即串行化时延 $`T_{\text{serial}} = (L_{\text{bytes}} \times 8) / R_{\text{bps}}`$。用 `tools/arith.py`（见 [NET-22](./22-network-arithmetic.md)）复算：

```bash
$ python3 tools/arith.py serial 1500 10
serialization 1.200 us
$ python3 tools/arith.py serial 1538 10
serialization 1.230 us
$ python3 tools/arith.py serial 84 10
serialization 0.067 us
$ python3 tools/arith.py serial 9000 10
serialization 7.200 us
$ python3 tools/arith.py serial 9000 100
serialization 0.720 us
```

早期 100 Mbps / 1 Gbps 时代，一个 9000B 巨型帧占口长达 $`720\ \mu\text{s}`$ 或 $`72\ \mu\text{s}`$，会明显阻塞尾随的延迟敏感小包。在 10 Gbps 链路上，1500B 载荷串行化仅需 $`1.200\ \mu\text{s}`$（含 38B 开销共 1538B 为 $`1.230\ \mu\text{s}`$，84B 最小帧为 $`0.067\ \mu\text{s}`$），9000B 巨型帧也只需 $`7.200\ \mu\text{s}`$。到了 100 Gbps，9000B 串行化进一步降至 $`0.720\ \mu\text{s}`$，使 9000B 成为现代机房的常用基线。

### 1.3 FCS CRC-32 校验边界与静默数据损坏

光纤端面脏污、AOC 线缆折损或光模块老化引发误码时，接收网卡 MAC 层重算 CRC-32 与帧尾 4B FCS 不符会在硬件直接丢帧。坏帧不会上送内核，因此 `tcpdump` 无法捕获，必须查 `ethtool -S` [[3]](https://docs.kernel.org/networking/statistics.html)：

```bash
$ ethtool -S eth0 | grep -E 'crc|frame|symbol|pcs'
     rx_crc_errors_phy: 4819
     rx_frame_errors: 0
     rx_symbol_err_phy: 4823
     rx_pcs_symbol_err_phy: 4823
```

排查时需关注两条约束。一是存储转发模式下 CRC 错包具有单跳局部性：交换机在入向直接丢弃坏帧并每跳重算 FCS，因此可直接定位到紧邻它的光纤或两端光模块。现代数据中心普遍开启直通转发（Cut-Through），已开始发送的坏帧会被标记坏 FCS（Stomped CRC）传往下游并推高下游 `rx_crc_errors`，排障时须沿路径回溯到最先出现错包与 `rx_symbol_err` 的那一跳。

二是 FCS 无法拦截片上内存与总线比特翻转。Stone 与 Partridge 在 SIGCOMM 2000 实测发现，互联网每 1100 至 32,000 个包就有 1 个通过了链路层 CRC 却在 TCP 校验和阶段失败；最终仍有约每 1600 万至 100 亿个包出现 1 次连 TCP 校验和也未检出的损坏 [[2]](https://dl.acm.org/doi/10.1145/347059.347561)。数据包在路由器或主机内存与 DMA 期间受损后，发送网卡会为其重算出「合法」FCS；而 16 位 TCP 校验和在均匀随机错误下的理论漏检率约为 $`1/65536`$（真实非随机错误下因流量模式而异），因此端到端完整性必须靠上层 TLS MAC 或存储 CRC32C 兜底。

## 第 2 章 · 二层交换、MAC 漂移与广播风暴的影响范围

二层交换机围绕 48 位 MAC 地址即插即用转发。以太网帧头既无聚合层次也无跳数限制（TTL），广播域覆盖多大，单点故障的波及范围就有多大。

### 2.1 MAC 自学习、未知单播洪泛与漂移告警

交换机转发表（FDB）维护 `VLAN + MAC -> 端口 + 老化时间`（默认常为 300 秒），每收一帧执行两步：

1. **源 MAC 学习与漂移**：记录 `源 MAC -> 入端口`。虚机迁移或 VIP 切流会产生单次正常的 MAC 漂移；若同一 MAC 在两个端口间每秒高频跳变（MAC Flapping），说明下游存在二层环路。
2. **查表转发与未知单播洪泛**：目的 MAC 为广播 `FF:FF:FF:FF:FF:FF` 时，交换机向同 VLAN 其余所有端口复制发送；单播命中 FDB 则单口转发。若单播未命中 FDB（如表项已按 300 秒老化，而上游网关 ARP 缓存设了 1200 秒仍在持续发包），交换机同样向同 VLAN 所有端口洪泛（Unknown Unicast Flooding），在非对称路径下容易打满旁路低速设备端口。

### 2.2 802.1Q VLAN 标签与 Native VLAN 陷阱

IEEE 802.1Q 在源 MAC 后插入 4B 标签，其中 `TPID 0x8100` 占 2B，`TCI` 占 2B，包含 3 bit PCP 优先级、1 bit DEI 与 12 bit VID [[4]](https://standards.ieee.org/ieee/802.1Q/10323/)。3 bit PCP 是 RoCEv2 无损网络 PFC 死锁治理的队列锚点（见 [NET-19](./19-rdma-rocev2-pfc.md)）；12 bit VID 扣除保留的 `0` 与 `4095` 后共提供 4094 个可用 VLAN [[4]](https://standards.ieee.org/ieee/802.1Q/10323/)，标准帧长上限同步由 1518B 扩至 1522B。

线上高频错配有两类。一是宿主机配置了 `eth0.100` 打标子接口，交换机却仍设为 Access 口导致带标帧被丢弃。二是 Trunk 两端 Native VLAN 不一致：Native VLAN 帧在线缆上不带标签，若 A 端设为 VLAN 10、B 端误设为 VLAN 20，流量会静默串入错误安全域并扰乱生成树状态。生产规范应禁止业务使用 VLAN 1，跨设备 Trunk 统一强制打标。

### 2.3 STP/RSTP 的结构缺陷与三层 ToR 架构演进

三层路由成环有 IP `TTL`（IPv6 `Hop Limit`）递减至 0 丢弃作为兜底。二层帧无 TTL，一旦成环，单帧广播在毫秒级内增殖并占满 100% 线速，交换机控制面 CPU 因处理广播和每秒数万次 MAC 翻转升至 100%，整片 VLAN 随之失联。

IEEE 802.1D（STP）与 802.1w（RSTP）靠逻辑阻塞冗余端口维持无环树 [[5]](https://standards.ieee.org/ieee/802.1D/3387/)，在大规模机房存在两个突出局限。一是会浪费一半上联冗余带宽；二是单点控制面异常可能引发全网风暴，只要单向光纤故障或软件卡顿导致阻塞口连续 3 次漏收 BPDU，端口就会误切入转发态构成物理环路。

![二层环路无 TTL 兜底，单点 BPDU 丢失即可打满上联](assets/01-l2-l3-mtu/fig-03.svg)

现代数据中心按 RFC 7938 在每台机柜顶交换机（ToR）终结二层：每柜独立分配 `/24` 或 `/64` 子网，ToR 向上全部运行 eBGP + ECMP 三层多路径转发 [[6]](https://datatracker.ietf.org/doc/html/rfc7938)（详见 [NET-06](./06-clos-topology.md)、[NET-07](./07-dc-bgp-bfd.md)）。即便某根机柜跳线误接成环，广播风暴也被限制在单机柜内不会跨柜扩散；需要二层互通的多租户场景则由 VXLAN + EVPN 在三层网络上按需承载（见 [NET-08](./08-overlay-evpn-dpu.md)）。

## 第 3 章 · ARP 与 IPv6 NDP：三层到二层的地址映射与常见挂死点

路由表算出下一跳 IP 后，网卡必须通过 IPv4 ARP 或 IPv6 NDP 将下一跳 IP 映射为 48 位目的 MAC，才能封装二层帧头。

### 3.1 RFC 826 ARP、免费 ARP 与云网络限制

Linux 发包查不到同子网目标 `10.0.1.25` 的邻居项时，先将待发包暂存入队列（`unres_qlen=101`），再发出目的 MAC 为 `FF:FF:FF:FF:FF:FF` 的广播 ARP 请求（`EtherType=0x0806`）[[7]](https://datatracker.ietf.org/doc/html/rfc826)。同 VLAN 所有主机网卡都会被中断唤醒，但只有目标主机单播回复 ARP Reply。

主备高可用组件（Keepalived、MetalLB L2）切流时，会发送源目 IP 均为 VIP 的免费 ARP（GARP，RFC 5227 称 ARP Announcement）[[8]](https://datatracker.ietf.org/doc/html/rfc5227)，一次性刷新交换机 FDB 与同子网网关的旧 MAC 缓存。RFC 5227 定义的主动地址冲突检测（ACD Probe）则要求将源 IP 置为 `0.0.0.0` 以免污染邻居缓存，GARP 仅在已有冲突宿主收到时触发被动防卫。需注意公有云 VPC 虚拟网络普遍拦截二层 GARP 防欺骗，云上 VIP 切换应改调云路由 API 或 BGP。

### 3.2 Linux 邻居状态机与 `gc_thresh3=1024` 硬上限溢出

Linux `neighbour` 子系统用统一状态机管理 ARP 与 NDP 表项（`ip neigh show` 可见）[[9]](https://docs.kernel.org/networking/ip-sysctl.html)：

- **`INCOMPLETE`**：已发请求未收应答，默认最多广播探测 `mcast_solicit=3` 次（间隔 1 s）。长期停留代表链路断、VLAN 错或对端宕机。
- **`REACHABLE`**：有效可达态，有效期在 `base_reachable_time_ms`（默认 `30000 ms` 即 `30 s`）的 `0.5–1.5` 倍（15–45 s）间随机取值，用以防止同步重探风暴 [[9]](https://docs.kernel.org/networking/ip-sysctl.html) [[10]](https://datatracker.ietf.org/doc/html/rfc4861)。
- **`STALE`**：超期未确认的陈旧态（并非断连）。闲置超 `gc_stale_time=60 s` 且无引用时可被回收；一旦有包要发则沿用旧 MAC 立即发包并转入 `DELAY`。
- **`DELAY` 与 `PROBE`**：先等待 `delay_first_probe_time=5 s`。期间若有上层 TCP 确认则直接回到 `REACHABLE`，否则进入 `PROBE` 发 `ucast_solicit=3` 次单播重探，全败则置为 `FAILED` 并丢包 [[9]](https://docs.kernel.org/networking/ip-sysctl.html) [[10]](https://datatracker.ietf.org/doc/html/rfc4861)。

![ARP 表超 1024 条即拒建新项，大子网必须调高阈值](assets/01-l2-l3-mtu/fig-05.svg)

Linux 默认三级回收阈值是常见的生产隐患，且 IPv4 `net.ipv4.neigh.default.*` 与 IPv6 `net.ipv6.neigh.default.*` 各自独立 [[9]](https://docs.kernel.org/networking/ip-sysctl.html)。条目低于 `gc_thresh1=128` 时不触发回收，超过 `gc_thresh2=512` 后延迟 5 s 软回收；一旦活跃条目触及 `gc_thresh3=1024` 硬上限，内核直接拒建新邻居项，输出 `neighbor table overflow!` 并丢包。在 `/24` 子网下 1024 条足够（标准 256 个地址扣除网段与广播剩 254 个可用 IP，云 VPC 另扣网关等预留位）。但在 `/16` 大扁平网段（65,536 个地址，标准 65,534 个可用 IP）或单机运行数百 Pod 的节点（见 [NET-14](./14-container-cni.md)）上，默认上限很容易触顶，基线镜像应统一调至 `2048 / 4096 / 8192`。

### 3.3 多网卡 ARP Flux（串答）治理

Linux 默认采用弱主机模型，IP 归属整机而非单张网卡 [[9]](https://docs.kernel.org/networking/ip-sysctl.html)。多张同网段网卡并存时，默认 `arp_ignore=0` 允许 `eth0` 抢答配在 `eth1` 上的 IP；默认 `arp_announce=0` 允许网卡发 ARP 请求时把 `lo` 上的 DSR VIP 填作源 IP，导致网关将集群流量错引到单台后端。多宿主与 LVS/DSR 节点必须锁定 [[9]](https://docs.kernel.org/networking/ip-sysctl.html)：

```ini
# 仅应答配置在入包网卡自身的本地 IP
net.ipv4.conf.all.arp_ignore = 1
net.ipv4.conf.default.arp_ignore = 1
# 发 ARP 请求时优先选用出网卡自身匹配目标子网的主 IP
net.ipv4.conf.all.arp_announce = 2
net.ipv4.conf.default.arp_announce = 2
```

### 3.4 IPv6 NDP（RFC 4861）：请求节点组播与强制 DAD

IPv6 用基于 ICMPv6 的 NDP 取代了广播 ARP，包含邻居请求 NS（类型 135）、邻居通告 NA（类型 136）及路由发现 RS/RA（类型 133/134）[[10]](https://datatracker.ietf.org/doc/html/rfc4861)。解析目标 `2001:db8::1a2b:3c4d` 时，主机截取其后 24 位拼入 `ff02::1:ff00:0/104`，向请求节点组播地址 `ff02::1:ff2b:3c4d`（组播 MAC `33:33:ff:2b:3c:4d`）发送 NS。

![IPv6 NDP 用请求节点组播替代广播，消除了全网唤醒](assets/01-l2-l3-mtu/fig-04.svg)

同 `/64` 子网内后 24 位不同的其余上千张网卡均在硬件 MAC 过滤器直接丢弃该帧，不产生 CPU 中断开销。同时 RFC 4862 将重复地址检测（DAD）定为强制步骤 [[11]](https://datatracker.ietf.org/doc/html/rfc4862)：新配 IPv6 地址头 1 秒处于 `tentative` 试探态，期间立即 `bind` 会报 `EADDRNOTAVAIL`，直至 NS 探测确认无冲突才正式生效。

## 第 4 章 · MTU、MSS 与 PMTUD 黑洞：小包通、大包卡死的成因与治理

跨出本地二层后，整条转发路径上最窄那一跳的 MTU（最大传输单元）决定了大包能否送达。

### 4.1 IPv4 `DF=1`、IPv6 禁中途分片与 PMTUD 机制

早期 RFC 791 允许路由器中途切分 IPv4 大包 [[12]](https://datatracker.ietf.org/doc/html/rfc791)。但分片一旦丢失任意一片就需重传整包，无四层端口的后续分片会打乱 ECMP 与负载均衡哈希，还会拖慢路由器转发芯片。因此现代协议栈发出的 TCP 与主流隧道包默认置 `DF=1`（禁止分片）[[14]](https://datatracker.ietf.org/doc/html/rfc1191)。IPv6（RFC 8200）进一步取消了中间路由器分片，只允许源端分片，并规定全网最小链路 MTU 不低于 1280B [[13]](https://datatracker.ietf.org/doc/html/rfc8200)。

当不可分片的大包遇到窄链路时，标准靠路径 MTU 发现（PMTUD，RFC 1191 / RFC 8201）调节包长 [[14]](https://datatracker.ietf.org/doc/html/rfc1191) [[15]](https://datatracker.ietf.org/doc/html/rfc8201)。瓶颈路由器丢包并回送携带 `Next-Hop MTU` 的 ICMP Type 3 Code 4（Fragmentation Needed）或 ICMPv6 Type 2（Packet Too Big，PTB），源主机据此更新目的路由异常缓存（默认 600 秒）并按新上限缩包重传。

### 4.2 隧道封装算术：VXLAN 50B 损耗与 9000B 巨型帧收益

两端网卡都是 1500B 却在半路丢包，根源多为隧道封装外层头占用了内层预算：

- **GRE（24 B）**：外层 IPv4（20B）+ GRE（4B）= 24B，常用于跨机房隧道与 L4 DSR 回包（见 `SRE-RunBook` [流量调度与故障切换](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)）。
- **VXLAN（50 B，RFC 7348）**：外层 IPv4（20B）+ 外层 UDP（8B）+ VXLAN 头（8B）+ 内层以太网头（14B）= 50B [[16]](https://datatracker.ietf.org/doc/html/rfc7348)。在 IPv6 底网下开销为 70B（详见 [NET-08](./08-overlay-evpn-dpu.md)）。
- **WireGuard over IPv4（60 B）**：外层 IPv4（20B）+ UDP（8B）+ WG 头（16B）+ Poly1305 认证尾（16B）= 60B。IPv6 底网下为 80B，因此默认接口 MTU 取 1420B。

内层 MTU 再扣 20B IPv4 头与 20B 标准 TCP 头即得 TCP MSS，单包线缆有效率为 $`\eta = \text{MSS} / (L_{\text{wire\_mtu}} + 38\text{ B})`$。用 `tools/arith.py mtu` 复算六种典型组合：

```bash
$ python3 tools/arith.py mtu 1500 0
inner MTU 1500 B, TCP MSS 1460 B, wire payload efficiency 94.93%
$ python3 tools/arith.py mtu 1500 24
inner MTU 1476 B, TCP MSS 1436 B, wire payload efficiency 93.37%
$ python3 tools/arith.py mtu 1500 50
inner MTU 1450 B, TCP MSS 1410 B, wire payload efficiency 91.68%
$ python3 tools/arith.py mtu 1500 60
inner MTU 1440 B, TCP MSS 1400 B, wire payload efficiency 91.03%
$ python3 tools/arith.py mtu 9000 0
inner MTU 9000 B, TCP MSS 8960 B, wire payload efficiency 99.14%
$ python3 tools/arith.py mtu 9000 50
inner MTU 8950 B, TCP MSS 8910 B, wire payload efficiency 98.58%
```

![1500B 下 VXLAN 吃掉 50B，巨型帧把有效率拉回 98.58%](assets/01-l2-l3-mtu/fig-06.svg)

在 1500B 底网上跑 VXLAN 时，容器或虚机网卡必须显式配为 1450B（MSS 1410B），线缆有效率由 `94.93%` 降至 `91.68%`。同等条件下，GRE 为 `1476B / 1436B / 93.37%`，WireGuard 为 `1440B / 1400B / 91.03%`。若将机房 Underlay 端到端升至 9000B，裸转发有效率达 `99.14%`（MSS `8960B`），叠加 50B VXLAN 后内层 `8950B`（MSS `8910B`）仍保持 `98.58%`，且租户虚机可保留默认 1500B 免改配置。

### 4.3 PMTUD 黑洞成因与四道治理防线

PMTUD 在公网频繁失效主要有两个原因。一是大量防火墙无差别丢弃 ICMP 差错报文，这正是 RFC 2923 总结的典型黑洞场景 [[17]](https://datatracker.ietf.org/doc/html/rfc2923) [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。二是 Cloudflare 边缘实测指出的无状态 ECMP 路由问题：路由器对 TCP 按四元组哈希，对不带端口的 ICMP 差错包却只按外层源目 IP（源 IP 往往是中间路由器）哈希，常将其错分给不持有该 TCP 连接的另一台后端服务器 [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。

一旦差错包被拦截，60B 的三次握手（`SYN` / `SYN+ACK` 通告 `MSS=1460B`）与 320B 的 `ClientHello`（均低于 400B）仍可顺利通过。但服务端回传数千字节证书链切出的第一帧 1500B（`DF=1`）大包会在 1450B 隧道口被丢弃，回送的 ICMP 3/4 又被防火墙拦截，服务端只能持续重传 1500B 大包直至超时断开：

![防火墙一刀切拦截 ICMP，握手成功但大包永远卡死](assets/01-l2-l3-mtu/fig-07.svg)

四种工程治理手段的覆盖面与盲区对比如下：

![MSS 钳制只救 TCP，UDP 与 QUIC 必须靠路径探测或巨型帧](assets/01-l2-l3-mtu/fig-08.svg)

1. **精准放行控制类 ICMP / ICMPv6**：禁 `ping` 只拦 Echo Request（IPv4 Type 8 / IPv6 Type 128），安全组必须双向放行 IPv4 `ICMP Type 3 Code 4` 及 IPv6 `Type 2`（PTB）与 `Type 133–136`（NDP）。
2. **隧道入口配置 TCP MSS Clamping**：在网关转发链自动把双向 SYN 包的 MSS 压到出口路由 MTU 减 40B（IPv6 减 60B）。注意该手段只作用于明文可见的 TCP SYN，对 UDP、QUIC（见 [NET-04](./04-udp-quic-dns-tls.md)）以及非 TCP 载荷或中转节点上已封装的 GRE 外层包无效：

```bash
# nftables 自动按出口路由 MTU 钳制双向 SYN MSS（推荐）
nft add table inet mangle
nft add chain inet mangle forward '{ type filter hook forward priority mangle; }'
nft add rule inet mangle forward tcp flags syn / syn,rst tcp option maxseg size set rt mtu
# 等效 iptables 规则
iptables -t mangle -A FORWARD -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu
```

3. **开启包化层路径探测（PLPMTUD，RFC 4821 / RFC 8899）**：TCP（RFC 4821 [[19]](https://datatracker.ietf.org/doc/html/rfc4821)）与 QUIC/UDP（RFC 8899 [[20]](https://datatracker.ietf.org/doc/html/rfc8899)）不依赖 ICMP 负反馈。重传疑似触发黑洞时，发送端主动降到基线包长（`tcp_base_mss=1024`）探测，收到正向 ACK 后再二分上探 [[9]](https://docs.kernel.org/networking/ip-sysctl.html) [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。公网与混合云节点建议标配：

```ini
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_base_mss = 1024
```

4. **机房端到端对齐 9000B 巨型帧**：在自有可控机房或云专线私网，将主机网口、ToR 端口与三层网关 SVI 原子化对齐至 9000B。

## 第 5 章 · 线上反模式与典型故障拆解

### 5.1 【公开事故】Cloudflare 内部 ECMP 上线导致 ICMP 错路由与 PMTUD 黑洞（`2015-02`）

现象：2015 年 2 月，Cloudflare 在数据中心内部扩大使用等价多路径路由（ECMP）做服务器负载均衡后，一批通过 IP 隧道（主要是 IPv6-over-IPv4 隧道）访问服务的用户连接挂死 [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。小包握手正常，一旦服务端回传大于隧道有效载荷的响应报文，连接即卡死直至超时。

定位：数据中心路由器在 ECMP 转发 TCP 报文时按四元组 `(src ip, src port, dst ip, dst port)` 哈希，确保同一 TCP 流落到同一台后端服务器；但对沿途路由器回送的 ICMP `Type 3 Code 4`（Fragmentation Needed）或 ICMPv6 `Packet Too Big` 报文，ECMP 仅按二元组 `(src ip, dst ip)` 哈希，其中源 IP 是公网中间路由器的地址，导致 ICMP 差错报文经常被转发给并未承载该 TCP 连接的另一台服务器，在服务端形成典型的 ICMP 黑洞 [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。

处置：Cloudflare 分三步止损与根治：第一，对 IPv6 路径临时将出向路由 MTU 统一降至协议安全下限 `1,280 B`（`ip -6 route replace ... mtu 1280`）；第二，对 IPv4 启用 Linux RFC 4821 主动路径探测（`tcp_mtu_probing` 并将 `tcp_base_mss` 从默认 `512 B` 调至 `1,024 B`），绕开丢失的 ICMP 反馈 [[19]](https://datatracker.ietf.org/doc/html/rfc4821)；第三，研发并开源 `pmtud` 守护进程，把任意边缘节点收到的 ICMP 路径 MTU 报文广播至同组全部服务器，确保承载原连接的节点一定能收到降 MTU 通知 [[18]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)。

### 5.2 【公开事故】区域 ISP 对等环路在 RSTP 与 VLAN 隔离下仍引发约 `900 Mbps` 广播风暴（NovoCom，`2019-05`）

现象：孟加拉国核心网运营商 NovoCom Limited 披露，尽管自有托管交换网全程启用快速生成树协议（RSTP），且严格执行每个对等方独占 VLAN、绝不跨口复用的隔离策略，当通过二层交换机与客户或对等 ISP 互联时，一旦对端网络出现物理环路，己方交换机 CPU 仍会冲至近 `100%`、管理 IP 失联，客户侧丢包率高达 `100%`，运维只能逐一物理拔线排查故障对等口 [[21]](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)。

定位：团队使用现网同款 BDCOM S5612 交换机复现现场——对端未开启 STP 的两台交换机（A 与 B）在 VLAN `1` 与 `200` 间成环，己方交换机 Z 仅在互联口放行 VLAN `500`、本身并不参与环路。从对端向不存在 IP 仅发起一次 `PING`，即在交换机 Z 互联口产生约 `900 Mbps` 广播风暴流量 [[21]](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)。因为交换机 Z 自己发出的 BPDU 未从另一端口回环，RSTP 无法判定环路而不会把该口置为 `BLK` 阻塞态；交换机 Z 虽按配置丢弃非 VLAN `500` 帧，但仍须逐帧检查 VLAN 标签后再丢弃，迅速将控制面 CPU 推满 `100%` 致整机失联 [[21]](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)。

处置：对等互联边界尽量下沉至三层路由器而非二层交换机，从根源终结广播域；确需二层对接对等交换机时，在面向客户与对等方的接口强制启用 `storm control`（风暴抑制）与 `keepalive` 保护，且自有交换网严禁关闭 STP [[21]](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)。

### 5.3 【示意】故障三：`/16` 子网默认阈值导致整点 `Neighbour table overflow`

现象：`172.18.0.0/16` 扁平子网扩至 1400 台主机后，监控采集机每逢整点报 5%–15% `connect: No buffer space available`。

定位：查内核日志与邻居分布：

```bash
$ dmesg -T | tail -n 2
[Wed Dec  2 10:00:04 2026] neighbour: arp_cache: neighbor table overflow!
[Wed Dec  2 10:00:05 2026] neighbour: arp_cache: neighbor table overflow!
$ ip -4 -s neigh show | awk '{print $NF}' | sort | uniq -c
    891 REACHABLE
    129 STALE
      4 INCOMPLETE
```

整点并发直连 1400 台同子网节点时，表项迅速占满 1024 条：891 条活跃 `REACHABLE`、129 条仍被引用或尚未释放的 `STALE` 及 4 条 `INCOMPLETE`。强制垃圾回收后仍未低于上限，后续新连接直接触及 `gc_thresh3=1024` 硬上限。将 `gc_thresh1/2/3` 调至 `2048 / 4096 / 8192` 并落盘后，该类报错不再复现。

## 第 6 章 · Runbook：二层连通、ARP 异常与 MTU 黑洞排障清单

遇到同网段不通、偶发拒连或「小包通大包卡死」，按以下三层决策树与 12 条核查项逐层收敛：

![按物理错包、邻居状态、包长阶梯三步定位挂死](assets/01-l2-l3-mtu/fig-09.svg)

- [ ] **1. 核对物理载波与双工速率**：执行 `ip -s -s link show dev <iface>`（或读 `/sys/class/net/<iface>/carrier_changes`）与 `ethtool <iface>`。判据：必须同具 `UP` 与 `LOWER_UP`（无 `NO-CARRIER`），速率与 `Duplex: Full` 符合预期，载波切换计数（`transns` / `carrier_changes`）不增长。
- [ ] **2. 排查光功率与硬件 CRC 错包**：间隔 10 秒跑两次 `ethtool -S <iface> | grep -E 'crc|frame|symbol|drop|missed'` 并查 `ethtool -m <iface>`。判据：`rx_crc_errors` 与 `rx_frame_errors` 增量必为 `0`；若增长则定位为本跳光纤脏污或光模块劣化。
- [ ] **3. 核查是否触及线速包率（pps）上限**：执行 `sar -n DEV 1 5` 观察 `rxpck/s` 与 `txpck/s`。判据：10 Gbps 口接近 `14.88 Mpps`（或单核软中断满载，见 [NET-05](./05-linux-netstack.md)）即会丢包，需排查小包冲击或启用多队列 RSS/GRO。
- [ ] **4. 校验 802.1Q VID 与 Native VLAN 一致性**：执行 `tcpdump -ni <iface> -e -c 20 '(arp or icmp or icmp6) or (vlan and (arp or icmp or icmp6))'`。判据：核对入帧 `vlan <VID>` 标签是否与主机接口配置及交换机 Access/Trunk 放行列表、两端 Native VLAN 一致。
- [ ] **5. 排查交换机 MAC 漂移与 STP 拓扑变更**：执行 `bridge fdb show` 并查 ToR 交换机 MAC Flapping 与 STP TC 计数。判据：同一 MAC 不得在双口间秒级横跳，非变更窗口 STP TC 计数不得上涨。
- [ ] **6. 检查目标与网关的 ARP / NDP 状态**：执行 `ip -4 neigh show` 与 `ip -6 neigh show`。判据：正常应为 `REACHABLE`、`STALE` 或 `DELAY`；若卡在 `INCOMPLETE` 或 `FAILED`，抓包 `tcpdump -ni <iface> 'arp or icmp6'` 区分未发请求还是无应答。
- [ ] **7. 核查邻居表容量与 `gc_thresh3` 水位**：执行 `dmesg -T | grep -i overflow`，统计 `ip -4 neigh show | wc -l` 对比 `sysctl net.ipv4.neigh.default.gc_thresh3`。判据：条目超 `gc_thresh2`（512）或出现 `overflow` 日志时，立即将 IPv4/IPv6 阈值调至 `2048 / 4096 / 8192`（4096+）。
- [ ] **8. 校验多网卡与 VIP 节点的 ARP Flux 参数**：执行 `sysctl net.ipv4.conf.all.arp_ignore net.ipv4.conf.all.arp_announce`。判据：多同网段网卡或环回口绑 VIP 节点必须设 `arp_ignore=1` 且 `arp_announce=2`。
- [ ] **9. 检查 IPv6 DAD 状态与 ICMPv6 放行策略**：执行 `ip -6 addr show dev <iface>` 与 `nft list ruleset`。判据：无 `dadfailed` 冲突标志，且防火墙双向放行 ICMPv6 类型 `133–136`（NDP）与类型 `2`（PTB）。
- [ ] **10. 用 `DF=1` 二分探测双向真实路径 MTU**：执行 `ping -c 2 -W 1 -M do -s 1472 <dst>`（1500B）与 `-s 1422 <dst>`（1450B），巨型帧网段测 `-s 8972`（9000B），配合 `tracepath -n <dst>`（IPv6 用 `ping -6 -M do -s 1452`）。判据：`1472B` 挂而 `1422B` 通即存在 50B VXLAN 级封装；必须双向互测排除主机 9000B 与网关 1500B 不对称。
- [ ] **11. 核对卡死连接的协商 MSS 与异常路由缓存**：执行 `ss -tni dst <dst>` 与 `ip route get <dst>`。判据：正常应满足 `mss <= 实测PMTU - 40`；若实测仅过 1450B 但 `pmtu` 仍显示 1500，证实路径拦截了 `ICMP Type 3 Code 4`。
- [ ] **12. 落实 PLPMTUD 与网关 MSS 钳制配置**：核对主机 `sysctl net.ipv4.tcp_mtu_probing` 与隧道网关 `nft list table inet mangle`。判据：跨网主机设 `tcp_mtu_probing=1`（`tcp_base_mss=1024`），隧道网关对双向 SYN 开启 `size set rt mtu`，安全组放行 `ICMP 3/4` 与 `ICMPv6 PTB`。

## 延伸阅读

- [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：跨出子网后内核 FIB 最长前缀匹配选路，以及非对称路径触发 `rp_filter` 丢包的机制。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：14.88 Mpps 小包进入网卡后的 DMA Ring 与 `NET_RX` 软中断预算调优。
- [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：现代机房终结大二层与 STP、转向无阻塞三层 Clos 的拓扑推演。
- [NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md)：VXLAN 50B 帧头拆解、EVPN ARP 代答抑制洪泛与网卡硬件卸载。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：串行化时延与隧道 MTU 有效率的集中公式与 `tools/arith.py` 用法。

## 参考文献

[1] IEEE. IEEE Standard for Ethernet (IEEE Std 802.3-2022) (2022) [https://standards.ieee.org/ieee/802.3/10422/](https://standards.ieee.org/ieee/802.3/10422/)

[2] Jonathan Stone & Craig Partridge. When the CRC and TCP Checksum Disagree. ACM SIGCOMM (2000) [https://dl.acm.org/doi/10.1145/347059.347561](https://dl.acm.org/doi/10.1145/347059.347561)

[3] Linux Kernel Organization. Interface statistics (Documentation/networking/statistics.rst) [https://docs.kernel.org/networking/statistics.html](https://docs.kernel.org/networking/statistics.html)

[4] IEEE. IEEE Standard for Local and Metropolitan Area Networks—Bridges and Bridged Networks (IEEE Std 802.1Q-2022) (2022) [https://standards.ieee.org/ieee/802.1Q/10323/](https://standards.ieee.org/ieee/802.1Q/10323/)

[5] IEEE. IEEE Standard for Local and Metropolitan Area Networks: Media Access Control (MAC) Bridges (IEEE Std 802.1D-2004) (2004) [https://standards.ieee.org/ieee/802.1D/3387/](https://standards.ieee.org/ieee/802.1D/3387/)

[6] Petr Lapukhov, Ariff Premji & Jon Mitchell. Use of BGP for Routing in Large-Scale Data Centers. RFC 7938 (2016) [https://datatracker.ietf.org/doc/html/rfc7938](https://datatracker.ietf.org/doc/html/rfc7938)

[7] David C. Plummer. An Ethernet Address Resolution Protocol. RFC 826 (1982) [https://datatracker.ietf.org/doc/html/rfc826](https://datatracker.ietf.org/doc/html/rfc826)

[8] Stuart Cheshire. IPv4 Address Conflict Detection. RFC 5227 (2008) [https://datatracker.ietf.org/doc/html/rfc5227](https://datatracker.ietf.org/doc/html/rfc5227)

[9] Linux Kernel Organization. IP Sysctl (Documentation/networking/ip-sysctl.rst) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[10] Thomas Narten, Erik Nordmark, William Simpson & Hesham Soliman. Neighbor Discovery for IP version 6 (IPv6). RFC 4861 (2007) [https://datatracker.ietf.org/doc/html/rfc4861](https://datatracker.ietf.org/doc/html/rfc4861)

[11] Susan Thomson, Thomas Narten & Tatuya Jinmei. IPv6 Stateless Address Autoconfiguration. RFC 4862 (2007) [https://datatracker.ietf.org/doc/html/rfc4862](https://datatracker.ietf.org/doc/html/rfc4862)

[12] Jon Postel. Internet Protocol. RFC 791 (1981) [https://datatracker.ietf.org/doc/html/rfc791](https://datatracker.ietf.org/doc/html/rfc791)

[13] Steve Deering & Bob Hinden. Internet Protocol, Version 6 (IPv6) Specification. RFC 8200 (2017) [https://datatracker.ietf.org/doc/html/rfc8200](https://datatracker.ietf.org/doc/html/rfc8200)

[14] Jeffrey Mogul & Steve Deering. Path MTU Discovery. RFC 1191 (1990) [https://datatracker.ietf.org/doc/html/rfc1191](https://datatracker.ietf.org/doc/html/rfc1191)

[15] Jack McCann, Steve Deering, Jeffrey Mogul & Bob Hinden. Path MTU Discovery for IP version 6. RFC 8201 (2017) [https://datatracker.ietf.org/doc/html/rfc8201](https://datatracker.ietf.org/doc/html/rfc8201)

[16] Mallik Mahalingam et al. Virtual eXtensible Local Area Network (VXLAN): A Framework for Overlaying Virtualized Layer 2 Networks over Layer 3 Networks. RFC 7348 (2014) [https://datatracker.ietf.org/doc/html/rfc7348](https://datatracker.ietf.org/doc/html/rfc7348)

[17] Kevin Lahey. TCP Problems with Path MTU Discovery. RFC 2923 (2000) [https://datatracker.ietf.org/doc/html/rfc2923](https://datatracker.ietf.org/doc/html/rfc2923)

[18] Marek Majkowski. Path MTU discovery in practice. Cloudflare Blog (2015) [https://blog.cloudflare.com/path-mtu-discovery-in-practice/](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)

[19] Matt Mathis & John Heffner. Packetization Layer Path MTU Discovery. RFC 4821 (2007) [https://datatracker.ietf.org/doc/html/rfc4821](https://datatracker.ietf.org/doc/html/rfc4821)

[20] Gorry Fairhurst, Tom Jones, Michael Tüxen, Irene Rüngeler & Timo Völker. Packetization Layer Path MTU Discovery for Datagram Transports. RFC 8899 (2020) [https://datatracker.ietf.org/doc/html/rfc8899](https://datatracker.ietf.org/doc/html/rfc8899)

[21] Nafeez Islam (NovoCom Limited). Broadcast storms in service provider networks. APNIC Blog (2019) [https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)

---

[目录](./README.md) · 下一篇：[NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)
