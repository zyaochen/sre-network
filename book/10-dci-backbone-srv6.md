# NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6

> **一句话**：数据包走出机房进入跨城与跨洲光纤后，网络主矛盾切换为三大硬约束：两家运营商专线极易在市政咽喉段汇入同沟管道（共享风险链路组 SRLG）被一铲双断，`4.90 ms / 1000 km` 的光速下限将 `100 Gbps × 50 ms` 带宽时延积推高至 `596.05 MiB`（迫使边界网关改配 `8 GiB` HBM 深缓冲并终结二层广播域），而传统 IGP 最短路选路会让非最短并行光缆长期空转；靠裸纤 `400ZR+` 彩光与 KMZ 同沟审计筑底，再用集中式 SDN 流量工程（B4 / SWAN）配合零中间状态的 SRv6（含 uSID 压缩与 TI-LFA `50 ms` 内快重路由）及 DSCP 拾荒队列，才能把跨区带宽稳态利用率从 `35%` 安全推至 `90%`–`98%`。
>
> 🎯 **这篇文档解决什么问题**：多机房互联常踩四类故障：一是签了两家运营商专线做灾备，市政施工一铲子下去双线却同秒报 `LOS` 全断；二是跨机房裸拉大二层（Stretched VLAN），单侧网卡成环的 ARP 风暴瞬间击穿异地机房；三是专线均值仅三成最短路却堵死，或光纤接头劣化陷入「端口 Up、吞吐跌至二十兆」的光衰灰障；四是凌晨备份与 Checkpoint 同步一启动，在线 RPC 跨区 P99 时延立刻翻倍。本篇自底向上贯通暗光纤与 DWDM 波分、三层深缓冲边界、MPLS RSVP-TE 到 SDN（B4 / SWAN）流量工程、SRv6 源路由与 MACsec 加密，给出可复算的骨干网工程手册。
>
> 使用方式：第 1 章拆解 SRLG 同沟陷阱、光纤时延、DWDM 与 `400ZR+` 彩光及 `ethtool -m` 诊断；第 2 章对比 Stretched L2 反模式与 L3/EVPN 边界隔离，核算 `596.05 MiB` BDP 与 Jericho2 深缓冲；第 3 章剖析 IGP 盲区、MPLS RSVP-TE 的 $`O(N^2)`$ 状态墙及 Google B4 / Microsoft SWAN；第 4 章详解 SR-MPLS、TI-LFA、SRv6 网络编程、uSID 压缩与 MACsec/IPsec 开销；第 5 章排障光衰 FEC 悬崖、路径非对称乱序与 DSCP `CS1` 拾荒队列。正在做专线验收或排障抖动，可直接翻到第 6 章执行 12 项 Runbook 清单。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **两份运营商合同不等于两条独立光缆，不审 KMZ 管道坐标就防不住「同沟双断」**。受桥隧与入园管道审批限制，运营商常转租同一段地下管孔形成共享风险链路组（SRLG）[[3]](https://datatracker.ietf.org/doc/html/rfc4202) [[4]](https://dl.acm.org/doi/10.1145/2785956.2787499)。验收必须索取全程 KMZ 经纬度路由文件，核验咽喉段间距 `> 500 m` 且走南北异向出局井；跨城流量超 `100 Gbps` 时，租裸纤直插 `400ZR/ZR+` 相干彩光兼具路由全透明与单波低成本优势 [[2]](https://www.oiforum.com/technical-work/implementation-agreements-ias/)。
- **DCI 边界不能拉通大二层广播域，要用三层路由终结广播并配备 GiB 级 HBM 深缓冲**。Stretched L2 会将单侧 ARP 洪泛与 MAC 漂移灌入异地机房；生产标准都要用三层 eBGP 或 BGP EVPN 在边界终结广播 [[5]](https://datatracker.ietf.org/doc/html/rfc7432)。`100 Gbps × 50 ms` RTT 链路单倍 BDP 高达 `596.05 MiB`（`625,000,000 B`），浅缓冲 ToR（`32–132 MiB` SRAM）无法吸收降速汇聚，须配 GiB 级 HBM 与 VOQ 的深缓冲路由器（如典型配 `8 GB`–`16 GB` 缓冲的 Jericho2 系列）[[6]](https://www.broadcom.com/products/ethernet-connectivity/switching/stratadnx/bcm88690)。
- **骨干网利用率从 `35%` 提至 `90%`–`98%`，靠集中式 SDN 流量工程取代 IGP 最短路与分布式 RSVP-TE**。OSPF/IS-IS 宁可塞爆最短路也让次短路闲置；分布式 RSVP-TE（RFC 3209）[[9]](https://datatracker.ietf.org/doc/html/rfc3209) 受困于 $`O(N^2)`$ 隧道软状态与贪心抢占碎片，较繁忙链路的平均利用率常停在 `40%`–`60%` [[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)。Google B4 按应用优先级做集中式最大最小公平分配，将热点跨洲链路推至近 `100%` 利用率（全网长期均值约 `70%`）[[10]](https://dl.acm.org/doi/10.1145/2486001.2486019)；Microsoft SWAN 预留 `10%` 腾挪余量执行多步无拥塞切换（并将该余量用于可容忍轻度拥塞的后台流量），承载量达最优解的 `98%` [[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)。
- **Segment Routing（SR-MPLS / SRv6）将路径状态搬回源头包头，配合 TI-LFA 实现 `50 ms` 内无状态切流**。头端压入 SID 栈后，核心路由器零会话状态转发 [[12]](https://datatracker.ietf.org/doc/html/rfc8402) [[15]](https://datatracker.ietf.org/doc/html/rfc8986)；RFC 9800 压缩 SID（如 NEXT-CSID / uSID）在省略 SRH 时仅用 `40 B` 外层 IPv6 头（携带单容器 SRH 时为 `64 B`）即可编入 6 跳指令 [[16]](https://datatracker.ietf.org/doc/html/rfc9800)，TI-LFA 预装无环备份下一跳，工程实践中通常可在 `50 ms` 内完成本地快重路由 [[13]](https://datatracker.ietf.org/doc/html/rfc9855)。
- **跨区最隐蔽的问题是越过 FEC 悬崖的「光衰灰障」与无隔离复制流**。接收光功率逼近 `-14 dBm` 且 `uncorrected > 0` 时，仅 `0.01%` 残余丢包就会在 `50 ms` RTT 链路上按 Mathis 公式把单条传统丢包型 TCP 流压死在 `23.36 Mbps`（CUBIC 按 RFC 9438 同条件下亦仅约 `26 Mbps`）[[18]](https://dl.acm.org/doi/10.1145/263932.264023)；后台备份必须打入 `CS1`（拾荒队列）以免塞满在线 RPC 缓冲 [[19]](https://datatracker.ietf.org/doc/html/rfc4594)。

本篇将四个核心维度推向广域骨干：连通与寻址穿透 DWDM 波长、MPLS `20 bit` 标签与 SRv6 `128 bit` 网络编程指令；容量与排队核算 `596.05 MiB` BDP、Jericho VOQ、SWAN 腾挪余量与 DiffServ 四级队列（`EF`/`AF`/`BE`/`CS1`）；故障域与收敛拆解 SRLG 同沟失效与大二层风暴，对比 RSVP-TE（`550 ms`）、eBGP+BFD（`150`–`220 ms`）与 TI-LFA（`35 ms`）；可观测与护栏落地 DOM/FEC 预警、KMZ 审计、内层 MTU 探测与 `ping -Q` 分队列拨测。

![骨干网靠物理异路由、三层隔离与源路由 TE 守住跨区可用性](assets/10-dci-backbone-srv6/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与配置工具 |
|---|---|---|---|
| 第 1 章 · 光层 DWDM、专线与 SRLG | 买两家运营商专线为何被同一台挖掘机挖断？裸纤、波分、MPLS 专线与云专线怎么选？ | SRLG 同沟风险、`4.90 ms / 1000 km`、DWDM `96 波`、`400ZR+`、Pre/Post-FEC | KMZ 路由核验、`ethtool -m`、`arith.py fiber` |
| 第 2 章 · 大二层教训与深缓冲边界 | 为什么不能跨机房拉通二层 VLAN？WAN 边界为何不能拿浅缓冲 ToR 顶替？ | BUM 风暴扩散、EVPN 边界终结、`596.05 MiB` BDP、Jericho2 `8 GiB` HBM | `vtysh show bgp l2vpn evpn`、BFD 状态、`arith.py bdp` |
| 第 3 章 · MPLS RSVP-TE 与 SDN 流量工程 | 为什么最短跨城链路堵死时备线却空着？B4 和 SWAN 凭什么跑到 `90%`–`98%`？ | MPLS `32 bit` 头、RSVP $`O(N^2)`$ 状态、分级水填充、SWAN `10%` 腾挪余量 | OpenConfig / gNMI 隧道遥测、CSPF 利用率矩阵 |
| 第 4 章 · SR-MPLS、SRv6 与链路加密 | 怎样不靠中间路由器维护隧道状态实现显式选路与 `< 50 ms` 自愈？加密选 MACsec 还是 IPsec？ | Node/Adj SID、TI-LFA、SRH / uSID `40–64 B`、MACsec `32 B` vs IPsec `72 B` | `ip -6 route encap seg6`、`ip macsec show`、`arith.py mtu` |
| 第 5–6 章 · 灰障排障、QoS 与 Runbook | 光纤没断为何单流跌到 `23.36 Mbps`？备份流量怎样不挤死在线 RPC？ | FEC 悬崖、Mathis 吞吐上界、往返非对称乱序、DSCP `EF`/`AF`/`BE`/`CS1` | `ethtool -S fec`、`ping -Q`、`mtr`、12 项 Runbook |

---

## 第 1 章 · 两条不同运营商的专线为什么在同一次市政施工里同时断掉

跨机房高可用最惨痛的翻车常发生在物理层：合同分别签给运营商甲与乙，两端 ASN 和接入路由器完全独立，但市政施工一铲子挖下去，边界路由 R1 与 R2 却在同一毫秒同报 `LOS`（Loss of Signal）收无光告警，双机房瞬间失联。

### 1.1 共享风险链路组（SRLG）与市政咽喉段同沟陷阱

IETF RFC 4202 将因共享底层物理设施而在单次事故中同时失效的多条逻辑链路定义为共享风险链路组（SRLG） [[3]](https://datatracker.ietf.org/doc/html/rfc4202)。逻辑拓扑上不相交的两条专线，极易在地下管网的四类「咽喉段」合流：

1. **园区单出局人井（Manhole）**：大楼仅开挖一个市政通信出局井，所有运营商光缆出园前 `200 m` 挤在同一管沟，门口施工必全断。
2. **跨江桥隧与交通路权走廊**：Durairajan 等人在 SIGCOMM 2015（*InterTubes*）测绘美国长途光缆发现，大量物理链路与公路及铁路路权走廊共址，且 `89.67%` 的管道至少由 2 家主流运营商共享、`63.28%` 至少由 3 家共享 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787499)；跨江大桥与隧道等咽喉段进一步加剧同沟风险。
3. **纤芯与波道转租**：二类运营商常直接向基础运营商租用同缆异芯（同一根 `144` 芯光缆内的不同纤芯）或同套 OTN 设备的不同波道。
4. **中继光放站（ILA / OLA）共址**：超 `80 km` 光缆若进入同一县镇中继机房共用供电，站点停电即演变为双路断连。

![不同运营商专线汇入同沟管道，一次施工即可双线全断](assets/10-dci-backbone-srv6/fig-02.svg)

如上图所示，R1（`400 Gbps`）与 R2（`400 Gbps`）虽分走南北出局，但运营商乙在跨江段转租了甲的过桥管井，两缆间距缩为 `0 m` 落入同一 SRLG。工程验收要遵循三条核心规则：
- **强制索取全程 KMZ 地理路由文件**：将双线从 A 机房 ODF 到 B 机房 ODF 的 `.kmz` 经纬度轨迹叠图核查，确保南北对角出局且桥隧咽喉段间距 `> 500 m`（如图中虚线改走南绕城独立管廊至 R4）；
- **半年期 OTDR 纤芯长度复核**：防止市政迁改后运营商静默将备线割接回主缆同沟（若主备纤长突然一致则高度存疑）；
- **控制面注入 `32 bit` SRLG ID**：在 CSPF 或 SDN 控制器标记同沟与共站链路，强制求解 SRLG-Disjoint 不相交备份路径 [[3]](https://datatracker.ietf.org/doc/html/rfc4202)。

### 1.2 光层物理边界：折射率时延、DWDM 密集波分与 `400ZR+` 相干彩光

真空光速 $`c = 299,792.458\text{ km/s}`$ 在 ITU-T G.652 石英单模纤芯中受群折射率 $`n_{\text{group}} \approx 1.468`$ 减速，群速度为 $`v_{\text{fiber}} = c / n_{\text{group}} \approx 204,218.3\text{ km/s}`$，即光纤每 `1000 km` 单向传播时延 `4.90 ms`、往返 RTT `9.79 ms`。由于光缆沿公路铁路蜿蜒铺设且含人井盘纤余长，实际纤芯路径明显长于两点直线距离（*InterTubes* 测得美国城际路径中 `25%` 较直线多出超 `100 km`，工程估算常按 `1.3`–`1.5` 倍路由曲折系数折算） [[4]](https://dl.acm.org/doi/10.1145/2785956.2787499)：

```bash
$ python3 tools/arith.py fiber 1000   # 1000 km 纯光纤传播下限
one-way 4.90 ms, RTT 9.79 ms
$ python3 tools/arith.py fiber 1350   # 计入 1.35 倍陆缆曲折系数（1350 km 光缆）
one-way 6.61 ms, RTT 13.22 ms
$ python3 tools/arith.py fiber 9000   # 跨太平洋海缆（约 9000 km 纤芯）
one-way 44.07 ms, RTT 88.14 ms
```

为榨干高价跨城暗光纤（Dark Fiber）的频谱容量，骨干网全面采用 DWDM（密集波分复用） [[1]](https://www.itu.int/rec/T-REC-G.694.1)：
- **ITU-T G.694.1 波分栅格（C / L 波段）**：石英光纤在 `1550 nm` 衰减最低（约 `0.20 dB/km`）。常规 C 波段（`1530`–`1565 nm`，频宽约 `4.38 THz`；扩展 C 波段约 `4.8 THz`）在 `4.8 THz` 频宽下按 `75 GHz` 间隔仅可排布 `64` 波（`25.6 Tbps`；`50 GHz` 间隔为 `96` 波），要按 `75 GHz` 间隔合波并发 `96 波 × 400 Gbps`（需 `7.2 THz`、单纤总容量 `38.4 Tbps`），需借助 Super C + L 波段（L 波段 `1565`–`1625 nm`）与 ITU-T G.694.1 灵活栅格 [[1]](https://www.itu.int/rec/T-REC-G.694.1)。
- **每 `80 km` EDFA 光放大与 OSNR 预算**：光信号每传 `80 km` 衰减约 `16`–`20 dB`。沿途串入掺铒光纤放大器（EDFA）可在纯光域一次性放大整段 C 波段，但每级放大均叠加自发辐射噪声使光信噪比（OSNR）逐跳下降；跌破相干解调门限时才需光电光（O-E-O）再生。
- **OIF `400ZR / 400ZR+` 相干可插拔彩光（IPoDWDM）**：传统方案需外置昂贵的独立 DWDM 转发机框。OIF `400ZR` 定义了基于 `DP-16QAM` 调制与 `CFEC` 的 `≤ 120 km` 点对点放大 DWDM 相干互操作规范 [[2]](https://www.oiforum.com/technical-work/implementation-agreements-ias/)，商用实现常集成进 QSFP-DD / OSFP 光模块（典型功耗约 `15`–`22 W`），直插路由器面板配无源合分波器与单级光放即可直驱城域；多源协议 `OpenZR+`（`400ZR+`）进一步引入 `QPSK`/`8QAM` 与 `oFEC`，可将无电再生传输距离延展至 `400`–`800 km` 以上。

### 1.3 五种跨机房互联（DCI）承载形态的量化选型边界

企业在规划同城双活（`< 80 km`）、异地灾备（`300`–`2000 km`）或混合云入云互联时，面临五种截然不同的商业与技术产品形态。它们在单线容量、转发时延确定性、物理路由透明度与带宽规模经济拐点上差异明显：

![百 G 以上跨城互联优选裸纤配 400ZR+ 彩光直驱](assets/10-dci-backbone-srv6/fig-03.svg)

结合上表厘清五种 DCI 形态的选型边界：
1. **裸光纤 + 传统 DWDM 传输平台**：租纯纤芯自建 ROADM 与光放，单纤达 `96 波 × 400 Gbps (38.4 Tbps)`，附加时延 `< 5 μs`，KMZ 路由 `100%` 透明可控，支持 L1 OTNsec 或 L2 MACsec（`32 B`）[[17]](https://standards.ieee.org/ieee/802.1AE/6768/)；固定投入高，适合 `≥ 1.6 Tbps` 主干。
2. **裸光纤 + `400ZR/ZR+` 彩光直插（IPoDWDM，推荐）**：免去独立电交叉传输盒，边界路由器直插彩光模块配无源合分波器，单波 `400 Gbps`、附加时延 `< 5 μs`、端口硬件线速 MACsec（`32 B`）[[2]](https://www.oiforum.com/technical-work/implementation-agreements-ias/)。在 `100 Gbps`–`1.6 Tbps` 跨城带宽区间，免除独立传输机框与按带宽阶梯付费通常可显著降低多年总拥有成本（具体降幅取决于当地裸纤与专线报价）。
3. **运营商 OTN / 波长专线**：跨省无裸纤时租用 `10 Gbps`–`400 Gbps` ODUk 硬管道，电交叉附加时延 `10`–`100 μs` 且无统计复用抖动；须要求关闭静默重路由并签 SRLG 异路由协议。
4. **运营商 MPLS VPN 三层专线**：规格 `100 Mbps`–`10 Gbps`，多跳共享排队引入 `1`–`15 ms` 抖动，内部重路由完全黑盒，且须由客户网关叠加 IPsec ESP（`56`–`72 B`），仅适用 `< 10 Gbps` 分支互联。
5. **公有云专线（AWS Direct Connect / Azure ExpressRoute / Google Cloud Interconnect）**：规格 `1 Gbps`–`400 Gbps`，接入网关时延 `0.5`–`5 ms`。因仅接入段光缆可见，生产高可用必须跨至少两个物理独立的云专线接入点双路建 BGP 并开启 MACsec + BGP IPsec。

### 1.4 光模块数字诊断遥测（DOM/DDM）：用 `ethtool -m` 抓出光衰与 FEC 异常

光层并非只有「正常通」和「断开（LOS）」两种二值状态。光纤跳线端面沾染灰尘、ODF 法兰盘松动、城域施工钩伤光缆护套引发微弯损耗，都会造成光信号质量慢性恶化。现代光模块内置数字光学监控（DOM / DDM，Digital Optical Monitoring），运维人员在 Linux 宿主机或白盒交换机 SONiC 上直接运行 `ethtool -m <iface>` 即可读取四组核心物理指标：

```bash
$ sudo ethtool -m eth0
        Identifier                                : 0x18 (QSFP-DD Double Density 8X Pluggable Transceiver)
        Vendor name                               : FINISAR CORP.
        Laser bias current (Channel 1)            : 68.400 mA
        Laser output power (Channel 1)            : 0.4512 mW / -3.46 dBm
        Receiver signal average optical power(Ch1): 0.0525 mW / -12.80 dBm
        Module temperature                        : 48.25 degrees C / 118.85 degrees F
        Receiver power low warning threshold      : 0.0501 mW / -13.00 dBm
        Receiver power low alarm threshold        : 0.0398 mW / -14.00 dBm
```

读懂光层遥测必须掌握以下定量换算与告警分级：
- **光功率对数单位 `dBm`**：以 `1 mW` 为基准的对数功率 $`P_{\text{dBm}} = 10 \log_{10}(P_{\text{mW}} / 1\text{ mW})`$: `0 dBm = 1 mW`，`-3 dBm ≈ 0.50 mW`，`-10 dBm = 0.10 mW`，`-14 dBm ≈ 0.0398 mW`。每下降 `3 dB`，物理光功率就腰斩一半。上例中接收光功率 `Rx Power = -12.80 dBm`（`0.0525 mW`）已逼近 `-13.00 dBm`（`0.0501 mW`）预警线（仅余 `0.20 dB` 余量）与 `-14.00 dBm` 告警红线（或较建线交付基线偏离 `>3 dB`），说明光路存在严重额外损耗，随时可能因昼夜温差热胀冷缩跌破门限闪断；同时若长距模块短距直连未加光衰减器导致接收功率超过 Overload 阈值（如 `+2 dBm`），则会直接烧毁对端光电探测器。
- **Pre-FEC BER（纠错前误码率）与 Uncorrected Post-FEC Codewords（纠错后未修复码字）**：`100G`/`400G` 高速光模块与 `400ZR+` 相干模块强制开启前向纠错（如 RS(544,514) KP4 FEC 或相干 CFEC/oFEC）。物理信道存在一定本底误码是正常的——例如 `400ZR` 的 CFEC 可将高达 $`1.25 \times 10^{-2}`$ 的原始 Pre-FEC BER 无损纠回 $`< 10^{-15}`$ 的净误码率 [[2]](https://www.oiforum.com/technical-work/implementation-agreements-ias/)。因此：
  - **`fec_corrected_blocks`（或 Pre-FEC BER）缓慢匀速增长但 `fec_uncorrectable_blocks == 0`**：此时二层以太网 `rx_crc_errors` 为 `0`，业务零丢包。但它是极其宝贵的光层亚健康先行指标——一旦 Pre-FEC BER 从 $`10^{-7}`$ 量级升至 $`10^{-4}`$–$`10^{-3}`$，说明纠错余量即将耗尽，必须提前计划夜维擦纤或倒换路由；
  - **`fec_uncorrectable_blocks > 0`（Post-FEC `uncorrected > 0`）**：说明瞬时误码冲破了 FEC 纠错能力上限，每一个未修复码字都会直接变成二层以太网帧 FCS/CRC 校验失败并被网卡/交换机硬件丢弃，立即酿成第 5 章将复算的跨区吞吐悬崖。

---

## 第 2 章 · 为什么不能把二层大广播域直接拉通两个机房（Stretched L2 的教训）

跨机房拉通裸大二层广播域（Stretched L2 / Stretched VLAN，使异地切换免改 IP）是生产可靠性工程中的头号架构反模式，它会摧毁双机房相互独立的故障隔离边界。

### 2.1 Stretched L2 怎样把单机房小故障放大成双机房灭绝事件

以太网交换机对广播（ARP）、未知单播与组播（统称 BUM 流量）默认向同 VLAN 所有端口复制泛洪。两个机房一旦二层直通，三场事故接踵而至：

1. **BUM 广播风暴跨城穿透**：机房 A 任意接入下联成环或网卡异常发送大量广播帧，洪泛流量几毫秒内即顺着 DCI 灌满机房 B 全部交换机，耗尽双侧控制面 CPU 与主机软中断，拖垮健康机房。
2. **全网 MAC 漂移震荡（MAC Flapping）**：单侧成环或虚拟 IP 冲突时，核心交换机交替从本地口和跨城口学到同一源 MAC，引发全网转发表翻滚乃至端口挂起。
3. **跨城流量迂回绕行（Tromboning）**：若默认网关单活在机房 A，迁至机房 B 的实例每次收发都必须跨城绕回 A 网关再折返，白增一倍 RTT 与双倍带宽消耗。

![跨机房拉通大二层会把单点广播风暴放大成双机房瘫痪](assets/10-dci-backbone-srv6/fig-04.svg)

### 2.2 三层路由 DCI 与 BGP EVPN 边界终结规范

切断双机房共因失效必须在互联边界立起三层路由隔离墙（上图卡片 ②）：

- **纯三层 eBGP 路由互联（标准方案）**：双机房划分独立网段，DCI 链路仅跑 `/31` 点对点三层路由与 eBGP + 硬件 BFD（如 `50 ms × 3`，由 `arith.py bfd 50 3` 得 `150 ms` 检出收敛）[[7]](https://datatracker.ietf.org/doc/html/rfc5880)，将 ARP 风暴与 STP 震荡 `100%` 锁死在单机房 Pod 内。
- **遗留系统受控 EVPN DCI 边界**：确需二层可达的老系统不能裸透传 VLAN，须采用 RFC 7432 BGP EVPN [[5]](https://datatracker.ietf.org/doc/html/rfc7432)（衔接 [NET-08](./08-overlay-evpn-dpu.md)）并施加四道护栏：BGP Type-2 控制面学 MAC、开启网关 ARP 代答抑制、部署分布式 Anycast 网关消除绕行、在 DCI 口配置硬件 BUM 风暴抑制（`≤ 0.5%`）。

### 2.3 广域边界为什么必须配深缓冲路由器：复算 `596.05 MiB` 长肥管道 BDP

拿机房内片上 SRAM 仅 `32–132 MiB` 的浅缓冲 ToR 交换机（见 [NET-09](./09-microburst-kernel-bypass.md)）充当跨区 DCI 边界路由器，一跑大吞吐复制就会因尾丢包卡在四成利用率。根源在于跨地域长肥管道（LFN）的 RTT 比机房内高出三到四个数量级：

```bash
$ python3 tools/arith.py bdp 100 50    # 100 Gbps 跨区专线，50 ms RTT
BDP 625,000,000 B (596.05 MiB)
$ python3 tools/arith.py bdp 100 150   # 100 Gbps 跨洲海缆，150 ms RTT
BDP 1,875,000,000 B (1788.14 MiB)
$ python3 tools/arith.py bdp 400 50    # 400 Gbps 骨干波道，50 ms RTT
BDP 2,500,000,000 B (2384.19 MiB)
```

`100 Gbps × 50 ms` 单倍 BDP 高达 `625,000,000 B`（`596.05 MiB`）。跨区同步多为少数高吞吐大流（即使汇聚 $`N = 100`$ 条流，$`\text{BDP}/\sqrt{N}`$ 仍需近 `60 MiB`/口），叠加机房侧 `400G` 向广域侧 `100G` 的降速汇聚，浅缓冲芯片 `1`–`2 MiB` 的单口阈值瞬间溢出。广域边界宜采用 Broadcom StrataDNX Jericho2 等深缓冲路由芯片 [[6]](https://www.broadcom.com/products/ethernet-connectivity/switching/stratadnx/bcm88690)：外挂多 GiB 级（典型整机 `8 GB`–`16 GB` 及以上）片外 HBM 吸收百毫秒洪峰，并通过入向虚拟输出队列（Ingress VOQ）+ 信用令牌调度把积压隔离在入向线卡 HBM 中，彻底消除出向端口队头阻塞（HOL Blocking）。

---

## 第 3 章 · 骨干网流量工程演进：最短路径的盲目性、MPLS RSVP-TE 与 SDN（B4 / SWAN）

跨洲海底光缆与跨省骨干波道是整个基础设施中最昂贵的重资产，单条 `100 Gbps`–`400 Gbps` 长途波道年租金动辄数百万元。然而在很长一段时间里，传统电信与互联网骨干网的平均稳态链路利用率却被迫常年压在 `30%`–`40%`（典型值 `35%`），超过一半的昂贵光谱容量在白白空转。这一反常现象并非业务流量不够多，根源在于传统分布式选路协议的「容量盲视」与状态扩展瓶颈 [[10]](https://dl.acm.org/doi/10.1145/2486001.2486019) [[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)。

### 3.1 IGP 最短路径（OSPF / IS-IS）的盲目性：最短路堵死，次短路空转

机房 Clos 拓扑所有路径等长，靠 ECMP 即可均摊流量（见 [NET-06](./06-clos-topology.md)）；而广域网拓扑是非对称网格：设京沪直连光纤 $`P_1`$（`1350 km`，Metric `10`，`400 Gbps`）与经武汉中转路径 $`P_2`$（`1950 km`，Metric `24`，`400 Gbps`）并存。Dijkstra 算法只认 $`10 < 24`$——即便 $`P_1`$ 已满载丢包而 $`P_2`$ 完全空转，路由器仍将 `100%` 流量送入 $`P_1`$。叠加双平面 `1:1` 灾备红线（上限 `50%`）与突发余量，纯 IGP 骨干网安全稳态利用率长期被困在 `35%`。

### 3.2 MPLS `32 bit` 垫片头与分布式 RSVP-TE 的 $`O(N^2)`$ 状态墙

为绕行非最短空闲链路，RFC 3031 定义了 MPLS 体系架构 [[8]](https://datatracker.ietf.org/doc/html/rfc3031)（其配套编码标准 RFC 3032 定义了以太网类型 `0x8847` 与二层和 IP 头间的 `32 bit`（`4 B`）垫片头：`Label` `20 bit`、`EXP` `3 bit`——后由 RFC 5462 更名为 `TC`、`S` `1 bit` 栈底标志与 `TTL` `8 bit`）。配合 RSVP-TE（RFC 3209） [[9]](https://datatracker.ietf.org/doc/html/rfc3209)，头端跑 CSPF 算出满足带宽约束的路径，发 `Path/Resv` 信令逐跳预留带宽建立 LSP 隧道，但在大规模骨干网撞上三堵高墙：
1. **核心节点 $`O(N^2)`$ 软状态爆炸**：途经的每台核心路由器都须为每条全网状 LSP 维护状态并处理 `30 s` 周期刷新；`200` 站点 × `8` 优先级即产生超 `31` 万条会话状态。
2. **分布式贪心装箱碎片**：各头端独立跑自动带宽抢占，制造容量碎片与抢占震荡，SWAN 观测到即便是较繁忙链路的平均利用率也仅 `40%`–`60%`（仿真中仅能承载约 `60%` 的最优流量）[[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)。
3. **重算信令缓慢**：断纤后须等 IGP 泛洪（约 `150 ms`）加万条 LSP 排队重发 `Path/Resv`，恢复耗时达 `300`–`550 ms`。

### 3.3 集中式 SDN 流量工程：Google B4 的分级水填充与 Microsoft SWAN 的无拥塞步进

2013 年 ACM SIGCOMM 大会上同场发表的两篇里程碑论文——Google B4 [[10]](https://dl.acm.org/doi/10.1145/2486001.2486019) 与 Microsoft SWAN [[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)——宣告了软件定义广域网（SD-WAN TE）对跨数据中心骨干网的彻底重构。两家超大规模云厂商不约而同地洞察到一个关键事实：互联网公网流量不可控，但跨数据中心骨干网（Inter-DC WAN）承载的绝大部分流量受内部系统调度（B4 论文指出 Google 超过 `90%` 的内部应用流量走 B4），其中占比最大的是异步大数据复制与后台同步（搜索索引分发、日志归档、跨区存储副本、AI 样本与权重同步）。只要把全网拓扑视图与带宽分配权收归集中式 SDN 控制器，就能把长途链路利用率推近物理极限：

![集中式 SDN 流量工程将骨干网利用率从 35% 提至 98%](assets/10-dci-backbone-srv6/fig-05.svg)

对照上图拆解两套工业级架构的数学核心：

- **Google B4（分级最大最小公平分配，热点利用率推至近 `100%`）**：B4 将跨区流量按「站点对 × 应用优先级族（FG）」聚合，实时交互流量享高权重与最短路优先，异步拷贝设为弹性流 [[10]](https://dl.acm.org/doi/10.1145/2486001.2486019)。中心控制器以分段线性带宽函数做最大最小公平（类似水填充）迭代求解：优先满足高优业务，再将弹性复制流按比例拆散到多条次短隧道组，把最繁忙链路持续推至近 `100%`（全网长期均值约 `70%`）；同时借由 Bandwidth Enforcer 与边缘限速在拥塞或断纤时压低低优复制速率。后续 *B4 and After*（SIGCOMM 2018）引入两级分层拓扑应对百倍扩张，长期维持全网均值 `70%+`、热点走廊 `98%` [[20]](https://dl.acm.org/doi/10.1145/3230543.3230545)。
- **Microsoft SWAN（预留 `10%` 腾挪余量无拥塞步进）**：多台路由器异步刷写硬件转发表存在时间差，一次性下发可导致链路瞬态超载高达 `60%`（即达到额定容量的 `160%`）并引发严重丢包 [[11]](https://dl.acm.org/doi/10.1145/2486001.2486012)。SWAN 证明只要每条链路为严格无拥塞流量预留比例 $`s = \mathbf{10\%}`$ 的腾挪余量（Scratch Capacity，对应无拥塞承载上限 `90%`，余量本身可由容忍轻度拥塞的后台流量利用），控制器通过线性规划至多执行 $`K = \lceil 1/s \rceil - 1 = \mathbf{9}`$ 步（实测仅需 `1`–`3` 步）有序过渡，即可保证任意异步更新顺序下无拥塞等级流量不超 `100%`。

---

## 第 4 章 · Segment Routing（SR-MPLS 与 SRv6）：把隧道状态从中间路由器搬回源头数据包

集中式 SDN 控制器算出了最优的多路径分流权重后，底层转发面该拿什么机制把数据包真正送上那条「非最短绕行路径」？如果底层继续用 OpenFlow 逐条写流表，硬件 TCAM 容量几千条就满了；如果继续用 RSVP-TE 建隧道，核心路由器又回到了 $`O(N^2)`$ 软状态泥潭。2018 年成为正式标准的 Segment Routing（段路由，RFC 8402）终结了这个难题：它回归互联网端到端无状态哲学，把显式路径指令直接压进源头数据包头部，让全网中间路由器回归零隧道会话状态 [[12]](https://datatracker.ietf.org/doc/html/rfc8402)。

### 4.1 RFC 8402 源路由范式：Node SID 与 Adjacency SID 组合任意路径

Segment Routing 通过扩展 IS-IS / OSPF 一次性泛洪两类段标识，废除 LDP 与 RSVP [[12]](https://datatracker.ietf.org/doc/html/rfc8402)：
- **全局节点段（Node SID）**：指示沿途节点按 IGP 最短路（支持 ECMP）把包送抵指定节点（如上海 `16002`）；
- **局部邻接段（Adjacency SID）**：指示特定节点强制从某条本地物理邻接口发出（如武汉备线口 `9005`）。

北京头端只需在包头压入标签栈 `[16008, 9005, 16002]` 即可显式绕行武汉指定备线抵沪，核心路由器转发表规模仅 $`O(N + E_{\text{local}})`$，零每流隧道状态。

### 4.2 TI-LFA（RFC 9855）：`50 ms` 内拓扑无关无状态快重路由

传统 LFA 受拓扑几何限制易出微环路，保护覆盖率仅 `50%`–`70%`。TI-LFA（RFC 9855）基于无环可达集 P-Space 与无环汇入集 Q-Space 求解收敛后路径（当两者不相交时用额外 Adj-SID 桥接），将少量修复 SID（实测多数链路与节点保护仅需 `1`–`2` 个）作为备份下一跳预先写入硬件 FIB，可在任意二连通（two-connected）链路状态拓扑下提供 `100%` 保护覆盖 [[13]](https://datatracker.ietf.org/doc/html/rfc9855)。对比断纤（`t = 0 ms`）至 `600 ms` 时间轴（含 `300 ms`、`450 ms` 中段刻度）上的三种恢复窗口：

![TI-LFA 预装备份转发表，断纤后 50 ms 内无状态切流](assets/10-dci-backbone-srv6/fig-08.svg)

- **分布式 RSVP-TE 重算**：`150 ms` IGP 泛洪 + 排队 CSPF 与 `Path/Resv` 信令，耗时 `550 ms`；
- **eBGP + 硬件 BFD（`50ms×3`）**：`150 ms` 检出超时 [[7]](https://datatracker.ietf.org/doc/html/rfc5880)，刷新 FIB 合计 `220 ms`；
- **SR TI-LFA 本地切流**：光口 `LOS`（示意 `5 ms`）触发硬件直切预装备份 SID [[13]](https://datatracker.ietf.org/doc/html/rfc9855)，工程实测常在 `35 ms` 左右恢复，满足电信级 `50 ms` 保护目标。

### 4.3 SRv6 网络编程（RFC 8754 / RFC 8986）与 uSID 微段压缩（RFC 9603）

SRv6 直接用原生 IPv6 头统一数据中心、公有云与骨干网转发面 [[14]](https://datatracker.ietf.org/doc/html/rfc8754) [[15]](https://datatracker.ietf.org/doc/html/rfc8986)。RFC 8754 段路由扩展头（SRH）携带 `128 bit` 段列表与剩余段指针 `SL`（Segments Left）；RFC 8986 将每个 `128 bit` SID 编码为 `Locator : Function : Arguments`：高 `/48`（或 `/64`）`Locator` 供不支持 SRv6 的核心 Transit 节点按普通 IPv6 最长前缀线速转发，中间 `Function` 触发本地指令——`End`（`SL` 减 `1` 换目的地址）、`End.X`（`SL` 减 `1` 强制走指定邻接）、`End.DT4`（`SL = 0` 剥离外层头并按租户 VRF 查内层 IPv4 表交付）。

![SRv6 将路径指令编入包头，中间路由器零状态显式转发](assets/10-dci-backbone-srv6/fig-06.svg)

观察上图从头端 `SL = 2` → 核心节点零状态透传 → 锚点 `End.X`（`SL = 1`）绕开拥塞 → 尾端 `End.DT4`（`SL = 0`）剥离交付的全过程。经典 SRv6 曾受困于每个 `128 bit`（`16 B`）SID 开销过大（6 跳按 `H.Encaps.Red` 省略首段后需 `40 + 8 + 5 × 16 = 128 B`，完整 SRH 需 `144 B`）。RFC 9800（NEXT-CSID / uSID 微段压缩） [[16]](https://datatracker.ietf.org/doc/html/rfc9800) 通过提取公共 `32 bit` 前缀块，将单个 `128 bit` 目的地址当作硬件左移寄存器，一次性塞入最多 6 个 `16 bit` 微段指令（`32 + 6 × 16 = 128 bit`），使 6 跳显式路径在省略 SRH 时总封装压缩至仅 `40 B`（纯 IPv6 头；携带单容器完整 SRH 时为 `40 + 8 + 16 = 64 B`），兼顾低开销与纯 IPv6 硬件线速转发。

Linux 内核（`4.10+` 支持 `seg6` 头端封装，`4.14+` 引入 `seg6local`，下例 `End.DT4 vrftable` 需 `5.14+`）可直接用 `iproute2` 压入与终结 SRv6 路径：

```bash
$ sudo sysctl -w net.ipv6.conf.all.seg6_enabled=1 net.ipv6.conf.eth0.seg6_enabled=1
# 头端将去往异地私网 10.32.0.0/16 的流量压入武汉 End.X 与上海 End.DT4 两跳路径
$ sudo ip route add 10.32.0.0/16 encap seg6 mode encap \
    segs 2001:db8:a8::e001,2001:db8:a2::d004 dev eth0
# 尾端绑定本地 End.DT4，剥离外层头后查 VRF 表 100 交付内层 IPv4
$ sudo ip -6 route add local 2001:db8:a2::d004/128 encap seg6local \
    action End.DT4 vrftable 100 dev vrf-prod
```

### 4.4 跨机房链路加密选型与 MTU 开销复算：MACsec vs IPsec vs WireGuard

光缆出机房入市政管井后存在弯曲漏光分光窃听风险，DCI 流量须强制加密：
1. **IEEE 802.1AE MACsec（二层逐跳线速加密，裸纤与波长专线首选）** [[17]](https://standards.ieee.org/ieee/802.1AE/6768/)：插入 `16 B` SecTAG 与 `16 B` AES-GCM ICV，固定开销仅 `32 B`；交换芯片与 `400ZR+` 模块内置硬件流水线，可跑满 `400 Gbps` 线速且时延 `< 1 μs`，但无法穿透三层 MPLS 路由网络。
2. **IPsec ESP 隧道与 WireGuard（三层端到端加密，跨 MPLS/公网必选）**：IPsec ESP 开销 `56`–`72 B`，WireGuard（IPv6）固定 `80 B`。若无网卡硬件卸载（`esp-hw-offload`），单条软件 IPsec SA 因序列号锁与单核 AES 限制常卡在 `3`–`10 Gbps`，跑满百 G 须配置 Per-CPU 多流 SA。

叠加封装与加密后必须复算内层 MTU 与 TCP MSS（防 PMTUD 黑洞，见 [NET-01](./01-l2-l3-mtu.md)）：

```bash
# 1. 标准 1500 B MTU + 二层 MACsec (32 B 开销，通常交换口调至 1532 B 即可对上层完全透明)
$ python3 tools/arith.py mtu 1500 32
inner MTU 1468 B, TCP MSS 1428 B, wire payload efficiency 92.85%

# 2. 标准 1500 B MTU + IPv4 IPsec ESP 隧道模式 (56 B 开销；SRv6 uSID 6 跳无 SRH 为 40 B、带单容器 SRH 为 64 B)
$ python3 tools/arith.py mtu 1500 56
inner MTU 1444 B, TCP MSS 1404 B, wire payload efficiency 91.29%

# 3. 标准 1500 B MTU + IPv6 IPsec ESP 隧道模式 (72 B 开销)
$ python3 tools/arith.py mtu 1500 72
inner MTU 1428 B, TCP MSS 1388 B, wire payload efficiency 90.25%

# 4. 标准 1500 B MTU + 经典 SRv6 3-SID 简化 SRH (H.Encaps.Red 省去 16 B 首段：40B IPv6 + 8B SRH + 2×16B = 80 B；完整 SRH 为 96 B)
$ python3 tools/arith.py mtu 1500 80
inner MTU 1420 B, TCP MSS 1380 B, wire payload efficiency 89.73%

# 5. 自控裸纤/波分骨干网全链路开启 9000 B 巨型帧 + 80 B SRv6 封装
$ python3 tools/arith.py mtu 9000 80
inner MTU 8920 B, TCP MSS 8880 B, wire payload efficiency 98.25%
```

工程结论一目了然：在自控裸纤与 OTN 波长专线上，底层物理口 MTU 都要开启到 `9100`–`9216 B`（上例 `9000 B` 下即便套上 `80 B` SRv6 头，有效载荷效率仍高达 `98.25%`，且对机房内标准 `1500 B` 业务包完全零分片透明）；若底层受制于第三方 MPLS 专线或公网固定 `1500 B` 限制，必须在 DCI 边界路由器同步调低隧道逻辑口 MTU（如扣减 `72 B` 设为 `1428 B`）并挂载 `TCP MSS Clamping` 规则将经过的 SYN 包 MSS 钳制到 `1388 B`（或 SRv6 `80 B` 下的 `1380 B`）。

---

## 第 5 章 · 跨机房网络质量劣化（高延迟、乱序、光衰灰障）的排障实战

在跨机房日常运维中，「光缆被完全挖断」反而是最好处理的故障——光口立即 `LOS`、BFD 在 `150 ms` 内（或 TI-LFA 在 `35 ms` 内）自动把流量切走，业务仅感知一次百毫秒级抖动。真正让研发和 SRE 彻夜难眠的，是链路物理状态保持 `UP`、BGP 心跳不断连、但跨区核心服务大面积超时跌零的「灰障（Gray Failure）」。

### 5.1 光衰灰障与 FEC 悬崖效应：为什么 `0.01%` 丢包能废掉整条百 G 跨区专线

当人井接头盒受潮使接收光功率跌至 `-13.8 dBm`（尚未触发 `-14 dBm` 关断，端口仍 `UP`）时，瞬时噪声开始偶发冲破 FEC 纠错门限（`fec_uncorrectable_blocks > 0`），产生 `0.01%`–`0.1%` 的二层 FCS 残余丢包。传统丢包驱动拥塞控制遇单包丢失即大幅削减窗口（如 CUBIC 削减 `30%`）并在 `50 ms` RTT 下缓慢爬坡；以经典的 TCP Reno Mathis 宏观上界公式（`MSS = 1460 B`、`C = 1`）[[18]](https://dl.acm.org/doi/10.1145/263932.264023) $`\text{BW}_{\max} \le (\text{MSS} \times 8) / (\text{RTT} \times \sqrt{p})`$ 为基准，调用 `arith.py mathis` 复算同城 `10 ms` 与跨区 `50 ms` RTT 在五档丢包率下的单流上限（纵轴上限 `400 Mbps`）：

![50 ms 链路上 0.01% 丢包即将单流吞吐压至 23.36 Mbps](assets/10-dci-backbone-srv6/fig-07.svg)

- **同城 `10 ms` RTT**：丢包率 `0.001%`、`0.01%`、`0.05%`、`0.1%`、`0.5%` 对应单流上限依次为 `369.35 Mbps`、`116.8 Mbps`（`116.80 Mbps`）、`52.23 Mbps`、`36.94 Mbps`、`16.52 Mbps`；
- **跨区 `50 ms` RTT**：`0.001%` 时仅 `73.87 Mbps`；一旦越过 FEC 悬崖出现 `0.01%` 丢包，百 G 专线上单条 Reno 流按 Mathis 上界即被锁死在 `23.36 Mbps`（CUBIC 按 RFC 9438 的 $`p^{-3/4}`$ 模型在同条件下也仅约 `26.03 Mbps`）。升至 `0.05%`、`0.1%`、`0.5%` 时更跌至 `10.45 Mbps`、`7.39 Mbps`、`3.3 Mbps`（`3.30 Mbps`）。

根治须双管齐下：网络侧监控 `fec_uncorrectable_blocks > 0` 自动执行路由 Cost-out（`max-metric`）隔离灰障链路；主机侧对跨区网段按路由切换 TCP BBR（见 [NET-03](./03-tcp-congestion.md)）。

### 5.2 往返非对称路径与跨封装流哈希失真引发的乱序（Out-of-Order）

物理零丢包但接收端 `TCPOFOQueue` 上升触发假性重传，源于两类问题：
1. **往返非对称绕行**：A→B 走 `12 ms` 裸纤而 B→A 因 `MED`/`Local_Pref` 失配误走 `28 ms` 备线（若单侧过有状态防火墙更会直接断流，见 [NET-02](./02-ip-routing-ecmp.md)），须双向对跑 `mtr -r -c 100 -z` 核对跳点。
2. **不等长逐包轮询或隧道哈希极化**：不等长广域路径不能开启逐包喷洒；SRv6 入口须开启 IPv6 Flow Label 五元组哈希映射，兼顾同流保序与多流散列。

### 5.3 跨机房 DiffServ QoS 四队列隔离：用 `CS1` 拾荒队列管住备份洪流

为什么每天凌晨 `02:00` 离线团队一定时拉起 ClickHouse 跨区冷备、MySQL 物理快照拷贝或百 GiB 级大模型权重分发，核心交易链路的跨区 RPC P99 时延就立刻从 `14 ms` 升到 `95 ms`？回想第 2.3 节算过的深缓冲双刃剑：Jericho2 边界路由器拥有多达 `8 GiB` 的 HBM 深缓冲；如果大块异步复制流量与在线实时 RPC 混在同一个默认先入先出队列（`BE`）里，几条并发复制大流在几毫秒内就能把对应端口 VOQ 灌出上百 MiB 积压，迫使混在队伍里的小尺寸在线 RPC 报文陪着大流苦苦排队几十毫秒（Bufferbloat 队头膨胀）。

根治之道是依据 IETF RFC 4594（DiffServ 服务等级配置准则） [[19]](https://datatracker.ietf.org/doc/html/rfc4594)，在全网 DCI 边界与骨干路由器上基于 IP 头 `6 bit` DSCP（Differentiated Services Code Point）实施严格的四级硬件队列隔离（注意命令行工具 `ping -Q` 传入的是完整 `8 bit` `ToS / Traffic Class` 字节，其高 6 位为 DSCP、低 2 位为 ECN，故数值关系为 $`\text{ToS} = \text{DSCP} \times 4`$）：

| 业务等级 | 标准类别与 DSCP 十进制 | `ping -Q` 十六进制 `ToS` | 骨干路由器硬件调度策略 | 典型跨机房承载流量 |
|---|---|---|---|---|
| 1. 实时控制级 | `EF`（Expedited Forwarding，`46`） / `CS6`（`48`） | `0xb8`（`46 × 4 = 184`） | 严格绝对优先队列（Strict Priority PQ），硬限速上限 `10%` 防饿死下层 | BFD/BGP 路由协议、Etcd/Raft 跨区选主心跳、实时音视频信令 |
| 2. 核心在线级 | `AF31` / `AF21`（Assured Forwarding，`26` / `18`） | `0x68` / `0x48` | 加权公平队列（WFQ / DWRR）高保底带宽权重（如 `50%`）+ 浅队列 ECN | 在线微服务跨区同步 RPC、分布式数据库事务提交日志（Redo/WAL） |
| 3. 普通默认级 | `BE` / `DF`（Best Effort，`0`） | `0x00` | 标准 DWRR 保底权重（如 `35%`）+ WRED 尾丢弃保护 | 常规内部 API、监控指标上报、普通文件拉取 |
| 4. 后台拾荒级 | `CS1`（Scavenger 拾荒者队列，`8`） | `0x20`（`8 × 4 = 32`） | 最低优先级 DWRR（拥塞时保底配额仅 `1%`–`5%`），空闲时可借用 `100%` 剩余带宽 | 全量冷备快照、跨区数据仓库同步、镜像预热、AI Checkpoint 异步归档 |

这套四队列设计中最关键的工程利器就是第 4 级 `CS1` 拾荒者队列（Scavenger Class） [[19]](https://datatracker.ietf.org/doc/html/rfc4594)：应用侧只需在备份进程（如 `rsync`、`rclone` 或对象存储复制 SDK）调用 `setsockopt(fd, IPPROTO_IP, IP_TOS, &tos, sizeof(tos))` 写入 `0x20`（或由宿主机 eBPF `cgroup/sockops` 按容器标签自动统一染色为 `DSCP 8`）。平时夜深人静骨干空闲时，`CS1` 队列可以毫无限制地借走 `95%` 以上的跨区专线带宽全速跑完备份；一旦白天早高峰在线 RPC（`AF31`）与控制心跳（`EF`）涌入，路由器硬件调度器在微秒级立即优先排空高优 VOQ，把 `CS1` 压回 `5%` 角落自己慢慢排队，实现「既把昂贵专线总利用率喂饱到 `90%+`，又让在线 RPC 感受不到一丝排队毛刺」的双赢。

---

## 第 6 章 · Runbook：DCI 专线选型验收、SRLG 同沟审计与跨机房丢包抖动排障清单

当新开通一条跨城裸纤/专线验收交付，或线上突报跨机房接口超时、吞吐跌零时，按以下决策树与 12 项标准化清单 自底向上逐层定界：

![跨机房劣化按光层、封装、QoS 队列与窗口四路定界](assets/10-dci-backbone-srv6/fig-09.svg)

- [ ] **1. 审计双专线全程 KMZ 地理路由与出局井异向隔离（防 SRLG 同沟双断）**：在新专线交付及每半年巡检时，向两家运营商索取端到端光缆 `.kmz` 经纬度文件导入 GIS 工具比对，并现场勘查数据中心建筑红线通信人井。判据：主备光缆必须分别从机房南北（或东西）两个独立出局井引出，全程无共用中继机房，跨江大桥、隧道与铁路涵洞等咽喉段物理水平间距必须 `> 500 m`；严禁出现间距 `0 m` 的同沟或同缆异芯伪双线。
- [ ] **2. 核查光模块 DOM 收发光功率与 `3 dB` 基线衰减偏移**：在边界路由器或直连主机执行 `sudo ethtool -m <iface>`（SONiC 执行 `show interfaces transceiver eeprom <iface> -d`），读取各通道 `Receiver signal average optical power` 与模块温度。判据：接收光功率必须高于模块 `low warning` 阈值至少 `2 dB`（例如远离 `-14 dBm` 告警红线），且较开通验收基线衰减偏移不得 `>3 dB`；温度宜 `< 65 °C`。若超标，优先用光纤端面显微镜检查并用无尘擦纤棒清洁 ODF 跳线头。
- [ ] **3. 监控 Pre-FEC 误码率斜率与 Post-FEC 未修复码字（抓光衰灰障悬崖）**：间隔 `10 s` 连续采集 `ethtool --show-fec <iface>` 与 `ethtool -S <iface> | grep -E 'fec|crc|fcs|rx_err'`。判据：`fec_uncorrectable_blocks`（`uncorrected`）与 `rx_crc_errors` 增量必须严格等于 `0`。只要 `uncorrected > 0`，即确诊跨越 FEC 悬崖进入丢包灰障，须立即通过路由 `max-metric` 切走流量；若 `uncorrected == 0` 但 `fec_corrected_blocks` 增速较上周突增两个数量级，列为光衰预警工单择机夜维处理。
- [ ] **4. 严禁跨机房裸拉大二层，验收边界三层隔离或 EVPN BUM 风暴限速**：审计 DCI 互联口配置（`show running-config interface <dci-port>`）。判据：首选纯三层 `/31` 点对点路由口；若因遗留业务确需启用 BGP EVPN 延伸二层，必须确认已开启 `arp-suppression`、分布式 Anycast 网关，且 DCI 物理口已配置硬件广播/未知单播 `storm-control` 上限 `≤ 0.5%`。
- [ ] **5. 验证 DCI 边界路由器深缓冲规格与硬件 BFD 快速收敛**：核对广域边界设备芯片型号及 BFD 会话状态（FRR/SONiC 执行 `vtysh -c "show bfd peers"`）。判据：承载 `≥ 40 Gbps` 且 RTT `≥ 10 ms` 的跨区边界严禁用浅缓冲 ToR 交换机充任，须配备 GiB 级 HBM 深缓冲路由芯片；eBGP 邻居必须绑定硬件卸载 BFD（推荐 `50 ms × 3 = 150 ms` 或 `10 ms × 3 = 30 ms`），实测拔纤切流中断窗口 `< 200 ms`（启用 SR TI-LFA 时实测 `< 50 ms`）。
- [ ] **6. 探测跨机房隧道内层真实无分片 MTU 与 `TCP MSS Clamping`**：在叠加了 SRv6（如经典 3-SID 简化 SRH `80 B`，或 uSID 无 SRH `40 B` / 单容器 SRH `64 B`）、IPsec ESP（`72 B`）或 WireGuard（`80 B`）的双机房业务节点间，执行禁止分片探测 `ping -M do -s 1392 <对端私网IP>`（对应 `1420 B` 内层 IP 包）。判据：裸纤/OTN 底层物理口宜统一开启 `MTU >= 9100` 以保证内层 `1500 B` 零分片通过；若受限于三方 `1500 B` 专线，必须确认边界已配置 `nft`/`iptables TCPMSS` 钳制规则，消除大报文静默卡死黑洞。
- [ ] **7. 双向 `mtr` 对照审计跨区去回程路径对称性**：在机房 A 与机房 B 的对等探测机上同时反向执行 `mtr -r -w -c 100 -z <对端IP>`，比对每一跳路由器的 IP、自治系统号与逐跳 RTT 跃变点。判据：正常状态下往返路径应经过同一对专线通道且 RTT 相符（如 `1350 km` 陆缆实测约 `13.22 ms`）；若单向 RTT 突增 `15 ms` 以上或出现公网 AS 号，立即核查双侧 BGP `Local_Preference` 与 `MED` 导出策略是否失配导致单边绕行。
- [ ] **8. 核查跨封装 ECMP 负载均衡熵值与接收端乱序计数**：在接收端执行 `nstat -az | grep -E 'TCPOFOQueue|TCPSpuriousRtxHostQueues'`，并在路由器检查隧道封装流标签策略。判据：严禁在不等长广域链路上开启逐包轮询（Per-Packet Spraying）；采用 SRv6 封装时确认已开启 `seg6 flowlabel` 内层五元组哈希透传，避免单条隧道打爆单一 ECMP 成员口。
- [ ] **9. 用 `ping -Q` 分 DSCP 队列拨测，揪出后台复制挤占在线队列**：当线上报跨区 RPC 延迟飙高时，在同一台机器并行启动两条携带不同 DSCP 标记的探测流——高优实时队列 `ping -Q 0xb8 -i 0.1 -c 100 <对端IP>`（`EF`）与后台拾荒队列 `ping -Q 0x20 -i 0.1 -c 100 <对端IP>`（`CS1`）及默认队列 `ping -Q 0x00`。判据：若 `0x00`/`0x20` 的 RTT 升至 `80 ms` 而 `0xb8` 稳如直线停在物理底线 `13 ms`，说明物理光路完全健康，纯粹是低优队列被大流灌满；若连高优队列也一起飙高，则检查备份任务是否未染色为 `CS1` 混入了高优队列，或边界出口未下发 DiffServ 调度策略。
- [ ] **10. 巡检二层 MACsec 或三层 IPsec 硬件卸载与多核扩展水位**：对开启加密的 DCI 链路，执行 `ip macsec show`（或路由器 `show macsec status`）及 IPsec 网关 `ip -s xfrm state`、`mpstat -P ALL 1 3`。判据：裸纤直连优先采用交换口硬件线速 `802.1AE MACsec`（`32 B` 开销）；若使用主机/软路由 IPsec 跑 `10 Gbps` 以上流量，必须开启网卡硬件卸载（`esp-hw-offload`）或多队列 Child SA，防止单核软中断打满 `100%` 丢包。
- [ ] **11. 调优跨区长肥管道主机 Socket 读写缓冲上限（匹配 `596.05 MiB` 级 BDP）**：在承担跨区高吞吐同步的存储或网关宿主机执行 `sysctl net.ipv4.tcp_rmem net.ipv4.tcp_wmem net.core.rmem_max net.core.wmem_max`。判据：Linux `6.15` 及以前主流发行版默认 `tcp_rmem` 最大值仅 `6 MiB`（`6.16+` 已调高至 `32 MiB`），在 `50 ms` RTT 链路上 `6 MiB` 上限会把单连接理论吞吐压在 `6 MiB × 8 / 0.05 s ≈ 1.0 Gbps` 以内。跨区大吞吐专机应按单流目标速率对应的 BDP 上调 `rmem_max/wmem_max` 与 `tcp_rmem/wmem` 第三项（例如单流目标 `10 Gbps × 50 ms` 需调至 `67108864` 即 `64 MiB` 以上；整口 `100 Gbps × 50 ms` 总 BDP 达 `596.05 MiB`）。
- [ ] **12. 跨地域长距离传输节点切换 TCP BBR 抵御残余随机丢包**：在跨区网关、CDN 回源与异地同步节点执行 `sysctl net.ipv4.tcp_congestion_control` 与 `ss -ti dst <异地网段>`。判据：确认跨广域网长 RTT 连接已启用 `bbr` 配合 `tc fq` 步调调度（注意机房内部浅缓冲东西向若启用了 DCTCP，可通过按目标路由前缀绑定不同拥塞控制算法 `ip route change <异地CIDR> ... congctl bbr` 实现机房内 DCTCP 与跨机房 BBR 精准共存）。

## 延伸阅读

- 📎 [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：长肥管道带宽时延积（BDP）、窗口缩放因子（Window Scale）、Mathis 吞吐上界推导以及丢包型 CUBIC 与模型驱动型 BBR 的行为差异。
- 📎 [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：当流量走出自有专线骨干网进入全球公共互联网时，如何通过多线 Peering/Transit、RPKI 防劫持、Anycast 与权威 DNS GSLB 调度公网南北向入口。
- 📎 [NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md)：`4.90 ms / 1000 km` 光纤时延怎样反向决定分布式存储同步复制半径、两地三中心与异地多活单元化切流架构（应用层故障演练与切流协同亦可对照 [SRE-RunBook 第 13 篇](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)）。
- 📎 [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：跨地域骨干网在自动流量工程与 BGP 路由变更时如何设置熔断门禁，防止一次错误策略推送演变成全球级联断网。
- 📎 [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：光纤传播时延 `fiber`、长肥管道 `bdp`、隧道有效载荷 `mtu`、Mathis 吞吐上限 `mathis` 与 `bfd` 检测窗口的一键复算参考。

## 参考文献

[1] ITU-T. Spectral grids for WDM applications: DWDM frequency grid. Recommendation G.694.1 (2020) [https://www.itu.int/rec/T-REC-G.694.1](https://www.itu.int/rec/T-REC-G.694.1)

[2] Optical Internetworking Forum (OIF). Implementation Agreement 400ZR (OIF-400ZR-02.0) (2022) [https://www.oiforum.com/technical-work/implementation-agreements-ias/](https://www.oiforum.com/technical-work/implementation-agreements-ias/)

[3] Kireeti Kompella & Yakov Rekhter (Eds.). Routing Extensions in Support of Generalized Multi-Protocol Label Switching (GMPLS). RFC 4202 (2005) [https://datatracker.ietf.org/doc/html/rfc4202](https://datatracker.ietf.org/doc/html/rfc4202)

[4] Ramakrishnan Durairajan, Paul Barford, Joel Sommers & Walter Willinger. InterTubes: A Study of the US Long-haul Fiber-optic Infrastructure (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787499](https://dl.acm.org/doi/10.1145/2785956.2787499)

[5] Ali Sajassi, Rahul Aggarwal, Nabil Bitar, Aldrin Isaac, Jim Uttaro, John Drake & Wim Henderickx. BGP MPLS-Based Ethernet VPN. RFC 7432 (2015) [https://datatracker.ietf.org/doc/html/rfc7432](https://datatracker.ietf.org/doc/html/rfc7432)

[6] Broadcom Inc. StrataDNX Jericho2 (BCM88690) Product Overview [https://www.broadcom.com/products/ethernet-connectivity/switching/stratadnx/bcm88690](https://www.broadcom.com/products/ethernet-connectivity/switching/stratadnx/bcm88690)

[7] Dave Katz & Dave Ward. Bidirectional Forwarding Detection (BFD). RFC 5880 (2010) [https://datatracker.ietf.org/doc/html/rfc5880](https://datatracker.ietf.org/doc/html/rfc5880)

[8] Eric Rosen, Arun Viswanathan & Ross Callon. Multiprotocol Label Switching Architecture. RFC 3031 (2001) [https://datatracker.ietf.org/doc/html/rfc3031](https://datatracker.ietf.org/doc/html/rfc3031)

[9] Daniel Awduche, Lou Berger, Der-Hwa Gan, Tony Li, Vijay Srinivasan & George Swallow. RSVP-TE: Extensions to RSVP for LSP Tunnels. RFC 3209 (2001) [https://datatracker.ietf.org/doc/html/rfc3209](https://datatracker.ietf.org/doc/html/rfc3209)

[10] Sushant Jain, Alok Kumar, Subhasree Mandal, Joon Ong, Leon Poutievski, Arjun Singh, Subbaiah Venkata, Jim Wanderer, Junlan Zhou, Min Zhu, Jon Zolla, Urs Hölzle, Stephen Stuart & Amin Vahdat. B4: Experience with a Globally-Deployed Software Defined WAN (ACM SIGCOMM, 2013) [https://dl.acm.org/doi/10.1145/2486001.2486019](https://dl.acm.org/doi/10.1145/2486001.2486019)

[11] Chi-Yao Hong, Srikanth Kandula, Ratul Mahajan, Ming Zhang, Vijay Gill, Mohan Nanduri & Roger Wattenhofer. Achieving High Utilization with Software-Driven WAN (SWAN) (ACM SIGCOMM, 2013) [https://dl.acm.org/doi/10.1145/2486001.2486012](https://dl.acm.org/doi/10.1145/2486001.2486012)

[12] Clarence Filsfils, Stefano Previdi, Les Ginsberg, Bruno Decraene, Stephane Litkowski & Rob Shakir. Segment Routing Architecture. RFC 8402 (2018) [https://datatracker.ietf.org/doc/html/rfc8402](https://datatracker.ietf.org/doc/html/rfc8402)

[13] Ahmed Bashandy, Stephane Litkowski, Clarence Filsfils, Pierre Francois, Bruno Decraene & Daniel Voyer. Topology Independent Fast Reroute Using Segment Routing. RFC 9855 (2025) [https://datatracker.ietf.org/doc/html/rfc9855](https://datatracker.ietf.org/doc/html/rfc9855)

[14] Clarence Filsfils, Darren Dukes, Stefano Previdi, John Leddy, Satoru Matsushima & Daniel Voyer. IPv6 Segment Routing Header (SRH). RFC 8754 (2020) [https://datatracker.ietf.org/doc/html/rfc8754](https://datatracker.ietf.org/doc/html/rfc8754)

[15] Clarence Filsfils, Pablo Camarillo, John Leddy, Daniel Voyer, Satoru Matsushima & Zhenbin Li. Segment Routing over IPv6 (SRv6) Network Programming. RFC 8986 (2021) [https://datatracker.ietf.org/doc/html/rfc8986](https://datatracker.ietf.org/doc/html/rfc8986)

[16] Weiqiang Cheng (Ed.), Clarence Filsfils, Zhenbin Li, Bruno Decraene & Francois Clad (Ed.). Compressed SRv6 Segment List Encoding. RFC 9800 (2025) [https://datatracker.ietf.org/doc/html/rfc9800](https://datatracker.ietf.org/doc/html/rfc9800)

[17] IEEE Computer Society. IEEE Standard for Local and Metropolitan Area Networks — Media Access Control (MAC) Security (IEEE Std 802.1AE-2018) [https://standards.ieee.org/ieee/802.1AE/6768/](https://standards.ieee.org/ieee/802.1AE/6768/)

[18] Matthew Mathis, Jeffrey Semke, Jamshid Mahdavi & Teunis Ott. The Macroscopic Behavior of the TCP Congestion Avoidance Algorithm (ACM SIGCOMM CCR, 1997) [https://dl.acm.org/doi/10.1145/263932.264023](https://dl.acm.org/doi/10.1145/263932.264023)

[19] Jozef Babiarz, Kwok Ho Chan & Fred Baker. Configuration Guidelines for DiffServ Service Classes. RFC 4594 (2006) [https://datatracker.ietf.org/doc/html/rfc4594](https://datatracker.ietf.org/doc/html/rfc4594)

[20] Chi-Yao Hong, Subhasree Mandal, Mohammad Al-Fares, Min Zhu, Richard Alimi, Kondapa Naidu B., Chandan Bhagat, Sourabh Jain, Jay Kaimal, Shiyu Liang, Kirill Mendelev, Steve Padgett, Faro Rabe, Saikat Ray, Malveeka Tewari, Matt Tierney, Monika Zahn, Jonathan Zolla, Joon Ong & Amin Vahdat. B4 and After: Managing Hierarchy, Partitioning, and Asymmetry for Availability and Scale in Google's Software-Defined WAN (ACM SIGCOMM, 2018) [https://dl.acm.org/doi/10.1145/3230543.3230545](https://dl.acm.org/doi/10.1145/3230543.3230545)

---

上一篇：[NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md) · [目录](./README.md) · 下一篇：[NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)


