# NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛

> 超大规模 Clos 机房用逐跳增量通告的 eBGP 替代全区同步拓扑的 OSPF，构建从裸金属主机直通核心层的纯三层网络。按 RFC 7938 为每台 ToR 分配独立 32 位私有 ASN、同 Pod Spine 共享同一 ASN 以阻断折返绕行，借助 RFC 8950 与 IPv6 `fe80::` 地址省去数千条 `/31` 配址，通过分层异构哈希种子消除级联 ECMP 极化，再用硬件 BFD（`50 ms × 3`）与 GSHUT（`65535:0`）把灰故障黑洞从 180 秒压进 150 毫秒。
>
> 本篇围绕机房内部控制面，依次拆解 OSPF 与 eBGP 的取舍、RFC 7938 私有 ASN 规划、BGP Unnumbered 与主机直跑 FRR/Cilium、跨层 ECMP 哈希极化与路径打猎、BFD/GR/GSHUT 收敛机制及 FRR 排障清单，不展开公网 DFZ 互联与 Overlay 控制面细节。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **千台级 Clos 机房首选单跳 eBGP，淘汰大二层与链路状态泛洪**。OSPF 要求同区交换机维持一致的 LSDB，单口闪断即触发全区 LSA 泛洪[[3]](https://datatracker.ietf.org/doc/html/rfc2328)；eBGP 仅按受影响前缀发增量 `UPDATE`，原生支持逐跳策略过滤与多厂商互通[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[2]](https://datatracker.ietf.org/doc/html/rfc4271)。
- **每柜 ToR 独占 32 位私有 ASN，同 Pod Spine 必须共享同一 ASN**。16 位私有 ASN 仅 1,023 个（`64512–65534`），百柜以上应启用 RFC 6996 的 32 位私有空间（`4200000000–4294967294`）[[4]](https://datatracker.ietf.org/doc/html/rfc6996)；同组 Spine 共享 ASN 可借 BGP 自环检查一步丢弃邻柜折返路由，杜绝路径打猎[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。
- **BGP Unnumbered 配合 BGP to the Host 消除 `/31` 配址负担与 MLAG 脑裂**。借 IPv6 RA 发现对端 `fe80::` 地址，按 RFC 8950（Capability Code `5`）为 IPv4 前缀填 IPv6 下一跳[[7]](https://datatracker.ietf.org/doc/html/rfc8950) [[8]](https://datatracker.ietf.org/doc/html/rfc4861)；主机跑 FRR 或 Cilium 直连双 ToR 通告 `/32` VIP 与 `/24` 网段，把二层域限制在单根网线内[[19]](https://docs.frrouting.org/en/latest/bgp.html) [[20]](https://docs.cilium.io/en/stable/network/bgp-control-plane/bgp-control-plane/)。
- **两级交换机共用哈希种子会引发 ECMP 极化，让 Spine 单上联吞下 100% 流量**。Leaf 与 Spine 采用相同多项式与种子时，筛入同一 Spine 的子集流在第二跳会再次落入同一余数桶[[1]](https://datatracker.ietf.org/doc/html/rfc7938)；各层须注入异构 Hash Seed 或字节旋转，并开启 IPv6 流标签（RFC 6437）[[13]](https://datatracker.ietf.org/doc/html/rfc6437)。
- **传统默认 180 秒 Hold Timer 无法应对光模块灰故障，须用硬件 BFD（150 ms）与 GSHUT（`65535:0`）兜底**。光功率衰减或单纤故障常不触发 `Carrier Down`，BGP 只能等待 `Hold Timer` 超时。RFC 4271 建议默认 `90 s`，而 Cisco IOS 与 FRR 传统模式等常见实现默认 `180 s`[[2]](https://datatracker.ietf.org/doc/html/rfc4271) [[19]](https://docs.frrouting.org/en/latest/bgp.html)。ASIC 硬件 BFD 按 `50 ms × 3` 在 `150 ms` 摘除故障链路[[14]](https://datatracker.ietf.org/doc/html/rfc5880)，计划维护则先发 `65535:0` 排空流量再停进程[[17]](https://datatracker.ietf.org/doc/html/rfc8326)。

本文按四个网络运维维度承接 [NET-06](./06-clos-topology.md) 构建控制面体系。连通与寻址拆解 RFC 7938 私有 ASN 编址、RFC 8950 无编号互联与主机 `/32` 路由；容量与排队量化同构哈希极化与大象流碰撞；故障域与收敛对比 180 秒超时、150 毫秒 BFD 摘流、120 秒 GR 保活与路径打猎抑制；可观测与运维安全给出 `vtysh`、`ip route`、`ss`、`tcpdump` 判据与 GSHUT 变更流程。

在四级三层 Clos 机房中，底层裸金属主机运行 FRR、BIRD 或 Cilium（ASN `4210000011`），并开启 RFC 5082 `TTL=255`[[18]](https://datatracker.ietf.org/doc/html/rfc5082)。主机上联 ToR（独立 ASN `4200001001+`，取消 L2 VLAN 与 MLAG，16 路 ECMP 上联并聚合 `/24` 控制 TCAM 占用），再经 Pod Spine（共享 ASN `4200001000`，跑 RFC 8950 `fe80::` 无编号会话与 `65535:0` 排空）汇入 Super-Spine（按平面设 ASN `4200100001–4200100004`，64 路 ECMP 配异构 Hash Seed）。全网由单跳 eBGP 驱动，配合硬件 BFD `50 ms × 3 = 150 ms` 检出与 GR `120 s` 保活[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[14]](https://datatracker.ietf.org/doc/html/rfc5880) [[16]](https://datatracker.ietf.org/doc/html/rfc4724)。

![从主机到核心全面三层化，eBGP 与 BFD 把收敛压进 150 ms](assets/07-dc-bgp-bfd/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · eBGP 与 ASN 设计 | 为什么大机房不用 OSPF？同 Pod Spine 为何必须共用同一个 ASN？ | RFC 7938、RFC 6996、防折返环路 | `vtysh -c "show bgp ipv4 unicast"` |
| 第 2 章 · 无编号与路由上主机 | 没有配 IPv4 互联地址怎样建 BGP？怎样消除 ToR 堆叠 MLAG？ | RFC 8950 (Code 5)、IPv6 RA、FRR/Cilium | `ip -6 neigh`、`ip route show` |
| 第 3 章 · 哈希极化与路径打猎 | 为什么 Spine 1 号上联打满 100% 而其余 3 口为 0%？断链为何反复震荡？ | RFC 2991、异构 Hash Seed、Path Hunting | `ethtool -S`、`ip route get` |
| 第 4 章 · BFD、GR 与 GSHUT | 光纤劣化没掉 Carrier 为何黑洞 3 分钟？重启 `bgpd` 怎样做到零丢包？ | RFC 5880、RFC 4724、RFC 8326 `65535:0` | `vtysh -c "show bfd peers"` |
| 第 5–6 章 · FRR 实战与 Runbook | 会话卡在 `Active` 或建邻 180 秒后准时断连怎么查？ | TCP 179、GTSM `TTL=255`、9000/1500 MTU | `ss -tnp`、`ping -M do -s 8972` |

## 第 1 章 · 为什么超大规模机房弃用 OSPF 改跑 eBGP（RFC 7938）

把跨运营商互联的外部边界网关协议（eBGP）搬进机房替代 OSPF 或 IS-IS，是高扇出 Clos 拓扑在控制面故障隔离上的工程必然。2014 年 Meta 公开新一代数据中心 Fabric 架构[[9]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)，随后 Petr Lapukhov 等人于 2016 年将其提炼为 RFC 7938（Use of BGP for Routing in Large-Scale Data Centers）[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。

### 1.1 OSPF 全区域泛洪半径与 eBGP 逐跳增量更新的分野

在 [NET-06](./06-clos-topology.md) 的三级折叠 Clos 中，64 端口交换机可拼出上千台 Leaf 与数万根光纤。以 OSPFv2（RFC 2328）为代表的链路状态 IGP[[3]](https://datatracker.ietf.org/doc/html/rfc2328) 在密集全互联图上面临四项瓶颈：

1. **LSA 泛洪放大故障影响范围**：OSPF 要求同 Area 所有设备维持完全一致的 LSDB。在 16 或 32 路 Spine-Leaf 中，边缘 ToR 单口闪断两次，Router-LSA 也会迅速泛洪至全区数百台交换机，迫使全网 CPU 重算 SPF 树[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[3]](https://datatracker.ietf.org/doc/html/rfc2328)。
2. **区域内禁止逐跳过滤**：LSDB 必须全域一致，OSPF 仅能在 ABR 边界汇总，Area 内无法单点拦截异常前缀。
3. **维护排空触发全域重算**：隔离 Spine 升级时，OSPF 需将出链路开销调至 `Max-Metric`（`65535`）全区泛洪；BGP-4 仅需向直连邻居发带 `GSHUT` `65535:0` 的增量 `UPDATE` 即可局部迁流[[17]](https://datatracker.ietf.org/doc/html/rfc8326)。
4. **白盒与商业交换机互通简洁**：OSPF 厂商参数差异繁杂；BGP-4（RFC 4271）跑在标准 `TCP 179` 之上，状态机收敛清晰，可直接用 `ss` 与 `tcpdump` 观测[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[2]](https://datatracker.ietf.org/doc/html/rfc4271)。

eBGP 作为路径向量协议，仅向直连邻居通告筛选出的最优前缀。ToR 到 Spine-1 单纤断开时，仍保有经 Spine-2..16 的 15 条等价路径，最优前缀属性未变，无需向外扩散 `UPDATE`[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

![eBGP 用增量前缀更新与路径策略取代全网 LSA 泛洪](assets/07-dc-bgp-bfd/fig-02.svg)

不选 iBGP 的原因同样直接。iBGP 水平分割禁止把 iBGP 路由再传给 iBGP 邻居，三级 Clos 须架多层路由反射器、底下垫一套 OSPF 并开 `Add-Path` 才能保住备选 ECMP；单跳直连 eBGP 每跳自动改写 `NEXT_HOP` 并压入自身 ASN，不依赖底层 IGP[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。

### 1.2 16 位与 32 位私有 ASN 容量算术（RFC 6996 / RFC 6793）

RFC 6996 划分了两段私有自治系统号池（严禁泄露至公网 DFZ，边界须配 `remove-private-as`）[[4]](https://datatracker.ietf.org/doc/html/rfc6996)，由 RFC 6793 定义四字节扩展编码[[5]](https://datatracker.ietf.org/doc/html/rfc6793)：

- **16 位私有 ASN**：`64512–65534`（`65535` 保留），共 $`65534 - 64512 + 1 = 1{,}023`$ 个。一旦突破千柜或推进 BGP to the Host 给万台主机分配独立 ASN 即会枯竭。
- **32 位私有 ASN**：`4200000000–4294967294`（`4294967295` 保留），共 $`4294967294 - 4200000000 + 1 = 94{,}967{,}295`$（约 9,497 万）个[[4]](https://datatracker.ietf.org/doc/html/rfc6996)。工程上可将机房、Pod、层级与槽位直接编码进十进制位：例如 `4200001000` 代表 Pod 1 Spine 组，`4200001001–4200001064` 对应 Pod 1 内 64 台 ToR，`4200100001–4200100004` 对应核心层 4 个平面的 Super-Spine，`4210000011` 对应第 11 号裸金属主机，查看 `AS_PATH` 即可定位物理机柜[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

### 1.3 RFC 7938 ASN 分配原则：为什么同 Pod Spine 必须共享 ASN 而 ToR 必须独立

RFC 7938 第 5.2.1 节给出了经受超大规模生产验证的 ASN 分配准则[[1]](https://datatracker.ietf.org/doc/html/rfc7938)：

1. **每台 ToR（RFC 7938 称 Tier 3）分配唯一独立 ASN**（如 `ToR-1` 用 `4200001001`，`ToR-2` 用 `4200001002`）。
2. **同一 Pod 内所有 Spine（Tier 2）共享同一 ASN**（如 `Spine-1` 与 `Spine-2` 同为 `4200001000`）。
3. **核心层 Super-Spine（Tier 1）共享单一 ASN**。RFC 7938 原文为全部 Tier 1 分配单个 ASN；部分多平面工程实现也会按正交平面分别共享，如 `4200100001–4200100004`。

推演单纤中断现场即可明白同组 Spine 共享 `4200001000` 的必要性。`ToR-2`（`4200001002`）通告 `10.1.2.0/24`，正常时经 `Spine-1`、`Spine-2` 传至邻柜 `ToR-1`（`4200001001`），形成 2 跳路径 `4200001000 4200001002`。当 `ToR-2` 到 `Spine-2` 直连中断时，若两台 Spine 分设不同 ASN（如 `65101` 与 `65102`），`ToR-1` 会把 `4200001001 65101 4200001002` 回传给 `Spine-2`，导致 `Spine-2` 把去往 `ToR-2` 的流量下压给边缘接入交换机 `ToR-1` 绕行。这违背无谷路由（Valley-Free）原则，会占满边缘带宽并诱发路径打猎[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。而共享 `4200001000` 时，`Spine-2` 发现回传 `AS_PATH` 含自身 `4200001000`，按 RFC 4271 防环规则直接拒收[[2]](https://datatracker.ietf.org/doc/html/rfc4271)。

![ToR 独立 ASN 搭配同组 Spine 共享 ASN 阻断跨跳回绕](assets/07-dc-bgp-bfd/fig-03.svg)

跨 Pod 等价路径跳数相同但途经不同 Pod Spine ASN。BGP 默认要求 `AS_PATH` 号码完全一致才做 ECMP，因此须开启 `bgp bestpath as-path multipath-relax`，只要 `AS_PATH` 长度相等即并入多路径[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[19]](https://docs.frrouting.org/en/latest/bgp.html)。同时严禁多台 ToR 共享 ASN 再配 `allowas-in`，拆掉自环检查后，错误重分发汇总路由会在 `ToR -> Spine -> ToR` 间形成永久环路[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

## 第 2 章 · BGP Unnumbered 与 BGP to the Host（FRR / BIRD 上主机）

64 台 Spine 与 512 台 Leaf 全互联即有 $`64 \times 512 = 32{,}768`$ 条链路，叠加万台双上联服务器再增 20,000 条。若逐条分配 IPv4 `/31`（`python3 tools/arith.py cidr 31 0` 得 `total 2 IPs, usable 2`），不仅耗费逾十万个地址，配线架插错任意一端都会导致子网错位、建邻失败[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

### 2.1 RFC 5549 / RFC 8950 与 IPv6 RA：零接口 IPv4 地址跑通全栈路由

回顾 [NET-01](./01-l2-l3-mtu.md) 三层转发本质：IPv4 包发往下一跳时，IP 首部目的地址不变，二层帧头只需填入对端网卡 MAC 地址，下一跳 IP 仅用作 ARP 查表索引。BGP Unnumbered 组合两项标准省去接口 IPv4 地址[[6]](https://datatracker.ietf.org/doc/html/rfc5549) [[7]](https://datatracker.ietf.org/doc/html/rfc8950)：

1. **IPv6 RA（RFC 4861）自动发现**：接口 `link up` 后自动生成 `fe80::/64` 链路本地地址。开启路由器通告（如 FRR 无编号接口或 `no ipv6 nd suppress-ra`）后，双方周期互发携带源 `fe80::` 与源 MAC 的 ICMPv6 RA[[8]](https://datatracker.ietf.org/doc/html/rfc4861) [[19]](https://docs.frrouting.org/en/latest/bgp.html)。主机内核收到 `ToR-1` 的 RA 后写入 NDP 表（`fe80::a1 -> MAC`），并通过 Netlink 通知 `frr` 向 `fe80::a1` 发起 `TCP 179` 建连。
2. **RFC 8950（替代 RFC 5549）扩展下一跳编码**：`OPEN` 报文协商 Capability Code `5`（Extended Next Hop Encoding）[[7]](https://datatracker.ietf.org/doc/html/rfc8950)，在 `MP_REACH_NLRI` 中为 IPv4 前缀（如 `10.20.1.11/32` 或 `0.0.0.0/0`）直接填入 IPv6 链路本地地址（`fe80::b2` 或 `fe80::a1`）作为 `NEXT_HOP`。

![BGP Unnumbered 借 IPv6 RA 零配置承载 IPv4 路由](assets/07-dc-bgp-bfd/fig-04.svg)

Linux 5.2+ 内核原生支持混合协议栈路由（`via inet6 fe80::`），节点实测表项如下：

```bash
$ ip addr show dev eth0
2: eth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9000 qdisc mq state UP group default qlen 1000
    link/ether 0c:42:a1:55:10:b2 brd ff:ff:ff:ff:ff:ff
    inet6 fe80::e42:a1ff:fe55:10b2/64 scope link
$ ip route show 10.20.2.0/24
10.20.2.0/24 proto bgp src 10.20.1.11 metric 20
        nexthop via inet6 fe80::a1 dev eth0 weight 1
        nexthop via inet6 fe80::a2 dev eth1 weight 1
$ ip -6 neigh show dev eth0
fe80::a1 lladdr 44:38:39:00:1a:01 router REACHABLE
```

`eth0` 无任何 IPv4 地址；发往 `10.20.2.88` 的 IPv4 包命中 `inet6 fe80::a1 dev eth0`，直接查 IPv6 NDP 取出 MAC `44:38:39:00:1a:01` 封装 `EtherType=0x0800` 以太网帧线速发出[[7]](https://datatracker.ietf.org/doc/html/rfc8950)。全机房配置统一简化为 `neighbor eth0 interface remote-as external`。

### 2.2 BGP to the Host：三层直达主机替代二层 VLAN 与 MLAG

传统服务器双口 LACP `bond0` 迫使两台 ToR 借私有 MLAG / vPC 与 Peer-Link 对外呈现为单台二层交换机（见 [NET-06](./06-clos-topology.md)）。这种控制面紧耦合设计容易在升级时引发双主脑裂[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。BGP to the Host 将三层直接推至主机网卡：

1. **取消 Bond 与 MLAG**：主机 `eth0` 连 `ToR-A`（`4200001001`），`eth1` 连 `ToR-B`（`4200001002`）。两台 ToR 间无 Peer-Link、无 STP，故障域相互独立。
2. **主机直跑路由进程**：裸金属部署 FRRouting、BIRD 或 Cilium BGP Control Plane[[19]](https://docs.frrouting.org/en/latest/bgp.html) [[20]](https://docs.cilium.io/en/stable/network/bgp-control-plane/bgp-control-plane/)。双上联等价通告本机 `lo` 身份 IP（`10.20.1.11/32`）、Anycast VIP（`198.51.100.10/32`）与容器 Pod 子网（`10.244.11.0/24`，见 [NET-14](./14-container-cni.md)）。
3. **ToR 前缀聚合保护 TCAM**：机柜内主机地址从连续 `/24` 分配，ToR 配置 `aggregate-address 10.20.1.0/24 summary-only` 向 Spine 仅发 `/24` 汇总（漂移 `/32` VIP 单独放行），避免万台明细耗尽 32K–128K 硬件 LPM 表[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。
4. **主机内核参数配置**：双口非对称收发是常态，须按 [NET-02](./02-ip-routing-ecmp.md) 设 `rp_filter=2`（或 `0`）及 `fib_multipath_hash_policy=1`。

## 第 3 章 · ECMP 哈希极化（Hash Polarization）与路径打猎（Path Hunting）

16 路或 64 路等价路由写入 FIB 后，线上常出现两类故障。其一，稳态下 Spine 某条上联达到 `100%` 持续丢包，其余上联却处于 `0%`，整组闲置逾 50% 带宽；其二，某台 ToR 掉电时，路由撤销拉出长达数秒的 `UPDATE` 风暴与瞬态微环路。前者源于转发面的跨层哈希极化，后者源于控制面的路径打猎。

### 3.1 大象流生日碰撞与两级同构种子的哈希极化算术

单台交换机为避免同流乱序触发伪重传（见 [NET-03](./03-tcp-congestion.md)），按五元组 $`x = (\text{SrcIP}, \text{DstIP}, \text{SrcPort}, \text{DstPort}, \text{Proto})`$ 做确定性哈希选路[[11]](https://datatracker.ietf.org/doc/html/rfc2991) [[12]](https://datatracker.ietf.org/doc/html/rfc2992)。如 [NET-02](./02-ip-routing-ecmp.md) 所示，并发流稀少时受生日悖论制约：

```bash
$ python3 tools/arith.py ecmp 16 8
P(at least one ECMP collision) = 87.92%
$ python3 tools/arith.py ecmp 64 8
P(at least one ECMP collision) = 36.60%
```

16 路 ECMP 并发 8 条大象流碰撞率达 `87.92%`（64 路仍达 `36.60%`），但只要流数增至数千条短连接，单跳均匀哈希即可抹平偏差。

然而级联哈希极化连一万条随机细流都无法拉平[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。考察三级 Clos（Leaf → 4 台 Spine `Spine-0..3` → 每台 Spine 4 条上联 `上联口 0..3`），若 Leaf 与 Spine 共用出厂默认哈希函数与种子 $`H(x)`$：
1. **第一跳（Leaf）**：10,000 条流按 $`H(x) \bmod 4`$ 分流，余数为 `0` 的 2,500 条流全部进入 `Spine-0`（Leaf 四口各占 `25%`）。
2. **第二跳（`Spine-0`）**：抵达 `Spine-0` 的流天然全部满足 $`H(x) \equiv 0 \pmod 4`$，再用同一 $`H(x) \bmod 4`$ 算上联口，结果 100% 恒为 `0`。
3. **极化后果**：`Spine-0` 的 `上联口 0` 独吞 `100%` 流量，`上联口 1`、`上联口 2`、`上联口 3` 全部跌至 `0%`，闲置 75% 核心带宽。即便 6 口对 4 口非整倍数，$`H(x) \bmod 6 = 0`$ 对 4 取模也只落入偶数口 `0`、`2`，仍闲置 50% 带宽[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

![两级交换机共用哈希种子会让单条上联吃下 100% 流量](assets/07-dc-bgp-bfd/fig-05.svg)

### 3.2 破除跨层哈希极化的三道工程手段

1. **按层级或单机注入异构 Hash Seed 与字节旋转**：在 ASIC（Tomahawk、Spectrum、Silicon One）通用哈希引擎中，为 Leaf 设种子 $`S_1`$（`offset 0`）、Spine 设互质种子 $`S_2`$ 加字节偏移旋转、Super-Spine 设种子 $`S_3`$，使 $`H'(x) \bmod 4`$ 与上一跳正交，四个上联口即可恢复 `25%` 均分。
2. **启用 IPv6 20 位流标签（RFC 6437）**：针对 IP-in-IP 等外层无端口变化的隧道，保持 Linux `net.ipv6.auto_flowlabels=1`，将内层五元组熵编码进 IPv6 首部 20 bit `Flow Label`[[13]](https://datatracker.ietf.org/doc/html/rfc6437)，供交换机无损提取哈希熵。
3. **关闭无必要的对称哈希**：无旁挂有状态防火墙的纯三层 Spine 保持非对称五元组哈希，避免源目互换折叠一半熵空间。

### 3.3 BGP 路径打猎（Path Hunting）：为什么一条网段撤销能触发十轮震荡

当 `ToR-2` 整机断电导致直连 `10.1.2.0/24` 消失时，若 16 台 Spine 配了互异 ASN（`65101..65116`），就会触发路径打猎。`Spine-1` 的撤销先抵达 `ToR-1`，而 `ToR-1` 手头尚存 `Spine-2` 的旧路径（`65102 4200001002`），便立刻拼出 3 跳路径 `4200001001 65102 4200001002` 回传给 `Spine-1`。这类路由继而衍生出 4 跳、5 跳无效瞬态路径并在二分图内反复弹跳，产生上千条瞬态 `UPDATE` 与微环路[[1]](https://datatracker.ietf.org/doc/html/rfc7938)。

采用 RFC 7938 同 Pod Spine 共享 ASN `4200001000` 后，`ToR-1` 试图回传的旧路径必含 `4200001000`，被 `Spine-1` 入向自环检查一步丢弃，0 次回弹、1 跳终结收敛。机房内同时配 `advertisement-interval 0` 取消公网默认 `30 s` MRAI 延迟，可进一步消除控制面拖尾[[1]](https://datatracker.ietf.org/doc/html/rfc7938) [[19]](https://docs.frrouting.org/en/latest/bgp.html)。

## 第 4 章 · 从 180 秒降到 150 毫秒：BFD 快速检测、Graceful Restart 与黑洞防线

### 4.1 为什么默认 180 秒 Hold Timer 会让灰故障酿成三分钟中断

RFC 4271 建议默认 `Hold Timer` 为 `90 s`，`KEEPALIVE` 间隔为其 1/3 即 `30 s`（报文体长 `19 B`，封装 IPv4/TCP 后约 `59 B`）[[2]](https://datatracker.ietf.org/doc/html/rfc4271)；而 Cisco IOS、FRR 传统模式等常见实现的默认 `Hold Timer` 高达 `180 s`，每 `60 s` 发一次 `KEEPALIVE`[[19]](https://docs.frrouting.org/en/latest/bgp.html)。拔网线触发 `Carrier Down` 时，`bgp fast-external-fallover` 可毫秒级断连。但机房中常出现物理载波未掉的灰故障，如单纤断裂未透传远端故障、激光器老化致 BER 升至 $`10^{-4}`$ 超出 FEC 纠错上限，或白盒转发芯片假死。此时接口仍处 `UP/LOWER_UP`，从 `t = 0 ms` 起上游 FIB 会把业务流量持续灌入黑洞整整 `180 s`（`180,000 ms`）。

### 4.2 BFD（RFC 5880 / RFC 5882）毫秒级检测算术与过激参数陷阱

BFD 的基础协议定义于 RFC 5880，通用应用规范见 RFC 5882，单跳 IP 封装见 [RFC 5881](https://datatracker.ietf.org/doc/html/rfc5881)。它将连通性探活下沉为轻量 UDP `3784` 异步探测帧（固定头 24 B）[[14]](https://datatracker.ietf.org/doc/html/rfc5880) [[15]](https://datatracker.ietf.org/doc/html/rfc5882)。协商周期取两端收发上限最大值，超时公式为：

$$\text{T}_{\text{detect}} = \text{Negotiated\_RX\_Interval} \times \text{Detect\_Mult}$$

用 `tools/arith.py` 复算三档典型配置（见 [NET-22](./22-network-arithmetic.md)）：

```bash
$ python3 tools/arith.py bfd 50 3
BFD detection 150 ms
$ python3 tools/arith.py bfd 100 3
BFD detection 300 ms
$ python3 tools/arith.py bfd 10 3
BFD detection 30 ms
```

在 `0–350 ms` 的故障恢复时间窗内（历经 `50 ms`、`100 ms`、`150 ms`、`200 ms`、`250 ms`、`300 ms` 至 `350 ms` 刻度），不同档位表现迥异：

1. **交换机间（双端 ASIC 硬件 BFD）**：配 `50 ms × 3 = 150 ms`，硬件 `150 ms` 检出灰故障、约 `165 ms` 完成 ECMP 切流，较 `180,000 ms` 提速 1,200 倍[[14]](https://datatracker.ietf.org/doc/html/rfc5880)。
2. **宿主机到 ToR（主机侧用户态 `bfdd`）**：推荐 `100 ms × 3 = 300 ms`（约 `320 ms` 摘路）。严禁在普通 Linux 主机盲配 `10 ms × 3 = 30 ms`：一旦业务 GC、内存回收或 `NET_RX` 软中断占核超 `30 ms`（见 [NET-05](./05-linux-netstack.md)），用户态 `bfdd` 晚发 3 包就会触发误判闪断[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。宿主机跑 BFD 建议绑核并标记 DSCP `CS6`。

![硬件 BFD 在 150 ms 内检出灰故障，避免 180 s 静默黑洞](assets/07-dc-bgp-bfd/fig-06.svg)

### 4.3 控制面重启保活：BGP Graceful Restart（RFC 4724）与 C-bit 独立位

热升级 `bgpd` 进程（控制面重启、内核/ASIC 转发面完好）依赖 RFC 4724 Graceful Restart（GR）[[16]](https://datatracker.ietf.org/doc/html/rfc4724)。两端协商 `Restart Time`（常设 `120 s`）。`bgpd` 重启断开 TCP 时，对端将路由标为 `Stale` 保留在 FIB 继续转发，在 `0–350 ms` 乃至整个重启期内保持零丢包，待收到重连后的空 `UPDATE`（End-of-RIB）再刷新转正。同时须注意 RFC 5882 `C-bit`（控制面独立位）[[15]](https://datatracker.ietf.org/doc/html/rfc5882)：BFD 必须跑在硬件 ASIC 或独立 `bfdd` 进程中，否则 `bgpd` 停止时连带停掉 BFD，150 ms 后就会提前清除 GR 保活路由。

### 4.4 计划内维护零丢包：GSHUT 社区（RFC 8326 `65535:0`）排空流水线

整机重启或拔光模块前，直接停 `frr` 会中断在途包。标准做法是 RFC 8326 `GRACEFUL_SHUTDOWN`（社区值 `65535:0`）五步先迁后拆[[17]](https://datatracker.ietf.org/doc/html/rfc8326)：
1. **`t = 0 s` 打标**：待维护节点保持转发，出向附加 `65535:0` 发增量 `UPDATE`。
2. **上游降级**：邻居匹配 `65535:0` 将 `LOCAL_PREF` 设为 `0`（低于正常的 `100`）。
3. **无损迁流**：上游 FIB 将流量切往其余 15 路正常节点，在途尾包仍由原节点正常送达，实现 `0` 丢包切换。
4. **核验归零**：观测网卡业务吞吐跌至 `< 1 Mbps`。
5. **安全停机**：停止 `frr`、重启内核或更换光模块。

![GSHUT 社区属性让上游先切走流量再安全断开会话](assets/07-dc-bgp-bfd/fig-07.svg)

### 4.5 禁用 Route Flap Damping 与防收敛微环路

数据中心内部不建议启用 BGP Route Flap Damping[[1]](https://datatracker.ietf.org/doc/html/rfc7938)，避免单根劣化光纤反复闪断将整柜 `/24` 路由惩罚压制。闪断隔离应在物理层做单口 `err-disable`（10 秒闪断超 5 次锁死单口）。同时 Spine 层严禁配指向 Leaf 的默认或超网路由，ToR 执行 `/24` 聚合时保留自动 `blackhole` 路由，防止离线主机 `/32` 消失时数据包在 Spine-Leaf 间循环耗尽 `TTL`[[10]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

## 第 5 章 · FRR 实战配置与 BGP 会话排障

将上述机制落到裸金属 Linux 主机或 SONiC 白盒交换机上，主流开源实现是 FRRouting（FRR）[[19]](https://docs.frrouting.org/en/latest/bgp.html)。其中 `zebra` 同步内核 Netlink FIB，`bgpd` 跑路由状态机，`bfdd` 负责异步双向探活。

### 5.1 裸金属宿主机 FRR 生产配置模板（Unnumbered + BFD + GSHUT）

先在 `/etc/frr/daemons` 设 `bgpd=yes`、`bfdd=yes`，并在 `/etc/sysctl.d/90-bgp-host.conf` 固化 `net.ipv4.ip_forward=1`、`net.ipv4.fib_multipath_hash_policy=1`、`net.ipv4.conf.all.rp_filter=2`。以下是双上联裸金属主机的 `/etc/frr/frr.conf` 生产基线：本机 ASN `4210000011`，身份 IP `10.20.1.11/32`，Pod 网段 `10.244.11.0/24`，`eth0` 与 `eth1` 无编号直连双 ToR[[7]](https://datatracker.ietf.org/doc/html/rfc8950) [[17]](https://datatracker.ietf.org/doc/html/rfc8326) [[19]](https://docs.frrouting.org/en/latest/bgp.html)：

```ini
frr defaults datacenter
hostname compute-r01-u11
service integrated-vtysh-config
!
bfd
 profile TOR-HOST-BFD
  transmit-interval 100
  receive-interval 100
  detect-multiplier 3
 exit
exit
!
ip prefix-list HOST-EXPORT seq 10 permit 10.20.1.11/32
ip prefix-list HOST-EXPORT seq 20 permit 10.244.11.0/24
ip prefix-list HOST-EXPORT seq 99 deny any
!
bgp community-list standard GSHUT permit graceful-shutdown
!
route-map FROM-TOR permit 10
 match community GSHUT
 set local-preference 0
exit
route-map FROM-TOR permit 20
exit
!
route-map TO-TOR permit 10
 match ip address prefix-list HOST-EXPORT
exit
!
router bgp 4210000011
 bgp router-id 10.20.1.11
 bgp bestpath as-path multipath-relax
 bgp graceful-restart
 timers bgp 3 9
 !
 neighbor TOR peer-group
 neighbor TOR remote-as external
 neighbor TOR capability extended-nexthop
 neighbor TOR ttl-security hops 1
 neighbor TOR advertisement-interval 0
 neighbor TOR bfd profile TOR-HOST-BFD
 !
 neighbor eth0 interface peer-group TOR
 neighbor eth1 interface peer-group TOR
 !
 address-family ipv4 unicast
  network 10.20.1.11/32
  network 10.244.11.0/24
  neighbor TOR route-map FROM-TOR in
  neighbor TOR route-map TO-TOR out
  maximum-paths 16
 exit-address-family
exit
```

四项关键防呆点：
1. **`HOST-EXPORT` 出向白名单**：即便开启 `frr defaults datacenter`，也必须显式绑定白名单，严防主机误把容器网桥或默认路由反向泄露给 ToR。
2. **`remote-as external` 与 `capability extended-nexthop`**：自动接纳任意异构 ASN 的对端 ToR，并开启 RFC 8950 Capability Code `5`[[7]](https://datatracker.ietf.org/doc/html/rfc8950)。
3. **`ttl-security hops 1`（GTSM, RFC 5082）**：发送 `TCP 179` 置 `TTL=255`，内核只收 `TTL=255`（单跳直连未递减）的入站包[[18]](https://datatracker.ietf.org/doc/html/rfc5082)，远端伪造包经路由递减至 `TTL <= 254` 即在协议栈底层静默丢弃。
4. **`TOR-HOST-BFD` 与 `graceful-shutdown`**：主机用 `100 ms × 3 = 300 ms` 稳健档；下线维护前敲 `vtysh -c "conf t" -c "bgp graceful-shutdown"` 注入 `65535:0` 社区[[17]](https://datatracker.ietf.org/doc/html/rfc8326)。

### 5.2 判读 `vtysh` 三大核心观测输出

巡检与定界先看三条只读命令，核对控制面、探活面与 FIB 是否一致：

```bash
$ vtysh -c "show bgp ipv4 unicast summary"
IPv4 Unicast Summary (VRF default):
BGP router identifier 10.20.1.11, local AS number 4210000011 vrf-id 0
Neighbor        V         AS   MsgRcvd   MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
eth0            4 4200001001     18420     18418        0    0    0 14d03h12m          128        2 N/A
eth1            4 4200001002     18419     18418        0    0    0 14d03h12m          128        2 N/A

$ vtysh -c "show bfd peers brief"
Session Count: 2
SessionId  LocalAddress              PeerAddress               Status
39104821   fe80::e42:a1ff:fe55:10b2  fe80::a1                  up
39104822   fe80::e42:a1ff:fe55:10b3  fe80::a2                  up

$ vtysh -c "show ip route bgp"
B>* 0.0.0.0/0 [20/0] via fe80::a1, eth0, weight 1, 14d03h12m
  *                  via fe80::a2, eth1, weight 1, 14d03h12m
```

- **`State/PfxRcd` 为数字（如 `128`）代表已达 `Established`**；若显示英文状态词（`Idle`、`Connect`、`Active`、`OpenSent`）则会话未通。
- **`InQ` / `OutQ` 必为 `0`**：`OutQ` 堆积通常指向接口 MTU 失配卡死发送窗口。
- **`B>*` 标记**：`>` 为最优，`*` 表示已由 `zebra` 装入内核 FIB。

### 5.3 会话卡在 `Active` 或建邻 180 秒准时掉线：五大高频现场拆解

BGP 状态机（RFC 4271 第 8.2.2 节）里的 `Active` 并非「连接正常」。它代表本端尚未完成 TCP 建连，正监听对端入站 TCP 连接，并等待 `ConnectRetryTimer` 超时后切回 `Connect` 重试[[2]](https://datatracker.ietf.org/doc/html/rfc4271)。五类高频根因如下：

1. **`Idle (PfxCt)` 熔断锁死**：触发对端 `maximum-prefix` 上限保护被强断锁死，需清理多余重分发后执行 `clear bgp`。
2. **`Connect` / `Active` 循环（TCP 179 或 RA 阻断）**：无编号接口先查 `ip -6 neigh show dev eth0` 是否有带 `router` 标记的对端 `fe80::`。若为空，说明交换机未开启 RA 通告（如 FRR 端未配 `no ipv6 nd suppress-ra`）。再跑 `ss -tnp '( sport = :179 or dport = :179 )'`：停在 `SYN-SENT` 说明防火墙拦截了 `TCP 179`，立即收到 `RST` 则对端未监听该口。
3. **`Active` 伴随 GTSM `TTL` 丢包（`TTL < 255`）**：一端开启 `ttl-security hops 1`（要求 `TTL == 255`）[[18]](https://datatracker.ietf.org/doc/html/rfc5082)，而中间跨了路由跳或对端配了 `ebgp-multihop`。用 `tcpdump -ni eth0 -vv tcp port 179` 可见入站 `SYN` 的 `TTL=254`，被内核静默丢弃。
4. **`OpenSent` / `OpenConfirm` 立即断开（`NOTIFICATION Code 2`）**：TCP 已通但 `OPEN` 参数冲突（ASN 错、克隆机器 `router-id` 撞车或不支持 Code `5`），查 `vtysh -c "show bgp neighbor eth0"` 读出具体子码。
5. **很快进入 `Established`，却在 `180 s` 后准时断连（MTU 9000 对 1500 黑洞）**：一端配巨型帧 `MTU 9000`，对端留在 `MTU 1500`。握手与 `60 B` 左右的 `KEEPALIVE` 小包畅通无阻，但同步全表时拼装的近 `9000 B`（`DF=1`）`UPDATE` 段会被对端二层当作超长帧静默丢弃（见 [NET-01](./01-l2-l3-mtu.md)）。这会阻塞 TCP 发送队列，直至 `180 s` `Hold Timer` 超时断连[[2]](https://datatracker.ietf.org/doc/html/rfc4271)。执行 `ping -M do -s 8972 <peer_ip>`（IPv6 用 `ping -6 -M do -s 8952 fe80::a1%eth0`），若 `8972` 字节 100% 丢包即可确认。

![会话卡在 Active 或掉线先查 TCP 179、TTL 与接口 MTU](assets/07-dc-bgp-bfd/fig-08.svg)

### 5.4 两起典型数据中心路由故障复盘

#### 复盘一：【示意】宿主机套用 `10 ms × 3` 软件 BFD 引发集群路由震荡

某 200 节点裸金属集群在宿主机部署 FRR（`bgpd` 与用户态 `bfdd`）直连双 ToR[[19]](https://docs.frrouting.org/en/latest/bgp.html)，误在主机套用交换机间的 `10 ms × 3 = 30 ms` BFD。镜像解压期数十台主机软中断与 I/O 升高，使 BFD 线程延迟 `35–50 ms`，ToR 判定掉线并撤销数十个 `/24`。50 ms 后主机重连重灌路由将 ToR CPU 推高至 95%，连锁震荡 12 分钟。回调至 `100 ms × 3 = 300 ms`、绑核并置 `CS6` 后故障消除。

#### 复盘二：【公开事故】Cloudflare `19` 座 Clos 数据中心 Spine BGP 策略顺序误排中断全球约 `50%` HTTP 请求（`2022-06-21`）

`2022-06-21 06:27`–`07:42 UTC`（`06:58 UTC` 首个机房恢复，`08:00 UTC` 闭单），Cloudflare 在 `19` 座已迁移至 Clos 架构（Multi-Colo PoP，MCP）的核心数据中心同步离线 [[21]](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/)。尽管这 `19` 座机房仅占全网站点数的 `4%`，却承载了全球约 `50%` 的 HTTP 请求。变更原意仅为标准化通告前缀上的 BGP 社区标签，早在 `03:56 UTC` 与 `06:17 UTC` 推向旧架构站点时均未触发异常，直至 `06:27 UTC` 落到 MCP 架构 Spine 路由器才瞬间爆发 [[21]](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/)。根因在于 Spine 路由器的 `AGGREGATES-OUT` 策略变更意外重排了条目顺序——将 `4-ADV-SITE-LOCALS` 与 `6-ADV-SITE-LOCALS` 挪到了显式拒绝条款 `REJECT-THE-REST`（`then reject`）之后，使 Spine 立即撤回全部站点本地前缀，同时切断边缘服务器回源与工程师直连维护路径；恢复阶段还因多名工程师并发手工回滚互相覆盖而拖延至 `07:42 UTC` [[21]](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/)。事后团队重设 BGP 策略结构以防顺序误排、要求灰度波次覆盖不同架构类型，并补齐自动 `commit-confirm` 回滚保护。

## 第 6 章 · Runbook：数据中心 BGP 会话震荡、ECMP 不均与收敛慢排障清单

遇到跨柜失联、维护瞬断、灰故障长黑洞或上联冷热不均，不应盲目重启整机，按以下决策树与 12 项清单逐层定界：

![机房路由排障先分层定界会话、FIB 下一跳与哈希偏斜](assets/07-dc-bgp-bfd/fig-09.svg)

- [ ] **1. 核查 BGP 状态机与队列**：跑 `vtysh -c "show bgp summary"`。判据：`State/PfxRcd` 必为正整数（`Established`），`InQ/OutQ` 为 `0`；锁在 `Idle (PfxCt)` 则查 `maximum-prefix` 熔断。
- [ ] **2. 排查无编号口 IPv6 RA 与 `fe80::` 邻居**：跑 `ip -6 addr show dev <iface>` 与 `ip -6 neigh show dev <iface>`。判据：本端有 `fe80::/64`，邻居表见带 `router` 的对端 `fe80::`；缺失则抓 `tcpdump -ni <iface> icmp6` 查交换机是否启用 RA 通告（FRR 为 `no ipv6 nd suppress-ra`）。
- [ ] **3. 验证 TCP 179 与 GTSM `TTL=255`**：跑 `ss -tnp '( sport = :179 or dport = :179 )'` 与 `tcpdump -ni <iface> -vv tcp port 179`。判据：无 `SYN-SENT` 重传（核查 `nftables` 放行 `TCP 179` 与 ICMPv6 `133–136`）；`ttl-security hops 1` 入站 `TTL` 必为 `255`（见 `TTL=254` 说明跨跳）。
- [ ] **4. 用不分片巨型包排除 `180 s` 掉线的 MTU 黑洞**：`OutQ > 0` 且 180 秒断连时，查 `ip link show <iface>` 并跑 `ping -M do -s 8972 <peer_ip>`；无编号口改跑 `ping -6 -M do -s 8952 <fe80::peer>%<iface>`。判据：双端 MTU 一致（同为 `9000` 或 `1500`），`8972 B` 探测 `0%` 丢包。
- [ ] **5. 核查 BFD 状态与分级参数**：跑 `vtysh -c "show bfd peers"` 与 `ss -unp '( sport = :3784 or dport = :3784 )'`。判据：上联均绑 `Status: up` 的 BFD，灰故障切流 `<= 300 ms`（避免 `180 s` 或 `> 1 s` 黑洞）；ASIC 硬件配 `50 ms × 3 = 150 ms`，主机 `bfdd` 配 `100 ms × 3 = 300 ms`，禁配未绑核 `10 ms × 3`。
- [ ] **6. 对照 RIB 与 FIB 一致性**：比对 `vtysh -c "show bgp ipv4 unicast <pfx>"` 与 `ip route show <pfx>`。判据：等价路径均标 `*` 写入 `nexthop` 组；若仅 1 条，核查 `bgp bestpath as-path multipath-relax` 与 `maximum-paths`。硬件 TCAM 水位须 `< 80%`。
- [ ] **7. 审计 ASN 编码与防环红线**：查 `vtysh -c "show bgp ipv4 unicast"` 的 `AS_PATH`。判据：ToR 独占 32 位私有 ASN，同 Pod Spine 共享同一 ASN；禁配 `allowas-in` 与 `dampening`，`advertisement-interval` 为 `0`。
- [ ] **8. 计划内变更执行 `GSHUT`（`65535:0`）排空**：维护前配 `bgp graceful-shutdown` 打标 `65535:0`，确认上游 `LocPrf` 降至 `0`。判据：`sar -n DEV 1 5` 确认接口吞吐 `< 1 Mbps` 后再停进程或拔纤。
- [ ] **9. 核验 Graceful Restart 与 `C-bit` 独立性**：跑 `vtysh -c "show bgp neighbor <peer>" | grep -i "Graceful Restart"`。判据：协商 `120 s` GR 保活，BFD 运行于独立 `bfdd` 或硬件 ASIC（`C-bit = 1`）。
- [ ] **10. 诊断跨层 ECMP 哈希极化**：拉取同台 Spine 全部上联 `ethtool -S <port>`。判据：数千活跃流下各口利用率极差 `< 15%`；若单口近 `100%` 而余口近 `0%`，立即打散跨层同构 Hash Seed 与偏移。
- [ ] **11. 区分大象流生日碰撞**：总流数少而单口拥塞时，跑 `tcpdump -ni <iface> -c 5000 -nn` 统计五元组。判据：16 路 ECMP 跑 8 条大象流碰撞率 `87.92%`；确认开启 `fib_multipath_hash_policy=1` 与 `auto_flowlabels=1`，大流拆分子流或用包喷洒（见 [NET-20](./20-gpu-fabric-sre.md)）。
- [ ] **12. 巡检光功率与 Uncorrected FEC**：闪断口跑 `ethtool -m <iface>` 与 `ethtool --show-fec <iface>`。判据：收光高于告警线 `>= 3 dB`，Uncorrected FEC 增量为 `0`；10 秒闪断超 5 次由单口 Link Flap `err-disable` 隔离。

## 延伸阅读

- [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：RIB/FIB 最长前缀匹配、`rp_filter=2` 与弹性哈希桶。
- [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：两级与三级 Clos 拓扑算术及故障域模型。
- [NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md)：在 eBGP Underlay 之上叠加 BGP EVPN 与硬件卸载。
- [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：公网 DFZ 路由泄露防御、RPKI 与跨地域 Anycast。
- [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md) 与 [SRE-RunBook · 流量调度与故障切换](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)：Cilium/Calico BGP 容器网络与切流流程。

## 参考文献

[1] Petr Lapukhov, Ariff Premji & Jon Mitchell. Use of BGP for Routing in Large-Scale Data Centers. RFC 7938 (2016) [https://datatracker.ietf.org/doc/html/rfc7938](https://datatracker.ietf.org/doc/html/rfc7938)

[2] Yakov Rekhter, Tony Li & Susan Hares (Eds.). A Border Gateway Protocol 4 (BGP-4). RFC 4271 (2006) [https://datatracker.ietf.org/doc/html/rfc4271](https://datatracker.ietf.org/doc/html/rfc4271)

[3] John Moy. OSPF Version 2. RFC 2328 (1998) [https://datatracker.ietf.org/doc/html/rfc2328](https://datatracker.ietf.org/doc/html/rfc2328)

[4] Jon Mitchell. Autonomous System (AS) Reservation for Private Use. RFC 6996 (2013) [https://datatracker.ietf.org/doc/html/rfc6996](https://datatracker.ietf.org/doc/html/rfc6996)

[5] Quaizar Vohra & Enke Chen. BGP Support for Four-Octet Autonomous System (AS) Number Space. RFC 6793 (2012) [https://datatracker.ietf.org/doc/html/rfc6793](https://datatracker.ietf.org/doc/html/rfc6793)

[6] Francois Le Faucheur & Eric Rosen. Advertising IPv4 Network Layer Reachability Information with an IPv6 Next Hop. RFC 5549 (2009) [https://datatracker.ietf.org/doc/html/rfc5549](https://datatracker.ietf.org/doc/html/rfc5549)

[7] Stephane Litkowski, Swadesh Agrawal, Krishna Muddenahally Ananthamurthy & Keyur Patel. Advertising IPv4 Network Layer Reachability Information (NLRI) with an IPv6 Next Hop. RFC 8950 (2020) [https://datatracker.ietf.org/doc/html/rfc8950](https://datatracker.ietf.org/doc/html/rfc8950)

[8] Thomas Narten, Erik Nordmark, William Simpson & Hesham Soliman. Neighbor Discovery for IP version 6 (IPv6). RFC 4861 (2007) [https://datatracker.ietf.org/doc/html/rfc4861](https://datatracker.ietf.org/doc/html/rfc4861)

[9] Alexey Andreyev. Introducing data center fabric, the next-generation Facebook data center network. Meta Engineering Blog (2014) [https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)

[10] Dinesh G. Dutt. BGP in the Data Center. O'Reilly Media (2017) [https://www.oreilly.com/library/view/bgp-in-the/9781491983416/](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)

[11] David Thaler & Christian Hopps. Multipath Issues in Unicast and Multicast Next-Hop Selection. RFC 2991 (2000) [https://datatracker.ietf.org/doc/html/rfc2991](https://datatracker.ietf.org/doc/html/rfc2991)

[12] Christian Hopps. Analysis of an Equal-Cost Multi-Path Algorithm. RFC 2992 (2000) [https://datatracker.ietf.org/doc/html/rfc2992](https://datatracker.ietf.org/doc/html/rfc2992)

[13] Shane Amante, Brian Carpenter, Sheng Jiang & Jarno Rajahalme. IPv6 Flow Label Specification. RFC 6437 (2011) [https://datatracker.ietf.org/doc/html/rfc6437](https://datatracker.ietf.org/doc/html/rfc6437)

[14] Dave Katz & Dave Ward. Bidirectional Forwarding Detection (BFD). RFC 5880 (2010) [https://datatracker.ietf.org/doc/html/rfc5880](https://datatracker.ietf.org/doc/html/rfc5880)

[15] Dave Katz & Dave Ward. Generic Application of Bidirectional Forwarding Detection (BFD). RFC 5882 (2010) [https://datatracker.ietf.org/doc/html/rfc5882](https://datatracker.ietf.org/doc/html/rfc5882)

[16] Srihari Sangli, Enke Chen, Rex Fernando, John Scudder & Yakov Rekhter. Graceful Restart Mechanism for BGP. RFC 4724 (2007) [https://datatracker.ietf.org/doc/html/rfc4724](https://datatracker.ietf.org/doc/html/rfc4724)

[17] Pierre Francois, Bruno Decraene, Cristel Pelsser, Keyur Patel & Clarence Filsfils. Graceful BGP Session Shutdown. RFC 8326 (2018) [https://datatracker.ietf.org/doc/html/rfc8326](https://datatracker.ietf.org/doc/html/rfc8326)

[18] Vijay Gill, John Heasley, David Meyer, Pekka Savola (Ed.) & Carlos Pignataro. The Generalized TTL Security Mechanism (GTSM). RFC 5082 (2007) [https://datatracker.ietf.org/doc/html/rfc5082](https://datatracker.ietf.org/doc/html/rfc5082)

[19] FRRouting Project. FRR User Guide: BGP Documentation [https://docs.frrouting.org/en/latest/bgp.html](https://docs.frrouting.org/en/latest/bgp.html)

[20] Cilium Authors. Cilium BGP Control Plane Documentation (2025) [https://docs.cilium.io/en/stable/network/bgp-control-plane/bgp-control-plane/](https://docs.cilium.io/en/stable/network/bgp-control-plane/bgp-control-plane/)

[21] Tom Strickx & Jeremy Hartman. Cloudflare outage on June 21, 2022. Cloudflare Blog (2022) [https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/)

---

上一篇：[NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md) · [目录](./README.md) · 下一篇：[NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md)


