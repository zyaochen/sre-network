# NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径

> **一句话**：三层转发按五步确定性流水线把包送往下一跳——策略路由规则链（`ip rule`）、FIB 最长前缀匹配（LPM）、等价多路径哈希（ECMP）、入向反向路径校验（`rp_filter`）与 `TTL` 递减；控制面管理距离仅在相同前缀内比大小，转发面永远让 `/25` 压倒 `/24`；16 路 ECMP 跑 8 条大象流碰撞概率高达 87.92%，而非对称路径保留 `rp_filter=1` 会让合法回包静默蒸发。
>
> 🎯 **这篇文档解决什么问题**：线上跨网段故障常违背直觉：配了高优先级 eBGP 专线路由，一半业务 IP 却绕去低速备份链路；双网卡主机同网段全通、跨机柜单向失联；`mtr` 显示第 3 跳丢包 45%，末跳却是 0%；16 条 25 Gbps 上联总利用率仅 30%，单条链路却被打满丢包；双栈迁移后成功率仍是 100%，新建连接 p99 延迟却凭空多出 250 ms。本篇沿内核三层收发包路径，拆解最长前缀匹配、策略路由与 VRF、ECMP 生日悖论与弹性哈希桶、非对称路径过滤及双栈选路陷阱。
>
> 使用方式：第 1 章拆解 CIDR、RIB/FIB 分离、LC-trie 与 `mtr` 假丢包判读；第 2 章讲 `ip rule` 优先级链、`fwmark` 引流与 VRF 隔离；第 3 章推导 ECMP 碰撞概率与 Linux 5.13 弹性下一跳组；第 4 章剖析非对称路由、`rp_filter` 与状态防火墙冲突；第 5 章分析双栈差异并复盘三起故障。正在排障可直接翻第 6 章的 12 条 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **控制面比管理距离（AD），转发面只认掩码长度**。BGP、OSPF 与静态路由仅在前缀与掩码完全相同时竞争进入路由信息库（RIB）；下发到转发信息库（FIB）后，硬件 TCAM 与内核 LC-trie 只执行最长前缀匹配（LPM）[[3]](https://datatracker.ietf.org/doc/html/rfc4632) [[4]](https://datatracker.ietf.org/doc/html/rfc1812)。即便管理距离更高，更细的 `/25` 在转发面仍会压倒管理距离 20 的优选 `/24`（如 2019 年路由泄露中 `/21` 明细压倒 `/20` 聚合前缀 [[18]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)）。
- **`mtr` 中间跳丢包不等于业务丢包，先看末跳是否为 0%**。路由器转发面由 ASIC 线速直通，而 `TTL` 归 0 的 ICMP `Time Exceeded` 需上送控制面 CPU 生成，常被控制面保护（CoPP）限速丢弃 [[7]](https://archive.nanog.org/meetings/nanog45/presentations/Sunday/RAS_traceroute_N45.pdf)；末跳 0% 丢包即可排除中间跳转发故障。
- **主路由表只是 32766 号规则，策略路由在它之前截胡选路**。Linux 按 `ip rule` 优先级从 `0`（`local` 表 255）向 `32766`（`main` 表 254）和 `32767`（`default` 表 253）顺序查表（见 [ip-rule(8)](https://man7.org/linux/man-pages/man8/ip-rule.8.html)）；多网卡「源进源出」与 Cilium/Istio `fwmark` 透明拦截均靠在 32766 之前插入高优规则。
- **ECMP 不等于流量均分，单路摘除会引发 93.75% 哈希重排**。16 条等价路径跑 8 条大象流碰撞概率达 87.92%，扩至 64 条仍有 36.6%；传统取模在 16 路坏 1 路时重排 $`15/16 = 93.75\%`$ 存量流，需开启四层五元组哈希并配合 Linux 5.13 弹性下一跳组（如 128 个哈希桶）将迁移流压至 6.25% [[11]](https://datatracker.ietf.org/doc/html/rfc2992) [[14]](https://docs.kernel.org/networking/nexthop-group-resilient.html)。
- **大规模网络里非对称路由是常态，`rp_filter=1` 与有状态防火墙是两个关键的问题根源**。Linux 反向路径过滤实际生效值取 `max(conf.all.rp_filter, conf.<iface>.rp_filter)` [[9]](https://docs.kernel.org/networking/ip-sysctl.html)，多网卡或 BGP 节点须显式设为松散模式 `2`（隧道/DSR 设为 `0`）[[15]](https://datatracker.ietf.org/doc/html/rfc3704)。

围绕 SRE 管网络的四个核心维度，本篇补齐跨子网转发底座：连通与寻址拆解 FIB 最长前缀匹配、`ip rule` 多表与双栈选路；容量与排队量化 ECMP 大象流极化导致局部上联打满的概率；故障域与收敛评估明细路由泄露劫持半径与下一跳摘除重排比例；可观测与护栏给出 `ip route get`、`nstat`、Paris `traceroute` / `mtr` 与前缀长度门禁判据。

数据包进入 Linux 三层栈（`ip_rcv` → `ip_route_input_noref`）依次闯过 5 步：第 1 步沿 `ip rule` 从 `0` 经自定义规则查至 `32766` 主表；第 2 步在对应路由表的 LC-trie 中按最长前缀比对掩码（`/32` 优先于 `/25` 与 `/24`）；第 3 步在多路径路由下按哈希策略做 ECMP 选定唯一 `nexthop`；第 4 步由 `fib_validate_source` 结合选出的出接口执行反向路径校验（`rp_filter = 0 / 1 / 2`）；第 5 步在转发路径将 `TTL` 减 1（归 0 回 ICMP），再查邻居表（见 [NET-01](./01-l2-l3-mtu.md)）封装发包 [[1]](https://datatracker.ietf.org/doc/html/rfc791) [[9]](https://docs.kernel.org/networking/ip-sysctl.html)。

![内核转发面按策略规则、最长前缀、哈希选路与反向校验转发](assets/02-ip-routing-ecmp/fig-01.svg)

| 章节 | 回答的线上问题 | 关键协议与内核机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · CIDR 与 LPM | 为何高优先级 eBGP `/24` 输给了低优先级 `/25`？`mtr` 中间跳丢包算故障吗？ | RFC 4632、RIB/FIB、LC-trie、CoPP | `ip route get`、`mtr -rwzbc 100` |
| 第 2 章 · 策略路由与 VRF | 多网卡主机为何回包走错口？Cilium/Istio 怎样无感劫持流量？ | `fib_rules`、`fwmark`、`l3mdev` VRF | `ip rule show`、`ip route show table` |
| 第 3 章 · ECMP 与弹性哈希 | 16 条上联为何单条跑满？摘掉 1 台网关为何断掉九成长连接？ | RFC 2992、五元组/流标签、Resilient Nexthop | `ip nexthop`、`sysctl fib_multipath` |
| 第 4 章 · 非对称与 `rp_filter` | 抓包看到 SYN 进网卡但应用收不到，包被谁吃掉了？ | RFC 3704 uRPF、`max(all,iface)`、`conntrack` | `nstat -az`、`ip route get ... iif` |
| 第 5–6 章 · 双栈差异与 Runbook | IPv6 黑洞为何表现为连接慢 250 ms？开启转发为何丢默认路由？ | RFC 8305 Happy Eyeballs、`accept_ra=2` | `ip -6 route get`、`pwru`、`tcpdump` |

## 第 1 章 · CIDR、RIB/FIB 分离与最长前缀匹配：转发面按最长前缀匹配，掩码长度优于管理距离

任何三层路由排障的第一条原则，是把控制面怎样选出路由和转发面怎样匹配数据包分开处理：前者看协议可信度与开销，后者只看前缀掩码谁更长。

### 1.1 CIDR 无类编址算术与公有云子网保留地址

RFC 4632 定义的无类域间路由（CIDR）用可变长前缀 `/p` 切分 32 位 IPv4（及 128 位 IPv6）地址空间，兼顾小网段分配与边界超网聚合 [[3]](https://datatracker.ietf.org/doc/html/rfc4632)。IPv4 前缀 `/p` 共含 $`2^{32-p}`$ 个地址：物理网络扣除网络号与广播号 2 个保留位（点对点链路可按 RFC 3021 用 `/31`）；公有云 VPC 子网通常保留 4 到 5 个地址（网络号、VPC 网关、云 DNS/元数据与广播号）。用 `tools/arith.py`（见 [NET-22](./22-network-arithmetic.md)）复算：

```bash
$ python3 tools/arith.py cidr 24 2
total 256 IPs, usable 254 (reserved 2)
$ python3 tools/arith.py cidr 24 4
total 256 IPs, usable 252 (reserved 4)
$ python3 tools/arith.py cidr 25 2
total 128 IPs, usable 126 (reserved 2)
```

把 `/24`（256 个 IP）对半劈成两个 `/25`，前半段 `x.x.x.0/25` 覆盖 `0–127` 共 128 个 IP，后半段 `x.x.x.128/25` 覆盖 `128–255` 共 128 个 IP。IPv6 地址架构（RFC 4291）规定普通子网接口标识采用 64 位（即 `/64` 子网），路由器间点对点互联推荐 `/127`（RFC 6164）以防 NDP 邻居扫描耗尽攻击。

### 1.2 控制面 RIB 与转发面 FIB：为什么 `/25` 永远赢过 AD 更优的 `/24`

路由器与运行 FRRouting / BIRD 的 Linux 主机严格分离路由信息库（RIB，控制面）与转发信息库（FIB，数据面） [[4]](https://datatracker.ietf.org/doc/html/rfc1812)：

1. **相同前缀在控制面比管理距离（AD）**：当 eBGP、OSPF、iBGP 同时通告完全相同的 `10.20.0.0/24` 时，控制面先比 AD（以 Cisco / FRRouting 默认值为例：直连 `0`、静态 `1`、eBGP `20`、OSPF `110`、iBGP `200`；不同厂商取值不同，Linux 内核路由表对应按 `metric` 排序），同协议再比内部开销（`Local_Pref`、`AS_PATH`、`Cost`），胜出者写入 RIB 与 FIB。
2. **不同掩码并存进 FIB**：若远端误泄露 `10.20.0.0/25`（AD 200），它与 `10.20.0.0/24` 前缀不同不发生竞争，RIB 同时保留 AD 20 的 `/24`（淘汰 OSPF AD 110）与 AD 200 的 `/25`，一并下发 FIB。
3. **转发面只认最长前缀匹配（LPM）**：查目的 `10.20.0.66` 时，25 位掩码胜过 24 位，前半段 128 个 IP 被劫持至绕行或黑洞路径，仅后半段 `10.20.0.128/25` 仍命中预期高速专线 [[3]](https://datatracker.ietf.org/doc/html/rfc4632) [[4]](https://datatracker.ietf.org/doc/html/rfc1812)。

![更具体的 /25 前缀在转发面永远压倒管理距离更优的 /24](assets/02-ip-routing-ecmp/fig-02.svg)

肉眼扫 `ip route show` 极易漏看明细路由，排障时直接让内核模拟选路：

```bash
$ ip route show | grep '10.20.0.'
10.20.0.0/24 via 172.16.1.1 dev eth0 proto bgp metric 20
10.20.0.0/25 via 172.16.9.9 dev eth1 proto bgp metric 200
$ ip route get 10.20.0.66
10.20.0.66 via 172.16.9.9 dev eth1 src 172.16.9.22 uid 0
$ ip route get 10.20.0.130
10.20.0.130 via 172.16.1.1 dev eth0 src 172.16.1.22 uid 0
```

`ip route get` 清晰暴露 `10.20.0.66` 命中 `/25` 走 `172.16.9.9`，无视十倍 `metric` 差距。同理，`/32`（IPv6 `/128`）拥有绝对最高转发优先级，支撑了 Anycast VIP、黑洞封禁（RTBH）与单 Pod 路由（见 [NET-14](./14-container-cni.md)）。

### 1.3 Linux LC-trie 与交换机硬件 TCAM 容量边界

Linux IPv4 在 2.6.39 移除旧 `fib_hash`、统一采用路径压缩与层压缩字典树（LC-trie，`fib_trie`） [[5]](https://doi.org/10.1109/49.772439) [[6]](https://docs.kernel.org/networking/fib_trie.html)，并于 3.6 移除 IPv4 路由缓存（IPv6 路由表在 `net/ipv6/ip6_fib.c` 中仍采用基数树而非 LC-trie）：LC-trie 折叠单分支前缀并压缩多比特数组 `tnode`，结合 RCU 无锁读支撑大规模 IPv4 路由表（如数十万至百万级 DFZ 路由）高效查找，实际树深与节点统计可在 `/proc/net/fib_triestat` 查看。

而物理交换机 ASIC 依赖高成本 TCAM 或片上 ALPM 单周期查表，浅缓冲 ToR 硬件 LPM 容量常仅 32K–128K 条（IPv6 128 位前缀约占 2–4 倍资源）。一旦误灌全球 BGP 全表或十万级 `/32` 明细路由造成硬件 FIB 溢出，新路由退回慢速 CPU 软转发，会瞬间打爆交换机控制面（前缀聚合设计见 [NET-07](./07-dc-bgp-bfd.md)）。

### 1.4 `TTL` 递减、Paris Traceroute 与 `mtr` 中间跳「假丢包」判读

IPv4 报头设 8 bit `TTL`（Linux 默认 `64`）[[1]](https://datatracker.ietf.org/doc/html/rfc791)，IPv6 称 `Hop Limit`（并取消三层首部校验和加速转发）[[2]](https://datatracker.ietf.org/doc/html/rfc8200)。每跳将 `TTL` 减 1，归 `0` 时丢包并回送 ICMP Type 11 Code 0（Time Exceeded） [[4]](https://datatracker.ietf.org/doc/html/rfc1812)。使用 `traceroute` / `mtr` 排障须避开两大陷阱：

1. **端口递增导致 ECMP 路径乱跳**：传统 UDP `traceroute` 逐包递增目的端口，使相邻 `TTL` 探测落入不同 ECMP 分支画出假环路；Paris Traceroute 保持五元组恒定以锁定单条流路径 [[8]](https://dl.acm.org/doi/10.1145/1177080.1177100)（或用 `traceroute -T -p 443`）。
2. **控制面 CoPP 限速被误判为转发丢包**：Steenbergen 在 NANOG 45 指出，核心路由器硬件转发与 CPU 生成 ICMP 超时报文完全隔离，控制面保护（CoPP）会限速丢弃超额超时回包 [[7]](https://archive.nanog.org/meetings/nanog45/presentations/Sunday/RAS_traceroute_N45.pdf)。

看一组发送 100 个探测包的 `mtr -rwzbc 100` 输出：

```bash
$ mtr -rwzbc 100 198.51.100.88
HOST: app-node-07               Loss%   Snt   Last   Avg  Best  Wrst StDev
  1. AS65001 10.10.1.1           0.0%   100    0.3   0.3   0.2   0.8   0.1
  2. AS65001 10.10.250.2         0.0%   100    0.6   0.6   0.5   1.2   0.1
  3. AS65000 172.20.0.1         45.0%   100    4.8   5.1   4.6   9.4   0.9
  4. AS65002 10.30.250.6         0.0%   100   12.1  12.2  11.9  13.0   0.2
  5. AS65002 198.51.100.88       0.0%   100   12.4  12.4  12.2  13.1   0.2
```

第 1 跳 ToR 接入网关、第 2 跳 Spine 交换机、第 4 跳对端汇聚交换机与第 5 跳目标业务主机均为 `0%`，唯独第 3 跳骨干核心路由器显示 45% 丢包。后两跳 100 个包全部穿过第 3 跳无损往返，证明第 3 跳端到端 `0%` 真实丢包，45% 纯属 CoPP 限速；唯有从某跳起一路延续至末跳的丢包，才是真实链路故障 [[7]](https://archive.nanog.org/meetings/nanog45/presentations/Sunday/RAS_traceroute_N45.pdf)。

![中间跳 45% 丢包而末跳 0%，根因是控制面限速](assets/02-ip-routing-ecmp/fig-03.svg)

## 第 2 章 · 策略路由与 VRF：超越目的 IP 的多表选路

经典 IP 路由只看数据包的目的地址（Destination-Based Forwarding）；但在双网卡主机、多线接入网关、透明服务网格与多租户宿主机上，「同一个目的 IP 必须根据源地址、入接口或包标记走不同出口」是刚性需求，这就需要内核 `fib_rules` 策略路由（PBR）与虚拟路由转发（VRF）机制 [[10]](https://docs.kernel.org/networking/vrf.html)。

### 2.1 Linux `fib_rules` 优先级链与多网卡「源进源出」

Linux 支持 $`2^{32}`$ 张路由表（别名见 `/etc/iproute2/rt_tables`，手册见 `ip-rule(8)`），默认 `ip route` 只操作 `254` 号 `main` 表，而查表顺序由 `ip rule` 优先级链决定：

- **`0 · local`（表 255）**：默认最高优（现代内核技术上允许删除或调低优先级以配合 VRF/PBR，但误删会中断本机收包），存本机 IP 直达、广播与环回路由。
- **`32766 · main`（表 254）**：默认主表，存普通子网与默认网关（如 `eth0` 的 `0.0.0.0/0`）。
- **`32767 · default`（表 253）**：主表未命中时的兜底路由表。

双网卡服务器挂载业务口 `eth0`（`10.10.1.20/24`）与弹性网卡 `eth1`（`198.51.100.10/24`，网关 `198.51.100.1`）时，若仅主表有默认路由，从 `eth1` 入站的请求回包查 `32766` 主表会误走 `eth0` 被上游反欺骗丢弃。应在 `32766` 前插入 `100` 号源地址规则引向表 `100`：

```bash
$ ip route add 198.51.100.0/24 dev eth1 src 198.51.100.10 table 100
$ ip route add default via 198.51.100.1 dev eth1 table 100
$ ip rule add pref 100 from 198.51.100.10/32 lookup 100
$ ip rule show
0:      from all lookup local
100:    from 198.51.100.10 lookup 100
200:    from all fwmark 0x200/0xf00 lookup 200
32766:  from all lookup main
32767:  from all lookup default
$ ip route get 203.0.113.55 from 198.51.100.10
203.0.113.55 from 198.51.100.10 via 198.51.100.1 dev eth1 table 100 uid 0
```

注意：若表 `100` 未命中目的 IP，内核会继续向下滑落查 `32766` 号 `main` 表，故自定义表必须补齐直连网段与默认路由（若需禁滑落可追加 `unreachable default`）。

![策略路由按优先级顺序查表，先于 32766 号主表命中](assets/02-ip-routing-ecmp/fig-04.svg)

### 2.2 `fwmark` 透明引流：Cilium 与服务网格如何无感接管数据包

云原生网络高频依赖匹配内核内存字段 `sk_buff->mark` 的 `fwmark` 规则（不改动线上 IP 头）。以 Cilium L7 代理或 Istio TPROXY 透明拦截为例（见 [NET-15](./15-k8s-service-ebpf.md)、[NET-16](./16-gateway-service-mesh.md)）：eBPF 或 `mangle` 钩子给目标包打上标记 `0x200/0xf00`；路由查找命中优先级 `200` 规则查表 `200`；表 `200` 内的 `local default dev lo scope host` 将任意目的 IP 视作本机流量送入环回口，交由开启 `IP_TRANSPARENT` 的本地 Envoy 无损接管。排查宿主机流量被神秘劫持时，先敲 `ip rule show` 再逐张查自定义表。

### 2.3 Linux VRF：在单台宿主机内切分零串扰的三层路由域

当网关、SONiC 白盒交换机或裸金属节点同时承载管理网、存储网与重叠租户地址（如多个 `10.0.0.0/8`）时，Linux 4.3+ 提供基于 `l3mdev` 的原生 VRF [[10]](https://docs.kernel.org/networking/vrf.html)，无需像 Netns 那样隔离全部进程视图（见 [NET-14](./14-container-cni.md)）：

```bash
$ ip link add vrf-mgmt type vrf table 1001 && ip link set dev vrf-mgmt up
$ ip link set dev eth1 master vrf-mgmt
$ ip route add default via 192.0.2.1 dev eth1 vrf vrf-mgmt
$ sysctl -w net.ipv4.tcp_l3mdev_accept=1
$ ip vrf exec vrf-mgmt ping -c 2 192.0.2.1
```

绑定后内核在优先级 `1000` 插入 `l3mdev-table` 规则，`eth1` 收发包严格闭环在表 `1001`，防止业务路由变更误断带外 SSH 通道 [[10]](https://docs.kernel.org/networking/vrf.html)。

## 第 3 章 · ECMP 等价多路径：生日悖论极化、五元组散列与弹性哈希桶

单根物理链路速率总有上限，现代 Spine-Leaf 数据中心与骨干网全面依赖 ECMP（Equal-Cost Multi-Path，等价多路径路由）：在 FIB 同一个前缀下并列挂载 $`m`$ 个开销相等的下一跳（如 16 台或 64 台 Spine 交换机），把总带宽横向扩展 $`m`$ 倍 [[11]](https://datatracker.ietf.org/doc/html/rfc2992) [[12]](https://datatracker.ietf.org/doc/html/rfc2991)。但生产排障最经典的误区，就是想当然地以为「16 条 25 Gbps 上联等于一根无阻塞的 400 Gbps 大水管」。

### 3.1 为什么不能逐包轮询？大象流碰撞的生日悖论算术

RFC 2991 解释了为何标准以太网不做逐包轮询（Per-Packet Round-Robin）：不同路径时延差会造成同一 TCP 流严重乱序，连续 3 个 DupACK 即误触发快速重传与拥塞窗口腰斩（见 [NET-03](./03-tcp-congestion.md)）[[12]](https://datatracker.ietf.org/doc/html/rfc2991)（AI 集群需靠网卡乱序重排硬件才可启用逐包喷洒，见 [NET-20](./20-gpu-fabric-sre.md)）。

标准 ECMP 遂采用逐流哈希（Per-Flow Hashing）。小的鼠流、即大量小流量能借大数定律摊平，但少量打满单口的大象流（存储迁移、备份、AI 通信）在均匀随机哈希下受生日悖论支配。$`m`$ 条等价路径并发跑 $`k`$ 条大象流时，至少两条撞进同一链路的概率为：

$$P_{\text{collision}}(m, k) = 1 - \prod_{i=0}^{k-1} \frac{m - i}{m}$$

调用 `tools/arith.py ecmp` 复算 16 条等价路径与扩容 4 倍后的 64 条等价路径：

```bash
$ python3 tools/arith.py ecmp 16 8
P(at least one ECMP collision) = 87.92%
$ python3 tools/arith.py ecmp 64 8
P(at least one ECMP collision) = 36.60%
$ python3 tools/arith.py ecmp 64 16
P(at least one ECMP collision) = 87.10%
```

| 并发大象流数 $`k`$ | 2 | 4 | 6 | 8 | 12 | 16 |
|---|---|---|---|---|---|---|
| 16 条等价路径 | 6.25% | 33.35% | 65.63% | 87.92% | 99.69% | 99.9999% |
| 64 条等价路径 | 1.56% | 9.11% | 21.45% | 36.6% | 66.69% | 87.1% |

16 路 ECMP 仅半载（$`k=8`$ 条大象流）碰撞率已高达 87.92%；即便路径翻 4 倍至 64 路，8 条流仍有 36.6% 碰撞率，16 条流更达 87.1%。监控 ECMP 不能只看总带宽均值，要采集成员口偏斜度（Max/Avg Skew）。

![16 条等价路径跑 8 条大象流时，哈希碰撞概率高达 87.92%](assets/02-ip-routing-ecmp/fig-05.svg)

### 3.2 Linux 多路径哈希策略、IPv6 流标签与级联哈希极化

Linux 通过 `net.ipv4.fib_multipath_hash_policy`（4.12+）与 `net.ipv6.fib_multipath_hash_policy`（4.17+）控制散列粒度 [[9]](https://docs.kernel.org/networking/ip-sysctl.html)：

- **策略 `0`（三层，Linux 主线默认）**：IPv4 仅算源 / 目的 IP，同主机对多连接会挤占 1 条路；IPv6 策略 `0` 已包含源 / 目的 IP 与 20 bit 流标签（本机 IPv6 TCP 按套接字 `txhash` 选路）。
- **策略 `1`（四层五元组，生产推荐）**：按标准五元组散列，将同主机对的 IPv4/IPv6 多连接打散到多条等价路径。
- **策略 `2`（Linux 5.3+）/ 策略 `3`（Linux 5.14+）**：策略 `2` 支持在存在内层三层头时按内层三层散列；策略 `3` 配合 `fib_multipath_hash_fields` 支持自定义散列字段掩码。

IPv6 报头原生带有 20 bit 流标签（Flow Label，RFC 6437） [[13]](https://datatracker.ietf.org/doc/html/rfc6437)，Linux 默认 `net.ipv6.auto_flowlabels = 1` 按五元组自动填充随机标签，即便 IPsec 加密隐藏端口也能无损散列。多级 Clos 交换机还须错开各层 Hash Seed 防止级联极化（见 [NET-07](./07-dc-bgp-bfd.md)）。

### 3.3 下一跳摘除震荡与 Linux 5.13 弹性下一跳组（Resilient Nexthop）

传统 ECMP 用简单取模 $`H \bmod N`$ 选路 [[11]](https://datatracker.ietf.org/doc/html/rfc2992)。若上游挂载 16 台有状态 Anycast L4 节点，摘除 1 台使 $`N`$ 由 16 变 15 时，高达 $`15/16 = 93.75\%`$ 的存量连接会瞬间重排到陌生节点触发 TCP `RST`（这也是 Google Maglev 发明一致性哈希表的根因 [[16]](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud)）。

Linux 5.13+ 引入 `ip nexthop` 弹性下一跳组（Resilient Next-hop Group） [[14]](https://docs.kernel.org/networking/nexthop-group-resilient.html)，通过固定数量的哈希桶（本例设为 `128` 个，内核允许任意非零 16 位桶数）解耦哈希值与下一跳：

```bash
$ sysctl -w net.ipv4.fib_multipath_hash_policy=1 net.ipv6.fib_multipath_hash_policy=1
$ ip nexthop add id 1 via 10.0.1.1 dev eth0
# ... 依次注册 id 2..16 ...
$ ip nexthop add id 100 group 1/2/3/4/5/6/7/8/9/10/11/12/13/14/15/16 \
    type resilient buckets 128 idle_timer 120 unbalanced_timer 0
$ ip route replace 203.0.113.100/32 nhid 100
```

128 个哈希桶初始每路分 8 个；16 路坏 1 路时其余 120 个桶纹丝不动，仅故障路的 8 个桶（$`8/128 = 6.25\%`$）平滑迁移；节点恢复后仅趁 `idle_timer` 空闲期迁回，做到长连接零中断 [[14]](https://docs.kernel.org/networking/nexthop-group-resilient.html)。

![弹性下一跳组把 16 路单点摘除的流迁移比例压到 6.25%](assets/02-ip-routing-ecmp/fig-06.svg)

## 第 4 章 · 非对称路由与反向路径过滤：单通黑洞的幕后推手

在单网关办公网里，数据包从哪根网线出去就从哪根网线回来；一旦踏入多机房骨干、多网卡服务器或 Anycast 架构，「去程走路径 A、回程走路径 B」的非对称路由（Asymmetric Routing）立刻从异常变成日常。IP 协议本身是无状态的，完全允许来回路径不一致，制造单通黑洞的是主机与中间盒上的状态假设。

### 4.1 为什么大规模生产网络里非对称路由不可避免？

四类标准工程架构天然产生非对称路径：

1. **ECMP 双向独立哈希**：正向五元组 `{SrcIP, DstIP, SrcPort, DstPort}` 在去程 ToR 上算出的下一跳 Spine-1，与反向五元组 `{DstIP, SrcIP, DstPort, SrcPort}` 在对端 ToR 上算出的 Spine-5 互不耦合，来回几乎总走不同 Spine 交换机。
2. **自治系统间热土豆路由（Hot-Potato Routing）**：跨地域互联时，发送方网络倾向于在距离自己最近的互联点（PoP）尽早把包交给对端网络，回包时对端同样就近甩出，使跨城往返走成两条不重合的半环（详见 [NET-11](./11-internet-bgp-anycast.md)）。
3. **直接服务返回（DSR / Direct Server Return）四层负载均衡**：客户端请求经 VIP 打入四层负载均衡器，LB 仅改写二层 MAC（或套一层 IPIP/GUE 隧道）转给后端 Real Server；后端直接以自身公网出口绕过 LB 把大响应包回传给客户端，入向走隧道/私有网段口、出向走默认网关口。
4. **多宿主服务器未配齐策略路由或处于 BGP 过渡态**：主机双上联分别接入两台不同汇聚设备，上游按网段分流从 `eth1` 送包进来，本机默认路由却指向 `eth0`。

### 4.2 RFC 3704 uRPF 与 Linux `rp_filter` 的 `max(all, iface)` 大坑

RFC 3704（BCP 84）定义了防源地址伪造的单播反向路径转发（uRPF），Linux 在 `fib_validate_source()` 提供三档 `rp_filter` [[9]](https://docs.kernel.org/networking/ip-sysctl.html) [[15]](https://datatracker.ietf.org/doc/html/rfc3704)：

- **`1` · 严格模式（Strict，主流发行版常见默认）**：将源 IP 当目的 IP 反向查表，最佳出接口必须等于入接口，否则静默丢弃并累加 SNMP 计数 `IpExtIPReversePathFilter`。
- **`2` · 松散模式（Loose，多宿主与 BGP 节点推荐基线）**：源 IP 在任意路由表可达即放行 [[15]](https://datatracker.ietf.org/doc/html/rfc3704)。
- **`0` · 完全关闭（Disabled）**：不校验源地址可达性，用于 DSR 后端与复杂容器 Overlay。

![非对称路由主机开启严格模式 rp_filter 会静默丢弃入包](assets/02-ip-routing-ecmp/fig-07.svg)

要避开内核`max()` 求值的陷阱 [[9]](https://docs.kernel.org/networking/ip-sysctl.html)：

$$\text{effective\_rp\_filter}(\text{iface}) = \max\bigl(\texttt{net.ipv4.conf.all.rp\_filter},\ \texttt{net.ipv4.conf.}\langle\text{iface}\rangle\texttt{.rp\_filter}\bigr)$$

若 `conf.all.rp_filter=1`，单改 `conf.eth1.rp_filter=0` 得到 `max(1, 0) = 1` 依然是严格模式。要关闭某口须同时把 `all` 降为 `0`；跑松散模式 `2` 则将 `all`、`default` 与接口统一设为 `2`：

```bash
$ nstat -az IpExtIPReversePathFilter IpExtInNoRoutes
IpExtInNoRoutes                 0                  0.0
IpExtIPReversePathFilter        18492              0.0
$ ip route get 198.51.100.10 from 10.99.0.5 iif eth1
RTNETLINK answers: Invalid cross-device link
$ sysctl -w net.ipv4.conf.all.rp_filter=2 net.ipv4.conf.eth1.rp_filter=2
```

只要 `ip route get <本机IP> from <远端源IP> iif <入接口>` 返回 `Invalid cross-device link`，即坐实被 `rp_filter` 拦截（`rp_filter=1` 下出接口不匹配，或 `rp_filter=2` 下源地址在所有路由表中不可达）。

### 4.3 有状态防火墙、`conntrack` 半边连接与 ICMP Redirect 安全基线

非对称路径的第二道关卡是有状态防火墙与 `nf_conntrack`（见 [NET-05](./05-linux-netstack.md)）：正向 `SYN` 走 FW-A、反向 `SYN-ACK` 走未同步状态的 FW-B 时，FW-B 因查无前置状态将其判为 `INVALID` 丢弃；即便保持 Linux 默认的 `nf_conntrack_tcp_loose=1`（允许中途接管已建立连接并在接管时置 `IP_CT_TCP_FLAG_BE_LIBERAL` 以放宽窗口校验），首包为 `SYN-ACK`（`NONE` 态）或仅见 `SYN` 却未见 `SYN-ACK` 后到来的 `ACK`（`SYN_SENT` 态）仍会被状态机判为 `INVALID`。故 ECMP 路由层不能串接无状态同步防火墙。同时生产基线应关闭易被中间人利用的 ICMP Redirect（Type 5）[[4]](https://datatracker.ietf.org/doc/html/rfc1812)：

```bash
$ sysctl -w net.ipv4.conf.all.accept_redirects=0 net.ipv4.conf.all.send_redirects=0
$ sysctl -w net.ipv6.conf.all.accept_redirects=0
```

## 第 5 章 · IPv4/IPv6 双栈路由差异与线上故障复盘

把 IPv4 的排障肌肉记忆原封不动搬到 IPv6 双栈环境，会在链路本地下一跳、内核转发开关副作用以及客户端双栈回退机制上连栽跟头。

### 5.1 IPv6 选路三大差异与 Happy Eyeballs 掩盖的 250 ms 隐性退化

IPv6 选路有三处高频差异：一是 OSPFv3、RA 与无编号 BGP（RFC 8950 支持用 IPv6 下一跳承载 IPv4 前缀 [[19]](https://datatracker.ietf.org/doc/html/rfc8950)，见 [NET-07](./07-dc-bgp-bfd.md)）普遍以链路本地地址 `fe80::/10` 作下一跳，操作路由必须显式指定 `dev <iface>`；二是开启 `net.ipv6.conf.all.forwarding=1`（如装 Docker/K8s）会令默认 `accept_ra=1` 失效，1800 秒老化后丢掉默认路由，必须设物理口 `accept_ra=2` [[9]](https://docs.kernel.org/networking/ip-sysctl.html)；三是 IPv6 无 `rp_filter` sysctl，反向校验改由 `nftables` 的 `fib saddr . iif oif missing drop` 实现。

当 IPv6 路径出现黑洞时，浏览器、`curl` 与 Go 标准库等客户端实现的 Happy Eyeballs 双栈回退机制会掩盖故障：按 RFC 8305（Happy Eyeballs v2）推荐默认值 [[17]](https://datatracker.ietf.org/doc/html/rfc8305)，名字解析并行查 `AAAA` 与 `A`，先收到 `A` 时多等 50 ms 等 `AAAA`；`t=0 ms` 优先发 IPv6 `SYN` 落入黑洞；本地等待 250 ms 连接尝试定时器到期后于 `t=250 ms` 发起 IPv4 `SYN`，经 `15 ms` RTT 在 `t=265 ms` 收到 `SYN-ACK`（各实现默认回退时延略有差异，如 `libcurl` 默认 200 ms，Go `net.Dialer` 按 RFC 6555 默认 `FallbackDelay` 为 300 ms）。应用层成功率仍是 100%，但每次新建连接凭空多出 250 ms 延迟，故必须分设 `curl -6` 与 `curl -4` 独立拨测。

![Happy Eyeballs 用 250 ms 兜底掩盖了 IPv6 路由黑洞](assets/02-ip-routing-ecmp/fig-08.svg)

### 5.2 【公开事故】故障复盘一：2019 年更细前缀路由泄露劫持全球大面积互联网流量

2019 年 6 月 24 日 10:30 UTC 起，Cloudflare 全球流量最严重时下跌约 15%，持续近两小时（流量图约 12:30 UTC 恢复）[[18]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)。根因是美国宾夕法尼亚一家 ISP（DQE Communications，AS33154）在本地使用 Noction BGP 优化器将收到的前缀拆分出更细路由（如将 Cloudflare 的 `104.20.0.0/20` 拆成 `104.20.0.0/21` 与 `104.20.8.0/21`），并将其通告给了客户 Allegheny Technologies（AS396531）；该客户又将这些更细路由传给另一家上游转接商 Verizon（AS701），Verizon 未做过滤便向全球互联网广播。全球骨干路由器 FIB 按最长前缀匹配让更细路由压倒 Cloudflare 的 `/20` 聚合前缀，大量流量涌入容量不足的链路造成中断。护栏：边界严格拒收超长前缀（公网拒长于 `/24` IPv4 与 `/48` IPv6）、强制 RPKI `INVALID` 丢弃并配 `max-prefix` 熔断（见 [NET-11](./11-internet-bgp-anycast.md) 与 [SRE-RunBook 第 13 章](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)）。

### 5.3 【示意】故障复盘二：主机新增第二块网卡触发 `max(all, iface)` 半壁机房单通

某存储节点新增 `eth1`（`10.40.8.0/24`）并配置 `conf.eth1.rp_filter=0`，切流后同子网互访正常，跨机柜 `10.40.9.15` 访问 `eth1` 全挂，`tcpdump` 见 `SYN` 但进程无响应。排查见 `nstat` 中 `IpExtIPReversePathFilter` 上涨，`ip route get 10.40.8.21 from 10.40.9.15 iif eth1` 报 `Invalid cross-device link`：镜像默认 `conf.all.rp_filter=1`，`max(1, 0)=1` 仍为严格模式，跨机柜源反向查主表走 `eth0 != eth1` 被丢弃。将 `all` 与各口统一设为 `2` 并补齐源地址策略路由后恢复。

### 5.4 【示意】故障复盘三：宿主机开启转发 30 分钟后引发全站 +250 ms 延迟毛刺

双栈接入节点安装容器组件开启 `net.ipv6.conf.all.forwarding=1`，30 分钟（`1800s` RA 路由寿命到期）后接口 p99 延迟从 `15 ms` 齐刷刷涨至 `265 ms`，5xx 仍为 `0%`。查 `ip -6 route show default` 为空，节点每次外呼均空等 Happy Eyeballs `250 ms` 才回退 IPv4。持久化 `net.ipv6.conf.eth0.accept_ra=2` 并重拉 RA 后当即回落至 `15 ms`。

## 第 6 章 · Runbook：IP 选路异常、ECMP 极化与非对称丢包排障清单

遇到跨网段不通、抓包可见但进程不收包、单条上联打满或双栈建连固定慢 250 ms，不能盲目改默认网关，按以下决策树与 12 项核查清单在 5 分钟内锁定根因：

![三层排障先查内核选路与丢包计数，再分段隔离链路](assets/02-ip-routing-ecmp/fig-09.svg)

- [ ] **1. 用内核模拟真实出向选路（防明细前缀劫持）**：执行 `ip route get <dst_ip>`（带源地址测 `ip route get <dst_ip> from <src_ip>`；IPv6 加 `-6`）。判据：核对返回的 `via <nexthop> dev <iface> table <id>` 是否符合预期；若意外走偏，用 `ip route show to match <dst_ip>` 揪出掩码更长的 `/25` 或 `/32` 泄露路由。
- [ ] **2. 核查策略路由优先级链与自定义路由表**：执行 `ip rule show` 与 `ip -6 rule show`，对排在 `32766`（`main` 表 254）之前的每条规则执行 `ip route show table <id>`。判据：多网卡「源进源出」表内必须同时具备直连子网路由与默认网关；排查 `fwmark`（如 `0x200/0xf00`）是否将流量误引流至本地环回代理。
- [ ] **3. 确认进程或网卡是否处于独立 VRF 路由域**：执行 `ip vrf show` 与 `ip link show dev <iface>` 检查是否存在 `master <vrf-name>`。判据：归属 VRF 的网卡不在 `main` 表选路，必须用 `ip route show vrf <vrf-name>` 查看路由，并确认全局守护进程已开启 `net.ipv4.tcp_l3mdev_accept=1`。
- [ ] **4. 排查 `rp_filter` 入向反向路径静默丢包**：间隔 5 秒跑两次 `nstat -az IpExtIPReversePathFilter IpExtInNoRoutes`，并用 `ip route get <local_dst> from <remote_src> iif <in_iface>` 复现。判据：`IpExtIPReversePathFilter` 增量必为 `0` 且 `ip route get ... iif` 不得报 `Invalid cross-device link`；核对 `max(conf.all.rp_filter, conf.<iface>.rp_filter)`，多宿主/ECMP/BGP 主机统一设为 `2`（DSR 与复杂隧道设为 `0`）。
- [ ] **5. 排查非对称路径下的有状态防火墙与 `conntrack` 拦截**：执行 `conntrack -S` 观察 `invalid` 与 `drop` 计数，检查 `nft list ruleset` 中 `ct state invalid drop` 规则命中量。判据：若抓包仅见单向 `SYN-ACK` 或数据大包且 `invalid` 持续上涨，证实来回路径跨过了不同状态域，需消除路径不对称或将状态防火墙下沉至主机端。
- [ ] **6. 用固定五元组的 `mtr` 区分控制面限速与真实转发丢包**：执行 `mtr -rwzbc 100 -T -P <port> <dst_ip>`（或安装 `paris-traceroute` 保持五元组恒定）。判据：若中间某跳显示 45% 甚至更高丢包而末跳为 `0.0%`，判定为路由器 CoPP 控制面限速，严禁误报骨干故障；唯有从第 $`k`$ 跳起一路延续至末跳的丢包才属真实链路或拥塞故障。
- [ ] **7. 校验 Linux 主机 ECMP 四层哈希策略与 IPv6 流标签**：执行 `sysctl net.ipv4.fib_multipath_hash_policy net.ipv6.fib_multipath_hash_policy net.ipv6.auto_flowlabels`。判据：生产环境前两项必须为 `1`（四层五元组哈希，避免同源目多连接挤死 1 条路），`auto_flowlabels` 保持为 `1`。
- [ ] **8. 监控 ECMP 成员链路偏斜度（防大象流生日悖论碰撞）**：采集主机多队列/Bond 或 ToR 上联全部 $`m`$ 条等价路径的秒级带宽利用率，计算 `Max_Util / Avg_Util`。判据：16 路 ECMP 并发 8 条大象流碰撞率达 `87.92%`；当平均水位 < 50% 而单口已触及 90%+ 伴随丢包时，拆分单流为多五元组子流或排查级联交换机 Hash Seed 极化。
- [ ] **9. 评估有状态负载均衡上游的弹性下一跳组（Resilient Nexthop）**：在 Linux 5.13+ 软路由或白盒网关执行 `ip nexthop show` 检查 Anycast VIP 路由。判据：挂载有状态 L4 后端时应启用 `type resilient buckets 128`（或更多哈希桶），确保 16 路摘除 1 路时流迁移比例锁在 `6.25%` 而非传统取模的 `93.75%`。
- [ ] **10. 检查双栈节点 IPv6 默认路由与 `accept_ra=2` 配置**：执行 `ip -6 route show default` 与 `sysctl net.ipv6.conf.all.forwarding net.ipv6.conf.<iface>.accept_ra`。判据：但凡 `forwarding=1`（如运行 Docker / Kubernetes）且依赖上游 RA 获取默认网关的机器，物理口必须设 `accept_ra=2`（注意必须设在具体接口 `conf.<iface>` 上才生效）。
- [ ] **11. 独立拨测 IPv6 与 IPv4 排除 Happy Eyeballs 250 ms 掩盖**：分别执行 `curl -6 -o /dev/null -s -w 'v6_connect: %{time_connect}\n' https://<domain>` 与 `curl -4 ...` 对比建连耗时。判据：若 `-6` 超时失败而默认双栈请求建连耗时恰好比 `-4` 多出约 `200 ms`（`libcurl` 默认 Happy Eyeballs 延迟，其他客户端通常在 200–300 ms），坐实 IPv6 路径存在路由或 PMTUD 黑洞。
- [ ] **12. 审计边界路由前缀长度门禁与 ICMP Redirect 安全基线**：核对主机 `sysctl net.ipv4.conf.all.{accept,send}_redirects` 为 `0`，并在 BGP 边界路由器检查入向 `prefix-list`、`max-prefix` 与 RPKI 校验策略。判据：严禁未过滤接收下游更细子网（公网拒收长于 `/24` 的 IPv4 与长于 `/48` 的 IPv6），监控交换机硬件 LPM/TCAM 利用率留足 20% 以上水位。

## 延伸阅读

- 📎 [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：FIB 选定下一跳 IP 之后，邻居表怎样解析目的 MAC 以及路径 MTU 黑洞怎样卡死大包。
- 📎 [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：16 路与 64 路 ECMP 背后的两层/三层 Clos 无阻塞拓扑算术。
- 📎 [NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)：机房内 eBGP 选路、RFC 8950 无编号互联、跨层 Hash Seed 去极化与 BFD 毫秒级摘流。
- 📎 [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：全球 DFZ 路由泄露防御、RPKI 起源验证与 Anycast 流量工程。
- 📎 [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md) 与 [SRE-RunBook · 流量调度与故障切换](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)：宿主机策略路由在 CNI 中的落地，以及多活切流护栏实践。

## 参考文献

[1] Jon Postel. Internet Protocol. RFC 791 (1981) [https://datatracker.ietf.org/doc/html/rfc791](https://datatracker.ietf.org/doc/html/rfc791)

[2] Steve Deering & Bob Hinden. Internet Protocol, Version 6 (IPv6) Specification. RFC 8200 (2017) [https://datatracker.ietf.org/doc/html/rfc8200](https://datatracker.ietf.org/doc/html/rfc8200)

[3] Vince Fuller & Tony Li. Classless Inter-domain Routing (CIDR): The Internet Address Assignment and Aggregation Plan. RFC 4632 (2006) [https://datatracker.ietf.org/doc/html/rfc4632](https://datatracker.ietf.org/doc/html/rfc4632)

[4] Fred Baker (Ed.). Requirements for IP Version 4 Routers. RFC 1812 (1995) [https://datatracker.ietf.org/doc/html/rfc1812](https://datatracker.ietf.org/doc/html/rfc1812)

[5] Stefan Nilsson & Gunnar Karlsson. IP-Address Lookup Using LC-Tries. IEEE Journal on Selected Areas in Communications (1999) [https://doi.org/10.1109/49.772439](https://doi.org/10.1109/49.772439)

[6] Linux Kernel Organization. LC-trie implementation notes (Documentation/networking/fib_trie.rst) [https://docs.kernel.org/networking/fib_trie.html](https://docs.kernel.org/networking/fib_trie.html)

[7] Richard A. Steenbergen. A Practical Guide to (Correctly) Troubleshooting with Traceroute. NANOG 45 (2009) [https://archive.nanog.org/meetings/nanog45/presentations/Sunday/RAS_traceroute_N45.pdf](https://archive.nanog.org/meetings/nanog45/presentations/Sunday/RAS_traceroute_N45.pdf)

[8] Brice Augustin et al. Avoiding traceroute anomalies with Paris traceroute. ACM IMC (2006) [https://dl.acm.org/doi/10.1145/1177080.1177100](https://dl.acm.org/doi/10.1145/1177080.1177100)

[9] Linux Kernel Organization. IP Sysctl (Documentation/networking/ip-sysctl.rst) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[10] Linux Kernel Organization. Virtual Routing and Forwarding (VRF) (Documentation/networking/vrf.rst) [https://docs.kernel.org/networking/vrf.html](https://docs.kernel.org/networking/vrf.html)

[11] Christian Hopps. Analysis of an Equal-Cost Multi-Path Algorithm. RFC 2992 (2000) [https://datatracker.ietf.org/doc/html/rfc2992](https://datatracker.ietf.org/doc/html/rfc2992)

[12] David Thaler & Christian Hopps. Multipath Issues in Unicast and Multicast Next-Hop Selection. RFC 2991 (2000) [https://datatracker.ietf.org/doc/html/rfc2991](https://datatracker.ietf.org/doc/html/rfc2991)

[13] Shane Amante, Brian Carpenter, Sheng Jiang & Jarno Rajahalme. IPv6 Flow Label Specification. RFC 6437 (2011) [https://datatracker.ietf.org/doc/html/rfc6437](https://datatracker.ietf.org/doc/html/rfc6437)

[14] Linux Kernel Organization. Resilient Next-hop Groups (Documentation/networking/nexthop-group-resilient.rst) [https://docs.kernel.org/networking/nexthop-group-resilient.html](https://docs.kernel.org/networking/nexthop-group-resilient.html)

[15] Fred Baker & Pekka Savola. Ingress Filtering for Multihomed Networks. RFC 3704 / BCP 84 (2004) [https://datatracker.ietf.org/doc/html/rfc3704](https://datatracker.ietf.org/doc/html/rfc3704)

[16] Danielle E. Eisenbud et al. Maglev: A Fast and Reliable Software Network Load Balancer. USENIX NSDI (2016) [https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud)

[17] David Schinazi & Tommy Pauly. Happy Eyeballs Version 2: Better Connectivity Using Concurrency. RFC 8305 (2017) [https://datatracker.ietf.org/doc/html/rfc8305](https://datatracker.ietf.org/doc/html/rfc8305)

[18] Tom Strickx. How Verizon and a BGP Optimizer Knocked Large Parts of the Internet Offline Today. Cloudflare Blog (2019) [https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)

[19] Stephane Litkowski, Swadesh Agrawal, Krishna Muddenahally Ananthamurthy & Keyur Patel. Advertising IPv4 Network Layer Reachability Information (NLRI) with an IPv6 Next Hop. RFC 8950 (2020) [https://datatracker.ietf.org/doc/html/rfc8950](https://datatracker.ietf.org/doc/html/rfc8950)

---

上一篇：[NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md) · [目录](./README.md) · 下一篇：[NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)


