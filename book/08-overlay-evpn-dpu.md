# NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU

> 多租户云与容器机房无法在三层 Clos 物理网上直接拉通二层广播域，工程上采用 VXLAN（UDP `4789`）或 GENEVE（UDP `6081`）把 `16,777,216` 个隔离域架在单跳 eBGP Underlay 之上。源 VTEP 将内层五元组哈希注入外层 UDP 源端口（`49152–65535`）打散 Spine-Leaf ECMP，BGP EVPN（Type-2/3/5）用路由通告与本地 ARP 抑制取代数据面泛洪学习，再借网卡硬件隧道分段卸载（TSO/GRO）与独立 SmartNIC/DPU 将宿主机虚拟交换 CPU 损耗压到 `0` 核。
>
> 本篇从多租户 VLAN 与 MAC 表上限出发，依次拆解 VXLAN/GENEVE 封装开销与外层哈希熵、网卡隧道分段卸载、MP-BGP EVPN 控制面与对称 IRB、OVS 到 SmartNIC/DPU 卸载演进，以及内外层四观测点双抓包与重复 MAC 冻结排障。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **Overlay 用 24 位 VNI 突破 4094 个 VLAN 限制，把十万级租户 MAC 同物理交换机解耦**。IEEE 802.1Q 仅有 12 位 VLAN ID（可用值 `1–4094`）[[7]](https://standards.ieee.org/ieee/802.1Q/10323/)；VXLAN 与 GENEVE 引入 24 位 VNI，提供 $`2^{24} = 16{,}777{,}216`$（约 `1678` 万）个隔离域[[1]](https://datatracker.ietf.org/doc/html/rfc7348)，使物理 Spine-Leaf 交换机仅维护数千条 VTEP Loopback `/32` 路由[[8]](https://datatracker.ietf.org/doc/html/rfc7364)。
- **VXLAN 固定占用 50 B 外层头，必须靠外层 UDP 源端口注入内层五元组熵才能用满 ECMP**。在 `1500 B` 标准物理链路上，IPv4 VXLAN 将内层 MTU 压至 `1450 B`、TCP MSS 压至 `1410 B`，有效载荷率降至 `91.68%`；IPv6 外层或带 `20 B` TLV 的 GENEVE 开销达 `70 B`，载荷率 `90.38%`[[2]](https://datatracker.ietf.org/doc/html/rfc8926)。源 VTEP 须按内层五元组哈希填充外层 UDP 源端口（`49152–65535`），否则整对 VTEP 流量会极化到单根 Spine 物理口。
- **GENEVE（UDP `6081`）靠变长 TLV 承载安全与遥测元数据，而网卡隧道卸载决定线速下限**。GENEVE 可在变长 TLV 中嵌入逻辑端口与网关上下文，支撑 OVN 分布式 ACL 与 AWS Gateway Load Balancer 透明引流[[15]](https://www.ovn.org/support/dist-docs/ovn-architecture.7.pdf) [[17]](https://aws.amazon.com/blogs/networking-and-content-delivery/integrate-your-custom-logic-or-appliance-with-aws-gateway-load-balancer/)。但若未开启网卡 `tx-udp_tnl-segmentation` 卸载，内核回退软件分段（GSO）会在高带宽单流下引发吞吐跌落[[11]](https://docs.kernel.org/networking/segmentation-offloads.html)。
- **BGP EVPN 用控制面增量路由取代数据面泛洪，对称 IRB 消除接入层表项膨胀**。MP-BGP EVPN（`AFI 25 / SAFI 70`）通过 Type-2 路由同步主机 `MAC + IP` 并启用本地 ARP 代答抑制，通过 Type-3 路由构建头端复制列表，再借绑定独立 `L3 VNI` 的对称 IRB 与 Type-5 前缀路由，让每台 Leaf 仅按需加载本柜活跃子网[[3]](https://datatracker.ietf.org/doc/html/rfc7432) [[6]](https://datatracker.ietf.org/doc/html/rfc9135)。
- **软交换 CPU 开销推动数据面从 OVS 走向 SmartNIC/DPU 硬件隔离，排障须沿四个观测点双层抓包**。OVS 遭遇端口扫描或短连接风暴会穿透 Megaflow 缓存并占满宿主机核心[[9]](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/pfaff)。AWS Nitro、Google Titanium 等硬件卸载体系将虚拟网络、存储 I/O 与传输加密下沉至专用卸载处理器，把宿主机网络 CPU 开销压至接近 `0` 核[[16]](https://docs.aws.amazon.com/whitepapers/latest/security-design-of-aws-nitro-system/the-nitro-system.html) [[18]](https://cloud.google.com/docs/security/titanium-hardware-security-architecture)。排障时物理口直滤租户 IP 必得 `0` 包，须过滤 `udp port 4789` 或 `6081` 并加 `-vvv` 解码。

本文在 [NET-06](./06-clos-topology.md) 与 [NET-07](./07-dc-bgp-bfd.md) 三层网络之上，按四个网络运维维度剖析虚拟化层。连通与寻址解析 24 位 VNI 隔离、对称 IRB 网关与 EVPN Type-2/5 寻址；容量与排队核算 `50 B / 70 B` 封装开销、外层源端口 ECMP 散列与网卡硬件分段吞吐上限；故障域与收敛拆解 ARP 抑制半径、EVPN 重复 MAC 冻结（`180 s` 内 `5` 次跳变）与 Underlay `150 ms` BFD 绕行；可观测与排查建立虚拟口、流表、隧道口与物理口四点抓包及计数器核验规程。

![Overlay 把 1678 万租户域架在纯三层 ECMP 底座上](assets/08-overlay-evpn-dpu/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · Overlay 动因 | 为什么纯三层 Clos 不能直接挂十万虚机？VLAN 与 ToR MAC 表卡在哪？ | IEEE 802.1Q (`4094`)、RFC 7364 | `bridge vlan`、`ip link show` |
| 第 2 章 · VXLAN 与 GENEVE | 为什么内层大包挂死？整条隧道为何钉死单根 Spine？`25G` 吞吐为何剩 `4.5G`？ | RFC 7348 (`4789`)、RFC 8926 (`6081`)、隧道 TSO | `ip -d link`、`ethtool -k` |
| 第 3 章 · BGP EVPN 控制面 | 不跑底层组播怎样学远端 MAC？跨柜 ARP 广播与跨子网路由怎样收敛？ | RFC 7432、RFC 8365、RFC 9135 对称 IRB | `vtysh -c "show bgp l2vpn evpn"` |
| 第 4 章 · OVS 到 DPU 卸载 | 端口扫描为何打满宿主机 `ovs-vswitchd`？云厂商怎样用 DPU 腾出全部物理核？ | NSDI'15 Megaflow、Switchdev、Nitro/Titanium | `ovs-appctl dpctl/dump-flows`、`tc filter` |
| 第 5–6 章 · 双抓包与 Runbook | 物理网卡抓不到租户包怎么办？虚机克隆引发间歇断网怎么定位？ | 双层 `tcpdump -vvv`、MAC Mobility 冻结 | `tcpdump`、`bridge fdb show`、`nstat` |

## 第 1 章 · 为什么多租户与跨机架迁移逼出 Overlay 网络

在三层 Spine-Leaf 物理网上叠加隧道封装，根源在于多租户隔离与跨柜弹性漂移超出了传统二层交换机硬件的物理边界。

### 1.1 4094 个 VLAN 上限与接入交换机 10 万级 MAC 表溢出泛洪

传统机房依赖 IEEE 802.1Q 标签切分广播域[[7]](https://standards.ieee.org/ieee/802.1Q/10323/)。802.1Q 帧头的 VLAN Identifier（VID）仅 `12 bit`，扣除保留值 `0x000` 与 `0xFFF` 后，全网可用 VLAN 严格封顶于：

$$N_{\text{VLAN}} = 2^{12} - 2 = 4094$$

在承载数千租户、每租户再分多级安全子网的云机房中，`4094` 个网段起步即枯竭[[8]](https://datatracker.ietf.org/doc/html/rfc7364)。即使套用双层标签 QinQ（802.1ad），汇聚与核心交换机仍须感知租户广播域，每次增删子网都要跨柜刷写 Trunk 放行表，变更半径横跨全网。

关键的约束还落在交换机 ASIC 的硬件二层转发表（MAC Table）容量。`1,000` 柜机房若部署 `2,000` 台宿主机、每机运行 `50–100` 个虚机或容器 Pod，全网活跃 MAC 立即突破 `10` 万至 `20` 万级[[8]](https://datatracker.ietf.org/doc/html/rfc7364)。主流浅缓冲 ToR 分配给硬件 MAC 表的片上 SRAM 仅容纳 `32K–128K` 条目，受 Cuckoo Hashing 桶冲突限制，安全水位常低于 `70%`。一旦二层域跨柜拉通，溢出硬件表的新目的 MAC 帧将全部退化为未知单播泛洪（Unknown Unicast Flooding），把高带宽单播流复制发往同 VLAN 所有端口，在数毫秒内占满机房链路。

### 1.2 三层 Spine-Leaf 物理网络与跨机架热迁移（IP Mobility）的矛盾

如 [NET-06](./06-clos-topology.md) 与 [NET-07](./07-dc-bgp-bfd.md) 所述，现代机房为根除 STP 阻塞与广播风暴，物理层已全面转向纯三层 Clos Spine-Leaf：每台 ToR 独占三层子网，向上经 `16/64` 路单跳 eBGP ECMP 互联，配合硬件 BFD 在 `150 ms` 内收敛。

然而物理层按机柜锁死子网后，上层算力池却要求打破机柜边界：
1. **跨机柜无损热迁移（Live Migration）**：宿主机维护时，承载长连接的虚机需从柜 1 迁往柜 80 且保持 IP 与 MAC 不变，否则存量 TCP 会话立即断连。若把十万级虚机/Pod 的 `/32` 路由直接灌入物理 Underlay，高频启停会让 Spine 的 BGP 与硬件 FIB 陷入持续震荡。
2. **多租户重叠私网地址（Overlapping IP）**：不同租户常在各自 VPC 内同时使用 `10.0.1.0/24` 乃至相同主机 IP；在数千台物理 Spine 上同步维护数万个租户 VRF 同样超出硬件上限[[8]](https://datatracker.ietf.org/doc/html/rfc7364)。

### 1.3 Underlay 与 Overlay 解耦：边缘封装换取核心极简

Overlay 架构将“物理拓扑极简稳定”与“逻辑拓扑多租户弹性”拆入上下两层[[1]](https://datatracker.ietf.org/doc/html/rfc7348)：

- **物理承载层（Underlay）**：由物理 ToR、Spine 与 Super-Spine 组成，仅运行单跳 eBGP 与 ECMP。物理网不感知租户 MAC、私网 IP 或安全组，FIB 表仅维护全机房数千个虚拟隧道端点（VTEP）的 Loopback `/32`（或机柜 `/24`）路由。单纤故障由底层 `150 ms` BFD 切向其余 `15` 条健康 Spine 路径，对上层透明。
- **虚拟叠加层（Overlay）**：将 VTEP 推向网络边缘。它既可落在接入交换机 ASIC（Hardware VTEP，常见于裸金属混布 EVPN 集群），也可落在宿主机内核、OVS、eBPF 及独立 SmartNIC/DPU（Host VTEP，常见于公有云 VPC 与容器 CNI）[[4]](https://datatracker.ietf.org/doc/html/rfc8365) [[14]](https://docs.cilium.io/en/stable/network/concepts/routing/)。源 VTEP 为租户原始帧压入以目的 VTEP IP 为外层目的地的 UDP/IP 头，穿越三层 Clos 到达对端后解封还原。

## 第 2 章 · VXLAN 与 GENEVE 封装解剖：50 字节代价、外层 UDP 源端口熵与网卡卸载

选用 UDP 作为数据中心 Overlay 外层载体（MAC-in-UDP）直击两项工程需求：商用交换机 ASIC 原生支持按外层 IP + UDP 四元组执行线速 ECMP 散列；UDP 无连接无重传，避免了 TCP-over-TCP 拥塞控制互搏[[1]](https://datatracker.ietf.org/doc/html/rfc7348) [[2]](https://datatracker.ietf.org/doc/html/rfc8926)。

### 2.1 VXLAN 逐字节拆解与 MTU / MSS 有效载荷算术（RFC 7348）

RFC 7348 标准化的 VXLAN 使用 IANA 标准外层 UDP 目的端口 `4789`[[1]](https://datatracker.ietf.org/doc/html/rfc7348)。Linux 内核为兼容早期实现至今默认 `8472`，建口须显式指定 `dstport 4789`[[10]](https://docs.kernel.org/networking/vxlan.html)。租户内层帧进入 IPv4 VXLAN 隧道时，会占用外层 IP MTU 配额中的 `50 B`：

1. **VXLAN 头（`8 B`）**：`1 B` Flags（`0x08`，`I` 位置 `1` 表示合法 VNI）+ `3 B` 保留位 + `24 bit` VNI（支持 `16,777,216` 个隔离段）+ `1 B` 保留位[[1]](https://datatracker.ietf.org/doc/html/rfc7348)。
2. **外层 UDP 头（`8 B`）**：`2 B` 动态源端口 + `2 B` 目的端口 `4789` + `2 B` 长度 + `2 B` 校验和。
3. **外层 IPv4 头（`20 B`）**：源目地址为两端 VTEP IP，协议号 `17`。RFC 7348 第 4.3 节规定 VTEP 自身不得对 VXLAN 报文分片；若中间路由器因帧长超限分片，目的 VTEP 可静默丢弃这些分片，因此工程上须预留足够 Underlay MTU 避免分片[[1]](https://datatracker.ietf.org/doc/html/rfc7348)。
4. **内层以太网头（`14 B`，无内层 VLAN）**：VXLAN 封装完整内层二层帧（剥除原始 `4 B` FCS），故挤占外层 `1500 B` IP MTU 的开销合计为 $`20 + 8 + 8 + 14 = 50\text{ B}`$。

用 `tools/arith.py` 复算不同 Underlay MTU 与封装组合的内层可用尺寸及物理线速有效载荷率。其中物理线路帧开销共 `38 B`（`14 B` 外层 L2 头 + `4 B` FCS + `8 B` 前导码 + `12 B` IFG）：

```bash
$ python3 tools/arith.py mtu 1500 0     # 原生 IPv4 基线 (0 B 封装)
inner MTU 1500 B, TCP MSS 1460 B, wire payload efficiency 94.93%
$ python3 tools/arith.py mtu 1500 50    # IPv4 VXLAN / 基础无选项 GENEVE (50 B)
inner MTU 1450 B, TCP MSS 1410 B, wire payload efficiency 91.68%
$ python3 tools/arith.py mtu 1500 70    # IPv6 外层 VXLAN / 带 20 B TLV 的 GENEVE (70 B)
inner MTU 1430 B, TCP MSS 1390 B, wire payload efficiency 90.38%
$ python3 tools/arith.py mtu 9000 50    # 9000 B 巨型帧底座下的 IPv4 VXLAN
inner MTU 8950 B, TCP MSS 8910 B, wire payload efficiency 98.58%
```

若底层改用 IPv6 外层（`40 B` 替代 `20 B`）或 GENEVE 挂载 `20 B` TLV，封装头涨至 `70 B`，`1500 B` Underlay 下内层 MTU 降至 `1430 B`、MSS 降至 `1390 B`（有效载荷率 `90.38%`）。因此新建机房 Underlay 强烈建议端到端开启 `9000 B` 巨型帧：既允许租户内层保持标准 `1500 B` 免除 PMTUD 黑洞，也支持高性能集群开放 `8950 B` 内层 MTU（`8910 B` MSS，载荷率 `98.58%`）。

![VXLAN 吃掉 50 B 外层头，1500 B 链路内层 MSS 降至 1410 B](assets/08-overlay-evpn-dpu/fig-02.svg)

### 2.2 外层 UDP 源端口哈希熵：避免整对 VTEP 极化到单根 Spine

物理 Spine/ToR ASIC 默认只解析外层五元组执行 ECMP 选路。对同一对宿主机（`VTEP-1` 与 `VTEP-2`）承载的成百上千条容器流而言，外层源 IP、外层目的 IP、协议号 `17` 与目的端口 `4789` 四个字段全部恒定。一旦错误实现将外层 UDP 源端口也填成常量（如固定 `4789`），无论内层流 A（`10.0.1.5:51204 -> 10.0.2.8:443`）与流 B（`10.0.1.9:53810 -> 10.0.2.12:8080`）如何并发，外层五元组都完全相同。整条隧道 `100%` 流量将集中在单台 `Spine-3` 物理口上溢出丢包，其余 `15` 路等价链路闲置为 `0%`。

RFC 7348 第 5 节与 RFC 8926 第 3.3 节建议源 VTEP 提取内层报头（如五元组）计算哈希填入外层 UDP 源端口。其中 VXLAN 推荐落在 IANA 动态端口范围 `49152–65535`（共 `16,384` 个离散值），而 GENEVE 允许使用整个 `16 bit` 端口空间以最大化熵[[1]](https://datatracker.ietf.org/doc/html/rfc7348) [[2]](https://datatracker.ietf.org/doc/html/rfc8926)：

$$\text{Outer UDP Sport} = 49152 + \left(\text{Hash}(\text{Inner 5-Tuple}) \bmod 16384\right)$$

借此，同属 `VNI 10010` 的流 A 映射为外层源端口 `54321` 走哈希桶 `#1`（`Spine-1`），流 B 映射为 `61088` 走哈希桶 `#2`（`Spine-2`），而单条 TCP 连接内部所有包外层源端口恒定，避免因 ECMP 多路径散列引发乱序[[1]](https://datatracker.ietf.org/doc/html/rfc7348) [[2]](https://datatracker.ietf.org/doc/html/rfc8926)。需注意，即便源端口熵分布均匀，`16` 路 ECMP 并发跑 `8` 条大象流时，至少两条撞入同路的生日碰撞概率仍达 `87.92%`（`tools/arith.py ecmp 16 8`）。

![外层 UDP 源端口注入内层五元组哈希，避免整条隧道钉死单链路](assets/08-overlay-evpn-dpu/fig-03.svg)

### 2.3 GENEVE（RFC 8926）：变长 TLV 元数据驱动云原生与安全网关

VXLAN 的定长 `8 B` 头无法携带扩展上下文。2020 年 IETF 发布 GENEVE（RFC 8926，UDP 目的端口 `6081`）作为统一继任标准[[2]](https://datatracker.ietf.org/doc/html/rfc8926)。其基础头同样为 `8 B`（无选项时总开销同为 `50 B`）。首字节含 `6 bit` `Opt Len`，以 `4 B` 为单位，最多挂载 $`63 \times 4 = 252\text{ B}`$ 变长 TLV，芯片乘 4 即可跳过选项直达内层头。第 2 字节含 `O`（OAM 帧）与 `C`（关键选项位，收端不识带 `C=1` 的选项必须丢包以防绕过安全策略），后接 IEEE EtherType（如 `0x6558` 以太网帧）与 `24 bit` VNI[[2]](https://datatracker.ietf.org/doc/html/rfc8926)。

变长 TLV 由 `16 bit` Option Class、`8 bit` Type、`3 bit` 保留位、`5 bit` Length（以 `4 B` 为单位）与 Value 组成，支撑了多类云原生与安全网关架构：
1. **Cilium**：在 VXLAN（默认 `8472`）与 GENEVE（`6081`）隧道头中均通过 24 位隧道 ID（VNI）传递源安全身份（Security Identity），避免目的节点重复查表。当启用基于 GENEVE 的 DSR（Direct Server Return）时，则利用 GENEVE 选项承载服务端点元数据[[14]](https://docs.cilium.io/en/stable/network/concepts/routing/)。
2. **OVN**：在 TLV（Class `0x0102`）中传递逻辑入/出口端口元数据，跨机接力执行分布式 ACL[[15]](https://www.ovn.org/support/dist-docs/ovn-architecture.7.pdf)。
3. **AWS Gateway Load Balancer（GWLB）**：通过 AWS TLV（Class `0x0108`）携带 GWLBE 端点 ID（Type 1）、Attachment ID（Type 2）与 32 位 Flow Cookie（Type 3），将租户流量透明引流至第三方防火墙集群[[17]](https://aws.amazon.com/blogs/networking-and-content-delivery/integrate-your-custom-logic-or-appliance-with-aws-gateway-load-balancer/)。

### 2.4 网卡隧道分段卸载：关闭硬件 TSO 为何让 25G 吞吐跌至 4.5 Gbps

Linux 靠硬件 TSO/GRO 让协议栈一次下发接近 `64 KiB`（IPv4 报文总长上限 `65,535 B`）的超大逻辑包交由网卡切分[[11]](https://docs.kernel.org/networking/segmentation-offloads.html)。但套上 VXLAN/GENEVE 后，缺乏隧道卸载能力的网卡只认得外层 UDP 包而无法分段，迫使内核回退纯软件 GSO：在软中断里将每个 `64 KiB` 包按 `1410 B` MSS 切成 `46` 个 `sk_buff`，逐包拷贝 `50 B` 外层头并软算校验和。

在 `25 Gbps`（`25.0 Gbps` 线速）单流对比下差距明显：
- **全关隧道卸载**（软切分 `46` 包 / `64 KiB`）：`ksoftirqd` 占满单核，单流吞吐跌至约 `4.5 Gbps`（示意基准，损失逾八成）。
- **仅开外层校验和，缺 `tx-udp_tnl-segmentation`**：软件分段拷贝仍在，吞吐卡在约 `9.2 Gbps`（示意基准）。
- **开启硬件 VXLAN TSO/GRO（`1500 B` 物理 MTU）**：网卡硬件完成外层 IPv4 ID / 校验和更新及内层 TCP 序列号递增与切分[[11]](https://docs.kernel.org/networking/segmentation-offloads.html)，有效吞吐理论上限为 $`25 \times 91.68\% = \mathbf{22.92\text{ Gbps}}`$。
- **硬件 TSO/GRO + `9000 B` 巨型帧（`8950 B` 内层）**：吞吐逼近线速极限 $`25 \times 98.58\% = \mathbf{24.65\text{ Gbps}}`$。

![关闭网卡隧道 TSO 卸载会让 25G VXLAN 单流吞吐跌去八成](assets/08-overlay-evpn-dpu/fig-06.svg)

投产前须用 `ethtool -k eth0 | grep -E "udp_tnl|udp-tunnel"` 确认 `tx-udp_tnl-segmentation` 与 `tx-udp_tnl-csum-segmentation` 为 `on`。对不支持协议无关卸载的网卡，还应开启 `rx-udp_tunnel-port-offload` 以支持收包解析与内层校验和卸载[[10]](https://docs.kernel.org/networking/vxlan.html) [[11]](https://docs.kernel.org/networking/segmentation-offloads.html)。

## 第 3 章 · BGP EVPN 控制面：把泛洪学习改成路由通告

VXLAN 与 GENEVE 只规定了数据面封装格式，而“源 VTEP 如何获知租户目的 MAC/IP 位于哪台远端 VTEP 背后”必须由控制面解决。

### 3.1 为什么数据面泛洪学习与底层 IP 组播在百柜以上失灵

初代 VXLAN（RFC 7348 第 4 节）沿用了二层交换机的纯数据面 Flood-and-Learn 思路[[1]](https://datatracker.ietf.org/doc/html/rfc7348)：将每个 VNI 映射到底层物理网的一个 IP 组播组（如 `239.1.1.100`）；未知单播与广播 ARP 被封入外层组播包跨网泛洪，由订阅该组的远端 VTEP 解封并反向学习源 MAC 与源 VTEP 的映射。

这套方案在大规模机房面临两项制约。第一，原本只跑极简 eBGP 的物理 Spine-Leaf 被迫开启 PIM-SM、IGMP 与 RP 选举，浅缓冲交换机维护海量 `(S, G)` 组播表项容易因拓扑抖动断流[[4]](https://datatracker.ietf.org/doc/html/rfc8365) [[8]](https://datatracker.ietf.org/doc/html/rfc7364)。第二，即便改用无组播头端复制，只要不拦截广播 ARP，千台宿主机子网每秒的 ARP 广播噪声仍会被全网放大数千倍。

基于标准路由协议的数据中心常在既有 BGP 会话上启用多协议扩展 MP-BGP EVPN（`AFI 25` L2VPN / `SAFI 70` EVPN）。该框架由 RFC 7432 奠定[[3]](https://datatracker.ietf.org/doc/html/rfc7432)，经 RFC 8365 适配至 VXLAN/NVGRE 等隧道：其中 VXLAN 对应 BGP 封装扩展团体 `0x030c:0:8`，GENEVE 的增量适配则由后续规范补充[[4]](https://datatracker.ietf.org/doc/html/rfc8365) [[13]](https://docs.frrouting.org/en/latest/evpn.html)。

### 3.2 EVPN 三类核心路由：Type-2 ARP 抑制、Type-3 头端复制与 Type-5 前缀互通

EVPN 复用 TCP `179` 会话增量同步端点状态，核心由三类 NLRI 路由协同工作[[3]](https://datatracker.ietf.org/doc/html/rfc7432) [[4]](https://datatracker.ietf.org/doc/html/rfc8365) [[5]](https://datatracker.ietf.org/doc/html/rfc9136)：

- **Route Type 2（MAC/IP 通告路由，RFC 7432 第 7.2 节）**：当柜 2 的 `VM-B`（`10.1.10.22`、`MAC-B`）上线或迁移发出免费 GARP 时，直连 `Leaf-2 VTEP` 立即向 Spine 路由反射器（RR）发布携带 `(VNI 10010, MAC-B, 10.1.10.22, NextHop = Leaf-2)` 的 Type-2 `UPDATE`[[3]](https://datatracker.ietf.org/doc/html/rfc7432)。柜 1 的 `Leaf-1 VTEP` 接收后同步预置本地 FDB 表与邻居抑制缓存。当柜 1 的 `VM-A`（`10.1.10.11`）广播询问 `10.1.10.22` 的 ARP 时，`Leaf-1` 开启的 ARP 抑制（ARP Suppression / ND Suppression）拦截广播并在本柜单播代答 `MAC-B`，基本消除已学习主机的跨柜 ARP 广播流量[[3]](https://datatracker.ietf.org/doc/html/rfc7432) [[13]](https://docs.frrouting.org/en/latest/evpn.html)。
- **Route Type 3（IMET 路由，自动构建 BUM 头端复制列表）**：针对 DHCP 广播或首次访问静默主机等残余 BUM（Broadcast, Unknown-unicast, Multicast）帧，每台激活 `VNI 10010` 的 VTEP 自动发布一条携带自身 IP 与 `Ingress Replication` 属性的 Type-3 路由[[3]](https://datatracker.ietf.org/doc/html/rfc7432)。同 VNI 节点据此自动拼出精确的头端单播复制列表，从而通过 Ingress Replication 与 Type-3 路由消除物理网组播依赖[[4]](https://datatracker.ietf.org/doc/html/rfc8365)。
- **Route Type 5（纯三层 IP 前缀路由，RFC 9136）**：用于传递 `/24` 容器子网、VPC 汇总路由或 Border Leaf 外部默认路由，解耦具体主机 MAC，直接将 IP 前缀绑定至租户专属三层 `L3 VNI` 与网关 Router MAC[[5]](https://datatracker.ietf.org/doc/html/rfc9136)。

![EVPN Type-2 路由提前同步 MAC/IP，本地 VTEP 代答拦截跨柜 ARP](assets/08-overlay-evpn-dpu/fig-04.svg)

当 `VM-B` 在线热迁移至新机柜发出 GARP 时，新 VTEP 通告的 Type-2 路由会在 MAC Mobility 扩展团体（RFC 7432 第 7.7 节）中将序列号加 `1`；全网节点据此毫秒级刷新下一跳并撤回旧路径，免等 `300 s` 网桥老化[[3]](https://datatracker.ietf.org/doc/html/rfc7432)。

### 3.3 分布式任播网关与跨子网路由：为什么生产应选对称 IRB（RFC 9135）

为消除跨子网流量绕行核心网关的发卡弯，EVPN 在所有接入 Leaf 上部署分布式任播网关（Anycast Gateway）。同子网各台 Leaf 的 SVI 接口共享相同的网关 IP 与虚拟网关 MAC，虚机无论漂移至何处均在第一跳本柜 Leaf 就地查路由[[6]](https://datatracker.ietf.org/doc/html/rfc9135) [[13]](https://docs.frrouting.org/en/latest/evpn.html)。

第一跳查表后的跨柜转发，RFC 9135 区分了两种 IRB（Integrated Routing and Bridging）模型[[6]](https://datatracker.ietf.org/doc/html/rfc9135)：
1. **非对称 IRB（Bridge → Route → Bridge）**：源 `Leaf-1` 直接在本地跨入目的子网完成三层路由与 ARP 解析，用目的二层 `L2 VNI` 封包发往 `Leaf-2` 二层桥接交付。弊端是每台 Leaf 必须全量预配所有租户的全部子网 VNI（即便本柜无该子网虚机），导致接入交换机 ARP/MAC 表被迫容纳全网十万级条目，且无法原生对接 Type-5 纯三层前缀。
2. **对称 IRB（Bridge → Route → Route → Bridge）**：为每个租户 VRF 分配独立三层 `L3 VNI`（如 `90001`）。源 `Leaf-1` 查租户 VRF 路由后统一用 `L3 VNI 90001` 封装发往 `Leaf-2`；`Leaf-2` 解封后在本地 VRF 再查一次三层路由，最后在直连目的子网桥接送达[[6]](https://datatracker.ietf.org/doc/html/rfc9135)。对称 IRB 让每台 Leaf 仅按需加载本机柜活跃的二层 VNI，将交换机 SRAM/TCAM 消耗严格收敛于本柜直连规模。

![对称 IRB 引入专用 L3 VNI，让每台 Leaf 仅按需加载本地子网](assets/08-overlay-evpn-dpu/fig-05.svg)

Linux + FRRouting 生产节点的对称 IRB 与 ARP 抑制核心配置如下。注意应配 `nolearning` 关闭数据面自学习，防止伪造源 MAC 污染 EVPN 转发表[[13]](https://docs.frrouting.org/en/latest/evpn.html)：

```bash
# Linux 内核创建租户 VRF (表 1001)、三层 L3 VNI 90001，以及开启 ARP 抑制的二层 VNI 10010
ip link add vrf-prod type vrf table 1001 && ip link set vrf-prod up
ip link add vxlan90001 type vxlan id 90001 local 10.255.0.11 dstport 4789 nolearning
ip link set vxlan90001 master br-l3vni && ip link set vxlan90001 up
ip link add vxlan10010 type vxlan id 10010 local 10.255.0.11 dstport 4789 nolearning
ip link set vxlan10010 master br10010 && ip link set vxlan10010 up
bridge link set dev vxlan10010 neigh_suppress on learning off

# FRR (/etc/frr/frr.conf) 激活 EVPN 并发布 Type-2 与 Type-5 路由
vrf vrf-prod
 vni 90001
exit-vrf
router bgp 4200001011
 address-family l2vpn evpn
  neighbor SPINE_FABRIC activate
  advertise-all-vni
  advertise-svi-ip
 exit-address-family
router bgp 4200001011 vrf vrf-prod
 address-family l2vpn evpn
  advertise ipv4 unicast
 exit-address-family
```

## 第 4 章 · 从软交换（OVS）到 SmartNIC / DPU 硬件卸载

当 VTEP 下沉至成千上万台计算宿主机（公有云 VPC 与 Kubernetes CNI 的主流形态）时，核心矛盾从“交换机表项溢出”转向了“宿主机算力 CPU 核被虚拟交换与安全策略大量吞噬”。主机虚拟网络为此走过了四代演进。

### 4.1 软交换 CPU 税：OVS Megaflow 穿透风暴与 DPDK 轮询核开销

第 1 代（`2009` 年）Linux Bridge 与早期 Open vSwitch（OVS）将完整策略流水线放在用户态 `ovs-vswitchd`（慢路径），内核模块仅存精确五元组微流缓存[[9]](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/pfaff)。新连接首包未命中即触发 Netlink Upcall 陷入用户态查表。

Pfaff 等人在 USENIX NSDI 2015 论文中系统阐述了第 2 代核心优化 Megaflow（最早于 `2013` 年随 OVS `1.11` 引入）：利用元组空间搜索（TSS）支持带掩码通配符缓存，压降常规流量穿透率[[9]](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/pfaff)。但在多租户高压场景下，纯软件方案仍面临两项硬成本：
1. **短流与扫描穿透 Megaflow**：当叠加细粒度五元组有状态 `conntrack` 或遭遇随机端口扫描攻击时，通配符被迫退化，大量 Upcall 会迅速占满宿主机 `6–12` 个物理核，影响同机租户业务。
2. **OVS-DPDK 常驻轮询损耗**：用户态 DPDK 靠 PMD 线程死循环轮询绕过内核中断实现线速（见 [NET-09](./09-microburst-kernel-bypass.md)）。但即便业务空载，每台高速宿主机也须永久划走 `2–8` 个物理核专门轮询，直接缩减可售卖算力。

### 4.2 第 3 代硬件流表卸载：SR-IOV + Linux Switchdev

为兼顾硬件直通性能与 SDN 策略管控，Linux 4.8+（`2016` 年 10 月起）配合 OVS `2.8`（`2017` 年）逐步落地了 SR-IOV + `switchdev` 第 3 代方案[[12]](https://docs.kernel.org/networking/representors.html)。传统裸 SR-IOV 将虚拟功能 VF 直通虚机却绕过了宿主机策略；Switchdev 则在网卡内置硬件交换机（eSwitch ASIC）与宿主机内核间为每个 VF 建立一一对应的软件代表口（VF Representor，如 `eth0_rep0`）：
- **首包慢路径建流**：虚机发出首包在网卡 eSwitch 未命中，上送宿主机 `eth0_rep0` 交由 OVS/Cilium 完成安全校验与 VXLAN 路由决策。
- **后续包 ASIC 直通**：开启 `hw-offload=true` 后，OVS 经内核 `tc flower` 将“匹配五元组 + 压入 `50 B` VXLAN 头”规则下刷至网卡 eSwitch 硬件表（`tc -s filter show` 见 `in_hw` 标记）。后续包由网卡 ASIC 线速直发，宿主机轮询核消耗降为 `0` 核[[12]](https://docs.kernel.org/networking/representors.html)。

### 4.3 第 4 代硬件卸载：SmartNIC / DPU / IPU 物理隔离与裸金属同构

`SR-IOV + Switchdev` 的控制面（`ovs-vswitchd`、FRR）仍跑在宿主机 OS 上。一旦交付裸金属实例（Bare-Metal），客户直接拥有宿主机 `root` 与内核控制权。若 VPC 隧道与安全组仍驻留宿主机，租户即可篡改 VNI 越权访问其他隔离域。

为此，主要云厂商自 `2017` 年起逐步转向第 4 代 SmartNIC / DPU / IPU 独立硬件卸载架构[[16]](https://docs.aws.amazon.com/whitepapers/latest/security-design-of-aws-nitro-system/the-nitro-system.html) [[18]](https://cloud.google.com/docs/security/titanium-hardware-security-architecture) [[19]](https://www.usenix.org/conference/nsdi18/presentation/firestone)：

![虚拟交换历经四代演进，DPU 把宿主机网络 CPU 损耗压到 0 核](assets/08-overlay-evpn-dpu/fig-07.svg)

一块 DPU 本质是通过 PCIe 插在主机内的“独立微型服务器”，自带多核 ARM SoC、独立内存、带外管理口及可编程网络/加密流水线（ASIC / P4 / FPGA）：
1. **AWS Nitro（2017）**：将 VPC 网络处理、EBS 与本地 NVMe 存储接口及线速传输加密下沉至专用 Nitro 卡，把绝大部分宿主机算力释放给租户（裸金属形态无 Hypervisor），使虚拟机与裸金属复用同一套硬件管控平台[[16]](https://docs.aws.amazon.com/whitepapers/latest/security-design-of-aws-nitro-system/the-nitro-system.html)。
2. **Azure SmartNIC（NSDI 2018）**：Firestone 等人展示了用可重编程 FPGA 硬件执行通用流表（GFT）多层隧道封装与 QoS，兼顾微秒级延迟、`0` 宿主核损耗与 SDN 热升级迭代[[19]](https://www.usenix.org/conference/nsdi18/presentation/firestone)。
3. **Google Titanium 与 NVIDIA BlueField**：Titanium 借专用卸载处理器（TOP）分层卸载网络/存储 I/O 与 PSP 硬件加密[[18]](https://cloud.google.com/docs/security/titanium-hardware-security-architecture)。BlueField 则允许私有云将 OVS、FRR EVPN 与分布式防火墙迁入卡上 ARM Linux 运行，向宿主机仅暴露标准 Virtio/NVMe 接口，隔离基础设施控制面与租户算力。

## 第 5 章 · Overlay 排障方法：内外层双抓包、VTEP 黑洞与静默丢包

Overlay 网络排障棘手的核心原因在于协议栈被折成了内外两层：连接挂死既可能是内层 MTU 黑洞，也可能是流表未命中、外层端口拦截或 EVPN 路由冻结。

### 5.1 为什么物理口直滤租户 IP 必得 0 包？四观测点与 BPF 偏移抓包

值班排障最常见的失误，是在宿主机物理口直接执行 `tcpdump -ni eth0 host 10.1.10.22`，看到 `0 packets captured` 便误判“容器或虚机没发包”。报文到达 `eth0` 时已套上 `50 B` 隧道头，外层 IP 头里填的是两端 VTEP 地址（如 `10.255.0.11 -> 10.255.0.22`），常规 `host` 过滤器只匹配外层 IP 头，因而匹配不到。

规范做法是沿宿主机发包路径的四个观测点逐跳核对：

![物理口直滤租户 IP 必扑空，须沿四个观测点核对封包前后状态](assets/08-overlay-evpn-dpu/fig-08.svg)

1. **观测点 ① 虚拟口（`tap0` / `vethxxx`）**：抓未封装明文包 `tcpdump -ni vethxxx host 10.1.10.22`，核验内层帧长 `<= 1450 B`。
2. **观测点 ② 软交换与 FDB 表**：跑 `bridge fdb show dev vxlan10010 | grep <mac>` 核对目的 MAC 是否指向正确远端 VTEP 单播 IP（OVS 环境跑 `ovs-appctl ofproto/trace`）。
3. **观测点 ③ 隧道逻辑口（`vxlan10010` / `genev_sys_6081`）**：跑 `ip -d -s link show vxlan10010`，确认 `dstport 4789` 且 `tx_dropped = 0`[[10]](https://docs.kernel.org/networking/vxlan.html)。
4. **观测点 ④ 物理上联口（`eth0`）双层解码**：现代 `tcpdump 4.99+` 内置 VXLAN（`4789`）与 GENEVE（`6081`）递归解析，配合 `-vvv` 直接打印内外双层报文头：

```bash
$ tcpdump -ni eth0 -vvv -c 2 'udp port 4789 or udp port 6081'
14:02:11.408192 IP (tos 0x0, ttl 64, id 29410, offset 0, flags [DF], proto UDP (17), length 1500)
    10.255.0.11.54321 > 10.255.0.22.4789: [no cksum] VXLAN, flags [I] (0x08), vni 10010
IP (tos 0x0, ttl 63, id 41002, offset 0, flags [DF], proto TCP (6), length 1450)
    10.1.10.11.51204 > 10.1.10.22.443: Flags [.], cksum 0x8a1f (correct), seq 1:1411, ack 1, win 502, length 1410
```

在 `25G/100G` 高负载生产机上严禁全量抓 `udp port 4789`，否则会占满用户态 CPU。应利用 BPF 字节偏移在内核态直接过滤目标 VNI 与内层目的 IP。无内层 VLAN 时，`8 B` UDP + `8 B` VXLAN + `14 B` 内层 L2 使内层 IPv4 起于 `udp[30]`，24 位 VNI 位于 `udp[12..14]`，内层目的 IP 位于 `udp[46:4]`：

```bash
# 仅在内核态精确抓取 VNI = 10010 且内层目的 IP = 10.1.10.22 (0x0a010a16) 的隧道包
$ tcpdump -ni eth0 -vvv 'udp dst port 4789 and (udp[12:4] >> 8) = 10010 and udp[46:4] = 0x0a010a16'
```

### 5.2 四类高频生产故障深挖：MTU 黑洞、重复 MAC 冻结与卸载错配

线上常见的 Overlay 故障多可按表象收敛至四条根因分支：

![Overlay 常见异常多落在 MTU 黑洞、控制面震荡与卸载错配四类根因](assets/08-overlay-evpn-dpu/fig-09.svg)

1. **小包正常、大包卡死（`1450 B` PMTUD 黑洞与巨型帧漏配）**：
   `ping` 与 SSH 登录正常，一跑 TLS 握手或大响应即挂死（见 [NET-01](./01-l2-l3-mtu.md)）。成因有两类：一是 `1500 B` Underlay 下租户网卡仍配 `1500 B` 且置 `DF=1`，超限包被丢弃而 ICMP 差错被拦；二是规划了 `9000 B` Underlay，但更换某台 Spine 板卡后漏配巨型帧回退至 `1500 B`，使命中该路的流出现大包黑洞。租户内跑 `ping -M do -s 1422 <租户 IP>`（`1422 + 8 + 20 = 1450 B`），配合宿主机跑 `ping -M do -s 8972 <远端 VTEP>` 即可快速定位。
2. **部分主机间歇失联且 BGP `UPDATE` 激增（EVPN Duplicate MAC 路由冻结）**：
   镜像克隆虚机忘记重置网卡 MAC，导致两台机柜的虚机顶着同一 MAC 同时发包，触发两台 Leaf 抢发序列号递增的 Type-2 路由。按 RFC 7432 第 15.1 节防环保护[[3]](https://datatracker.ietf.org/doc/html/rfc7432)，默认在 `180 s` 窗口内检测到同一 MAC 跨柜跳变满 `5` 次即判定为重复 MAC 并告警、停止继续通告。需注意 FRR 默认仅告警不冻结（`dad_freeze = false`），须显式配置 `dup-addr-detection freeze` 才会冻结（Freeze）路由更新。执行 `vtysh -c "show evpn mac vni all duplicate"` 可直接定位冲突 MAC 与两侧 VTEP IP。
3. **单向或双向全不通（防火墙拦端口、VNI 失配与静默主机漏学）**：
   宿主机加固安全基线时漏放行外层 `UDP 4789` 或 `6081`，会导致 `eth0` 收得到隧道包而内核解封前静默丢弃。两端 VNI 或对称 IRB 的 `L3 VNI` 编号失配同样引发解封静默丢包。开启 ARP 抑制后，从不主动发免费 GARP 的“静默主机”则会因远端缺少 Type-2 路由且未配泛洪回退而卡在 `ARP Incomplete`。
4. **连通正常但 `25G` 网卡跑不出 `5 Gbps`（缺硬件 TSO 或固件校验和错乱）**：
   除漏开 `tx-udp_tnl-segmentation` 退化软切分外，部分旧版网卡固件在双层卸载下会算错内层 TCP 校验和，导致接收端 `nstat -az TcpInCsumErrors` 上升并重传降速。临时关掉发端 `tx-udp_tnl-csum-segmentation` 若吞吐恢复，即可指向网卡固件的双层校验和卸载缺陷。

### 5.3 【公开事故】Cloudflare IPVS GUE 隧道迁移触发负隧道头长（`tnl_hlen = -2`）致大包静默丢弃（`2023-06`）

`2023` 年 `6` 月，Cloudflare 披露了一起由隧道封装迁移引发的隐蔽内核丢包事故 [[20]](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/)。团队原本在 Kubernetes 入口流量导向器上为每个工作节点维护独立的 Foo-over-UDP（FOU）虚拟接口，为减轻运维负担改用 IPVS 原生 Generic UDP Encapsulation（GUE）封装，并在预发环境稳定运行数周后灰度上线生产集群。数小时后，常规小请求一切正常，但大载荷 HTTP 与 gRPC 请求出现秒级超时、带宽骤降与重试积压 [[20]](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/)。

核查接口与路由 MTU 均无异常，问题出在隧道封装与 GSO 分段的交互边界：虽然内部网络 MTU 大于 `1500 B`，流量导向器却在出向静默丢弃超过 `1500 B` 的封包。借助 Cilium `pwru` 追踪，团队观察到 `1544 B` 的 GUE 封包进入 `inet_gso_segment`、`udp4_ufo_fragment` 与 `skb_udp_tunnel_segment` 后直接走到 `kfree_skb_reason(SKB_DROP_REASON_NOT_SPECIFIED)`；再通过 `perf probe` 挂载 `ip_vs_in_hook` 与 `__dev_queue_xmit` 打印 `sk_buff` 各层头偏移，证实 IPVS 完成封装后未正确对齐内层 MAC 头偏移，令 `__skb_udp_tunnel_segment` 算出的隧道头长 `tnl_hlen = skb_inner_mac_header(skb) - skb_transport_header(skb)` 竟然等于 `-2`，导致 `pskb_may_pull(skb, tnl_hlen)` 分配失败并丢包 [[20]](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/)。团队先回滚配置止损，随后向 Linux 上游提交修复 IPv4/IPv6 内层偏移的内核补丁。这一案例说明，Overlay 封装变更除验证小包连通外，还必须用大载荷压测触发 GSO 分段路径。

## 第 6 章 · Runbook：VXLAN/GENEVE 隧道不通、吞吐下降与 EVPN 路由异常排障清单

遇到跨柜虚机/Pod 断连、大包卡死、EVPN 路由震荡或吞吐下降时，按以下 12 项逐一核验：

- [ ] **1. 核验 VTEP Underlay 可达性与巨型帧 MTU**：跑 `ip route get <remote_vtep>`，再测外层不分片包：`ping -M do -s 1472 <remote_vtep>`（`1500 B` Underlay）或 `ping -M do -s 8972 <remote_vtep>`（`9000 B` Underlay）。判据：`0%` 丢包、机房内 RTT `< 1 ms`；`8972 B` 不通则排查沿途 Spine/ToR 漏配 `9000 B`。
- [ ] **2. 排查租户内层 `1450 B` / `1430 B` 分片黑洞**：在虚机或 Pod Netns 内查 `ip link show eth0` 并跑 `ping -M do -s 1422 <tenant_ip>`（`70 B` 封装头改 `-s 1402`）。判据：`1500 B` Underlay 下内层 MTU 须 `<= 1450 B`（`70 B` 头下 `<= 1430 B`），探测 `0%` 丢包，且安全策略放行 ICMP Type `3` Code `4`。
- [ ] **3. 检查隧道接口端口与 `nolearning` 参数**：跑 `ip -d -s link show <vxlan_if>`。判据：两端 VNI 与目的端口（VXLAN `4789`、GENEVE `6081`，防误配 `8472`）严格一致；EVPN 下必开 `nolearning`，且 `tx_dropped = 0`。
- [ ] **4. 核对宿主机防火墙放行外层 UDP 端口**：查 `nft list ruleset`（或 `iptables -nvL INPUT`）与 `ss -ulnp | grep -E '4789|6081'`。判据：内核监听套接字存在，且放行全机房 VTEP 网段的 `UDP 4789/6081`。
- [ ] **5. 执行四观测点与 BPF 偏移双层抓包**：在虚拟口抓明文包 `tcpdump -ni <veth> host <tenant_ip>`，同时在物理口跑 `tcpdump -ni <phys_nic> -vvv 'udp port 4789 and (udp[12:4] >> 8) = <VNI>'`。判据：比对虚拟口与物理口进出包计数，一步定界丢在发端网桥、底层网络还是收端解封前。
- [ ] **6. 核验外层 UDP 源端口熵与 Spine ECMP 均衡**：抽样抓包 `tcpdump -ni <phys_nic> -nn -c 1000 'udp dst port 4789'`。判据：并发流外层源端口均匀分布在 `49152–65535`，Spine 各上联端口利用率极差 `< 15%`，无单口 `100%` 极化。
- [ ] **7. 审计网卡硬件隧道 TSO / 端口卸载开关**：跑 `ethtool -k <phys_nic> | grep -E "udp_tnl|udp-tunnel"`。判据：`tx-udp_tnl-segmentation` 与 `tx-udp_tnl-csum-segmentation` 均为 `on`；不支持协议无关卸载的网卡还须开启 `rx-udp_tunnel-port-offload`，避免内核回退软分段导致单流吞吐骤降。
- [ ] **8. 用 `nstat` 排查固件校验和错乱与静默丢包**：在接收端采样 `nstat -az | grep -E "TcpInCsumErrors|UdpInErrors|IpInDiscards"` 差值。判据：三项错误增量为 `0`；若 `TcpInCsumErrors` 激增，临时关发端 `tx-udp_tnl-csum-segmentation` 验证并升级网卡固件。
- [ ] **9. 核查 BGP EVPN 会话与 Type-2/3/5 路由表**：跑 `vtysh -c "show bgp l2vpn evpn summary"` 与 `vtysh -c "show bgp l2vpn evpn route vni <vni>"`。判据：Spine RR 会话 `Established`，目标主机 Type-2 下一跳准确，Type-3 头端复制列表完整。
- [ ] **10. 检测并解冻 EVPN Duplicate MAC 冲突**：偶发断网时跑 `vtysh -c "show evpn mac vni all duplicate"`。判据：输出为空；若见 `180 s` 内跳变 `>= 5` 次触发的 `Duplicate` 条目（FRR 默认仅告警，需启用 `dup-addr-detection freeze` 才会冻结），按两侧 VTEP IP 清理克隆重复 MAC 后执行 `clear evpn dup-addr vni all`。
- [ ] **11. 校验对称 IRB `L3 VNI`、Router MAC 与 ARP 抑制**：跨子网不通时查 `vtysh -c "show evpn vni <l3_vni>"`、`ip route show vrf <vrf>`、`ip neigh show dev <br_if>` 与 `vtysh -c "show evpn arp-cache vni <vni>"`。判据：两端租户 VRF 的 `L3 VNI` 一致，Router MAC 已入 FDB，静默主机未因缺 GARP 卡死。
- [ ] **12. 监控 OVS Megaflow 命中率与 Switchdev `in_hw` 水位**：软交换跑 `ovs-appctl dpctl/show`，硬件卸载跑 `tc -s filter show dev <vf_rep> ingress | grep -c in_hw`。判据：Megaflow 命中率 `> 98%` 且 `lost = 0`；卸载大象流均带 `in_hw` 且硬件包计数持续增长。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：802.1Q 标签、ARP 状态机与 PMTUD 分片黑洞。
- [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：支撑 Overlay 东西向流量的物理 Clos 拓扑算术。
- [NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)：承载 VTEP 可达性的单跳 eBGP 与 `150 ms` BFD 控制面。
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：隧道极化诱发的微突发丢包及 DPDK/XDP 内核旁路。
- [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md) 与 [SRE-RunBook · 混沌工程与故障演练](https://zyaochen.github.io/sre-runbook/16-chaos-drills/)：Cilium GENEVE Overlay 与直接路由选型及混沌演练方案。

## 参考文献

[1] Mallik Mahalingam, Dinesh Dutt, Kenneth Duda et al. Virtual eXtensible Local Area Network (VXLAN): A Framework for Overlaying Virtualized Layer 2 Networks over Layer 3 Networks. RFC 7348 (2014) [https://datatracker.ietf.org/doc/html/rfc7348](https://datatracker.ietf.org/doc/html/rfc7348)

[2] Jesse Gross, Ilango Ganga & T. Sridhar (Eds.). Geneve: Generic Network Virtualization Encapsulation. RFC 8926 (2020) [https://datatracker.ietf.org/doc/html/rfc8926](https://datatracker.ietf.org/doc/html/rfc8926)

[3] Ali Sajassi, Rahul Aggarwal, Nabil Bitar et al. BGP MPLS-Based Ethernet VPN. RFC 7432 (2015) [https://datatracker.ietf.org/doc/html/rfc7432](https://datatracker.ietf.org/doc/html/rfc7432)

[4] Ali Sajassi, John Drake, Nabil Bitar et al. A Network Virtualization Overlay Solution Using Ethernet VPN (EVPN). RFC 8365 (2018) [https://datatracker.ietf.org/doc/html/rfc8365](https://datatracker.ietf.org/doc/html/rfc8365)

[5] Jorge Rabadan, Wim Henderickx, John Drake et al. IP Prefix Advertisement in Ethernet VPN (EVPN). RFC 9136 (2021) [https://datatracker.ietf.org/doc/html/rfc9136](https://datatracker.ietf.org/doc/html/rfc9136)

[6] Ali Sajassi, Samer Salam, Samir Thoria et al. Integrated Routing and Bridging in Ethernet VPN (EVPN). RFC 9135 (2021) [https://datatracker.ietf.org/doc/html/rfc9135](https://datatracker.ietf.org/doc/html/rfc9135)

[7] IEEE Computer Society. IEEE Std 802.1Q-2022: Bridges and Bridged Networks (2022) [https://standards.ieee.org/ieee/802.1Q/10323/](https://standards.ieee.org/ieee/802.1Q/10323/)

[8] Thomas Narten, Eric Gray, David Black et al. Problem Statement: Overlays for Network Virtualization. RFC 7364 (2014) [https://datatracker.ietf.org/doc/html/rfc7364](https://datatracker.ietf.org/doc/html/rfc7364)

[9] Ben Pfaff, Justin Pettit, Teemu Koponen et al. The Design and Implementation of Open vSwitch. USENIX NSDI (2015) [https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/pfaff](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/pfaff)

[10] Linux Kernel Organization. Virtual eXtensible Local Area Network (VXLAN) Documentation (2025) [https://docs.kernel.org/networking/vxlan.html](https://docs.kernel.org/networking/vxlan.html)

[11] Linux Kernel Organization. Segmentation Offloads in the Linux Networking Stack (2025) [https://docs.kernel.org/networking/segmentation-offloads.html](https://docs.kernel.org/networking/segmentation-offloads.html)

[12] Linux Kernel Organization. Network Function Representors (Linux Kernel Documentation) [https://docs.kernel.org/networking/representors.html](https://docs.kernel.org/networking/representors.html)

[13] FRRouting Project. FRR User Guide: Ethernet VPN (EVPN) Documentation (2025) [https://docs.frrouting.org/en/latest/evpn.html](https://docs.frrouting.org/en/latest/evpn.html)

[14] Cilium Authors. Routing — Cilium Documentation [https://docs.cilium.io/en/stable/network/concepts/routing/](https://docs.cilium.io/en/stable/network/concepts/routing/)

[15] Open Virtual Network (OVN) Community. ovn-architecture(7): Open Virtual Network architecture [https://www.ovn.org/support/dist-docs/ovn-architecture.7.pdf](https://www.ovn.org/support/dist-docs/ovn-architecture.7.pdf)
[16] Amazon Web Services. The Security Design of the AWS Nitro System (2024) [https://docs.aws.amazon.com/whitepapers/latest/security-design-of-aws-nitro-system/the-nitro-system.html](https://docs.aws.amazon.com/whitepapers/latest/security-design-of-aws-nitro-system/the-nitro-system.html)

[17] Milind Kulkarni (AWS). Integrate your custom logic or appliance with AWS Gateway Load Balancer (2020) [https://aws.amazon.com/blogs/networking-and-content-delivery/integrate-your-custom-logic-or-appliance-with-aws-gateway-load-balancer/](https://aws.amazon.com/blogs/networking-and-content-delivery/integrate-your-custom-logic-or-appliance-with-aws-gateway-load-balancer/)

[18] Google Cloud. Titanium hardware security architecture at Google (2024) [https://cloud.google.com/docs/security/titanium-hardware-security-architecture](https://cloud.google.com/docs/security/titanium-hardware-security-architecture)

[19] Daniel Firestone, Andrew Putnam, Sambhrama Mundkur et al. Azure Accelerated Networking: SmartNICs in the Public Cloud. USENIX NSDI (2018) [https://www.usenix.org/conference/nsdi18/presentation/firestone](https://www.usenix.org/conference/nsdi18/presentation/firestone)

[20] Terin Stock. Lost in transit: debugging dropped packets from negative header lengths. Cloudflare Blog (2023) [https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/)

---

上一篇：[NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md) · [目录](./README.md) · 下一篇：[NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)


