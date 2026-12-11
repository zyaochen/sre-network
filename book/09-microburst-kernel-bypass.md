# NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP

> **一句话**：数据中心东西向网络的尾延迟毛刺与高包率丢弃同时卡在两道物理边界上——机架顶（ToR）商用浅缓冲交换芯片仅靠 `32`–`165 MB` 片上共享 SRAM 吸收微秒级多对一扇入（`16×25 Gbps` 同步突发 `50 μs` 即可瞬时堆出 `1.79 MiB` 队列冲破动态阈值并诱发 `200 ms` TCP 超时重传），而通用 Linux 内核协议栈逐包分配 `sk_buff` 的单核吞吐天花板停在 `1.2`–`2.0 Mpps`（远低于 `100 Gbps` 最小帧线速 `148.8 Mpps`）；用发端 EDT 步调与浅队列阈值 ECN（DCTCP）压平微突发，再按场景分层选用原生 XDP/AF_XDP 或 DPDK 全旁路，才能在不牺牲系统可观测性的前提下守住百微秒级确定性时延。
>
> 🎯 **这篇文档解决什么问题**：线上运维常遇到两类看似矛盾的故障：一是 Prometheus 上 `rate(ifOutOctets[1m])` 显示交换机端口平均带宽利用率只有 `15%`，但分布式存储、Redis MGET 或搜索聚合业务却频繁报出 `200 ms` 级的 P999 尾延迟尖刺，且端口 `tx_discards` 持续跳增；二是四层负载均衡器或边界清洗节点带宽尚未过半，CPU 软中断却全核打满至 `100%` 开始狂丢 `64 B` 小包。本篇从交换机片上 MMU 共享缓冲机制与排队论出发，算清微突发（Microburst）与 TCP Incast 的定量边界，拆解 ECN/DCTCP 与主机侧 Earliest Departure Time（EDT）步调发包的协同控制闭环，并横向评测 Linux 内核栈、XDP、`AF_XDP` 与 DPDK 的架构代价与选型准则。
>
> 使用方式：第 1 章解释分钟级监控为何漏掉微秒级满载尖峰，并核算商用浅缓冲芯片、动态阈值 $`\alpha`$ 与 Appenzeller 缓冲公式；第 2 章复算多对一 Incast 扇入积压字节、TCP `RTO_MIN` 尾延迟坍缩与 M/M/1 排队发散曲线；第 3 章拆解 RFC 3168 ECN 位、DCTCP 浅阈值比例缩窗、主机 `tc fq`/EDT 步调及交换机微秒级遥测（BST/INT/MoD）；第 4 章对比内核 `sk_buff` 路径、XDP 驱动钩子、`AF_XDP` 零拷贝、DPDK 轮询旁路与 `io_uring` 发送零拷贝；第 5 章复盘盲扩缓冲制造队头膨胀、中间设备洗白 ECN 位与盲目上 DPDK 丢失可观测性等生产误区。正在排障微突发丢包或高速数据面瓶颈，可直接翻到第 6 章执行 12 项 Runbook 清单。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **分钟级 SNMP/Prometheus 监控会把 `50 μs` 线速突发平均稀释 $`1.2 \times 10^6`$ 倍，只看带宽均值永远抓不到微突发丢包**。在 `100 Gbps` 端口上，持续 `50 μs` 的满载突发足以灌入 `625,000 B`（`0.60 MiB`）报文，但摊入 `60 s` 采样窗口后仅拉高平均利用率约 `0.000083%` [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。定界微突发必须直接读取交换机端口出向丢包计数（`ifOutDiscards` / `tx_discards`）与片上缓冲峰值水位寄存器（Broadcom BST）。
- **商用交换芯片带宽每翻 16 倍片上 SRAM 仅涨约 5 倍，单口微秒级缓冲余量随速率升级持续收窄**。从 `3.2 Tbps` 的 Trident 3（`32 MB`）演进至 `51.2 Tbps` 的 Tomahawk 5（`165 MB`），折合每 `100G` 端口均摊缓冲从 `1.00 MB`（满载排空时间 `80.0 μs`）缩水至 `0.32 MB`（`25.8 μs`），与配备 `8 GB` 片外 HBM 的广域边界路由器芯片（StrataDNX Jericho2 单芯片 `4.8 Tbps` 全双工，每 `100G` 口约 `166.7 MB`、`13.3 ms`）存在两个数量级的物理鸿沟 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。
- **Partition/Aggregate 多对一同步扇入是浅缓冲首要原因，单次尾丢包会被 TCP `RTO_MIN` 放大成 `200 ms` 级请求停顿**。`16` 台 `25 Gbps` 存储或计算节点向同机架 `100 Gbps` 聚合节点同步回复 `50 μs`，瞬时汇聚 `400 Gbps` 入向流量，净积压速率达 `300 Gbps`，瞬间堆起 `1,875,000 B`（`1.79 MiB`）队列冲破端口动态阈值 $`\alpha`$，导致窗口尾部报文被丢弃且凑不够 3 个重复 ACK，迫使发送端苦等 Linux 默认 `200 ms` `TCP_RTO_MIN` [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604) [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
- **化解东西向微突发靠「交换机浅阈值 ECN + DCTCP 比例缩窗 + 发端 EDT 步调」，绝不能靠换深缓冲硬扛**。DCTCP 在交换机队列刚越过极浅阈值 $`K`$（原论文与 Linux 文档给出的经验值为 `1 Gbps` 口 `20 包` / `30 KB`、`10 Gbps` 口 `65 包` / `100 KB`，高速端口按 $`(C \times \text{RTT})/7`$ 相应放大）时立即改写 IP 头 `CE=11` 标志，发送端按标记字节占比 $`\alpha`$ 执行 $`\text{cwnd} \leftarrow \text{cwnd} \times (1 - \alpha / 2)`$ 平滑缩窗 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[8]](https://datatracker.ietf.org/doc/html/rfc8257)；配合宿主机 `tc qdisc fq`（基于最早出发时间 EDT）把 `64 KiB` TSO 超级包按微秒级时间轴均匀发往线缆 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)，既保住满吞吐又将排队压在百微秒内。
- **突破单核 `1.2`–`2.0 Mpps` 包率墙时，云原生节点与四层网关首选原生 XDP / `AF_XDP`，专有转发网元再选 DPDK**。`100 Gbps` 以太网最小 `64 B` 帧线速高达 `148.8 Mpps`；原生 XDP 在网卡驱动分配 `sk_buff` 之前挂载 eBPF 程序，单核 `XDP_DROP` 即可跑出 `24.0 Mpps`（同口转发 `XDP_TX` 略低），也可经 `AF_XDP` 零拷贝直送用户态，同时完整保留 Linux 路由、BGP 与 SSH 控制面 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[14]](https://docs.kernel.org/networking/af_xdp.html) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)；DPDK 全轮询旁路在同一测试平台上单核丢弃可达 `43.5 Mpps`（随硬件世代更高），但必须付出独占物理核 `100%` 空转与标准内核观测工具失效的运维代价 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

本篇将全书四个核心维度推进至微秒级队列与千万级包率战场：连通与寻址延伸至 IP 头 2 比特 ECN 编码透传、XDP 驱动层二/三层头原地改写封装（如 Katran IPIP/GUE）与 VFIO 用户态硬件地址映射；容量与排队聚焦片上共享 SRAM 动态阈值切分、Appenzeller 统计复用缓冲缩放、Incast 扇入积压算术与 M/M/1 高利用率发散；故障域与收敛揭示单一慢分片尾丢包如何拖垮整次分布式聚合请求，以及未隔离 CPU 的 DPDK 轮询线程被抢占后怎样引发全网口断流；可观测与护栏打通交换机微秒级峰值水位（BST）、丢包镜像（MoD）、内核 ECN 协商计数器与 `bpftool` 数据面审计。

![东西向数据面同时受制于浅缓冲微突发与单核包率墙](assets/09-microburst-kernel-bypass/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与配置工具 |
|---|---|---|---|
| 第 1 章 · 监控盲区与浅缓冲芯片 | 带宽均值仅 15% 为何还在狂丢包？ToR 芯片到底有多少缓冲？ | 采样平均稀释、片上 SRAM、动态阈值 $`\alpha`$、$`\text{BDP}/\sqrt{N}`$ | 交换机 `tx_discards`、BST 峰值水位、`arith.py appbuf` |
| 第 2 章 · TCP Incast 与排队发散 | 为什么 16 分片查询偶发卡顿整整 `200 ms`？利用率能跑到 90% 吗？ | 多对一扇入 `burst` 算式、`RTO_MIN`、M/M/1 驻留公式 | `ss -ti`、`nstat` 重传计数、`arith.py burst / mm1` |
| 第 3 章 · ECN、DCTCP 与主机步调 | 不换深缓冲交换机，怎样消除 Incast 尾丢包与 TSO 突发？ | RFC 3168 `CE=11`、DCTCP 阈值 $`K`$ 与 $`\alpha`$、EDT `tc fq`、MoD/INT | `sysctl tcp_ecn`、`tc -s qdisc`、Streaming Telemetry |
| 第 4 章 · DPDK、XDP 与 `AF_XDP` | 单核卡在百万 pps 时，该上 DPDK 全旁路还是内核 XDP？ | `148.8 Mpps` 线速、`xdp_buff`、UMEM 零拷贝、PMD 轮询、`SEND_ZC` | `bpftool net show`、`ethtool -S xdp_*`、`dpdk-devbind.py` |
| 第 5–6 章 · 生产误区与 Runbook | 调大缓冲和乱上 DPDK 踩过哪些坑？线上毛刺按什么顺序查？ | Bufferbloat、ECN 洗白、`isolcpus` 饥饿、12 项排障清单 | `tcpdump -v`（验 ToS）、`ss -ti`、`perf` |

## 第 1 章 · 分钟级监控平均值只有 15%，交换机却在微秒级狂丢包

生产值班中最经典的认知错位发生在业务研发与网络运维之间：存储或搜索团队拿着应用端 `200 ms` 超时日志与 `TCP Retransmission` 抓包找网络排障，网络面板上 Prometheus 绘制的 ToR 交换机下联口流量曲线却平缓地停在 `15 Gbps`（`100 Gbps` 端口利用率仅 `15%`），远未触及告警红线。造成这一假象的根源在于监控采样时间尺度与交换机硬件缓冲时间尺度相差整整六个数量级 [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。

### 1.1 采样窗口的百万倍稀释效应：`rate(ifOutOctets[1m])` 为什么失明

传统网络监控通过 SNMP 轮询 `ifHCOutOctets`（或通过 gNMI 每 `15 s`–`60 s` 采集一次端口累计发包字节数 $`C(t)`$），再用 PromQL 计算窗口斜率：

$$\bar{R}_{[t-\Delta T, t]} = \frac{C(t) - C(t - \Delta T)}{\Delta T} \times 8$$

当窗口长度取 $`\Delta T = 60\text{ s}`$ 时，它输出的只是这 `60,000,000 μs` 内的算术平均比特率。而在 `100 Gbps` 高速以太网上，拍发一个标准 `1500 B` 帧的物理串行化时间（可由 `python3 tools/arith.py serial 1500 100` 复算）仅为 `0.120 μs`（`120 ns`）。

设某台 `100 Gbps` ToR 下联口在 `60 s` 周期的前 `59.99995 s` 完全空闲，仅在某次分布式查询扇入的 `50 μs` 内涌入满载甚至超载流量（按 `0.05 ms` 持续时间调用 `python3 tools/arith.py bdp 100 0.05` 可知，`100 Gbps` 线速在 `50 μs` 内即可传输 `625,000 B`，约 `0.60 MiB`，折合 `416` 个标准 `1500 B` 帧）。如果这 `50 μs` 内同时有多个入向端口往该出向端口灌包，端口缓冲早已被撑爆并触发硬件尾丢包（Tail Drop）；但在 `60 s` 监控曲线上，这 `50 μs` 的满载尖峰被稀释了 $`60\text{ s} / 50\text{ }\mu\text{s} = \mathbf{1.2 \times 10^6}`$ 倍，贡献的平均速率增量只有：

$$\Delta \bar{R} = 100\text{ Gbps} \times \frac{50 \times 10^{-6}\text{ s}}{60\text{ s}} \approx 0.0000833\text{ Gbps} = 0.0833\text{ Mbps} = 83.3\text{ kbps}$$

即便每毫秒都爆发一次 `50 μs` 的 `100 Gbps` 满载突发，一分钟平均带宽也不过 `5 Gbps`（利用率 `5%`）。Zhang 等人在 ACM IMC 2017 对大型生产数据中心交换机以数十微秒级（实际选用 `25 μs`）分辨率做硬件轮询实测表明：约 `90%` 的丢包发生在 ToR 至服务器方向，且短于 `1 ms` 的微突发涵盖了大多数拥塞事件——其测量机架上超过 `70%` 的突发仅持续数十微秒，P90 突发持续时间不超过 `200 μs`，在秒级与分钟级带宽图上几乎不可见 [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。因此，排查数据中心拥塞的首要规则是：永远不要用 `ifOutOctets` 的分钟均值证明「网络没满」，唯一可信的现场证据是单调递增的硬件丢包计数器（`ifOutDiscards` / `mmu_drop`）与微秒级硬件峰值水位。

### 1.2 浅缓冲商用交换芯片（SRAM）与广域深缓冲路由器（HBM）的物理鸿沟

既然 `50 μs` 突发就能攒出近兆字节队列，为什么数据中心 ToR 与 Spine 交换机不多塞几 GiB 内存把突发全吞下来？答案藏在高速交换芯片（ASIC）的存储器物理定律与芯片面积成本里 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。

一台总交换容量为 `51.2 Tbps`（例如 `64 × 800 Gbps` 或 `512 × 100 Gbps`）的数据中心单芯片交换机，在最坏情况下所有端口同时收发满载报文，报文缓冲存储器需要提供的总读写内存带宽高达 $`2 \times 51.2\text{ Tbps} = 102.4\text{ Tbps}`$（即 `12.8 TB/s`，十进制 $`1.28 \times 10^{13}\text{ B/s}`$），且每 `64 B`–`256 B` 信元（Cell）的随机读写延迟必须压在十纳秒级：

- **商用浅缓冲交换芯片（Shallow-Buffer Merchant Silicon，片上 SRAM）**：普通片外 DDR4/DDR5 内存条带宽仅几十 `GB/s`，差出两百倍以上；唯一能在单颗裸片（Die）上提供数十 `TB/s` 随机访问带宽且保持亚微秒转发时延（Cut-Through / Store-and-Forward 约 `400`–`800 ns`）的介质，是直接蚀刻在 ASIC 内部的片上静态随机存储器（On-Chip SRAM） [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。然而 6 晶体管（6T）SRAM 单元极占晶圆面积——即便在 5 nm 制程下，百余 MiB 的 SRAM 也会吃掉近半颗芯片面积。因此主流数据中心 Clos 交换芯片（Broadcom StrataXGS Trident / Tomahawk 系列、NVIDIA Spectrum 系列、Cisco Silicon One 交换形态）均采用片上共享浅缓冲架构，整颗芯片共享 `32`–`165 MB` 缓冲池。
- **深缓冲路由器芯片（Deep-Buffer Silicon，片上 SRAM + 片外 HBM/GDDR）**：面向跨地域骨干网（WAN）与数据中心边界互联（DCI，详见 [NET-10](./10-dci-backbone-srv6.md)）的芯片（如 Broadcom StrataDNX Jericho2 / Jericho3），因跨洋链路 RTT 高达 `50`–`150 ms` 且存在 `100G → 10G` 大跨度降速汇聚，必须通过虚拟输出队列（VOQ）配合昂贵的 2.5D CoWoS 封装片外高带宽内存（HBM，容量 `4`–`16 GiB`）提供毫秒级缓冲。代价是单芯片功耗翻倍、采购成本高出数倍、转发流水线时延升至数微秒，且在微秒级东西向流量下大缓冲反而会引发严重的队头排队膨胀 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs) [[18]](https://queue.acm.org/detail.cfm?id=2071893)。

把近三代典型商用芯片的总带宽、缓冲介质与折算到每个 `100G` 等效端口的缓冲余量列在一起，可以看到一个严峻趋势：芯片总交换带宽翻了 16 倍（`3.2 Tbps` → `51.2 Tbps`），片上 SRAM 总量仅增长约 5 倍（`32 MB` → `165 MB`），单端口能扛住的满载排空时间从 `80.0 μs` 一路跌至 `25.8 μs`：

![商用浅缓冲芯片按 100G 口摊薄不足 1 MB，远小于广域网深缓冲](assets/09-microburst-kernel-bypass/fig-02.svg)

对照上表逐行验证物理算式（均按全双工端口总容量与厂商十进制 `MB`/`GB` 口径折算）：
- **Broadcom Trident 3（BCM56870，典型 `25G/100G` ToR）**：总容量 `3.2 Tbps`（等效 `32 × 100G` 口），片上共享 SRAM `32 MB`，均摊每 `100G` 口 `1.00 MB`，在 `100 Gbps` 线速下的满载排空时间为 $`1.00 \times 10^6 \times 8 / 10^{11} = \mathbf{80.0\text{ }\mu\text{s}}`$ [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)；
- **Broadcom Tomahawk 3（BCM56980，主流 `100G/400G` Leaf/Spine）**：总容量 `12.8 Tbps`（等效 `128 × 100G` 口），片上共享 SRAM `64 MB`，均摊每 `100G` 口降至 `0.50 MB`，满载排空时间缩短一半至 `40.0 μs`；
- **Broadcom Tomahawk 5（BCM78900，高密 `400G/800G` Spine）**：总容量高达 `51.2 Tbps`（等效 `512 × 100G` 口），片上共享 SRAM `165 MB`，均摊每 `100G` 等效容量仅剩 `0.32 MB`（约 `322 KB`），满载排空时间仅 `25.8 μs`；
- **Broadcom StrataDNX Jericho2（BCM88690，广域边界深缓冲路由）**：单芯片全双工容量 `4.8 Tbps`（等效 `48 × 100G` 口；厂商按收发双向口径标称 `9.6`/`10 Tbps`），外挂 `8 GB` HBM，均摊每 `100G` 口高达 `166.7 MB`，满载可缓存 `13.3 ms`，是同速率浅缓冲芯片的 `160`–`500` 倍。

### 1.3 MMU 共享缓冲池动态阈值（Dynamic Threshold $`\alpha`$）与 Appenzeller 法则

既然浅缓冲芯片整机只有 `32`–`165 MB` 片上 SRAM，交换机内存管理单元（MMU，Memory Management Unit）绝不会傻到把 `64 MB` 死板地静态平分给 `128` 个端口（静态切分下哪怕全机只有 1 个端口拥塞，也只能用 `0.50 MiB`，其余 `63.5 MiB` 白白闲置；反之若完全先到先得不设上限，1 个被打爆的端口又会把整颗芯片 `64 MiB` 吃光，导致同芯片其余 `127` 个正常端口连控制面 BGP 心跳包都发不出去）。

主流浅缓冲商用交换芯片的 MMU 广泛采用 Choudhury 与 Hahne 在 1998 年提出的动态阈值算法（Dynamic Queue Length Thresholds，简称 DT 或 $`\alpha`$ 切分） [[2]](https://doi.org/10.1109/90.664262)：除为每个端口/队列保留极小的一块保底私有缓冲（Min Guarantee，仅数 KiB 至十余 KiB）外，将绝大部分 SRAM 划入全局共享池（Shared Pool，总容量记为 $`B_{\text{shared}}`$）。任意时刻 $`t`$，设全局共享池当前的剩余空闲字节数为 $`B_{\text{rem}}(t)`$，则任意单条输出队列 $`i`$ 允许占用的最大缓冲上限 $`T_i(t)`$ 动态正比于当前剩余空闲池：

$$T_i(t) = \alpha \cdot B_{\text{rem}}(t)$$

其中无量纲系数 $`\alpha`$ 通常配置为 2 的幂次（在 Broadcom SONiC / EOS / NX-OS 配置中常见档位为 $`1/8, 1/4, 1/2, 1, 2, 4, 8`$）[[2]](https://doi.org/10.1109/90.664262)。这套公式非常巧妙地同时兼顾了突发吸收上限与多端口隔离公平性：

- **单端口突发场景（$`M = 1`$ 个拥塞队列）**：稳态触顶时该队列吃掉 $`Q = T_1 = \alpha (B_{\text{shared}} - Q)`$，解得单队列最高可借用共享池的比例为：
  $$\frac{Q_{\max}}{B_{\text{shared}}} = \frac{\alpha}{1 + \alpha}$$
  若管理员配 $`\alpha = 8`$，单个突发端口最多可独占共享池的 $`8 / (1 + 8) = \mathbf{88.9\%}`$（例如 `32 MiB` 共享池中单口可瞬间借走约 `28.4 MiB`），仍强制留出 `11.1%` 余量保护其他空闲端口的控制报文。若配保守档位 $`\alpha = 1`$，单口最多借走 $`1 / (1 + 1) = \mathbf{50\%}`$。
- **多端口并发拥塞场景（$`M`$ 个队列同时打满）**：由对称性 $`Q = \alpha (B_{\text{shared}} - M \cdot Q)`$，每个拥塞队列分得的上限自动收缩为：
  $$Q_i = \frac{\alpha}{1 + M \cdot \alpha} B_{\text{shared}}$$
  当机架内同时有 $`M = 16`$ 个下联口发生微突发且 $`\alpha = 2`$ 时，单口可用缓冲上限瞬间从单口独享时的 `66.7%` 降至 $`2 / (1 + 32) \approx \mathbf{6.06\%}`$（在 `30 MiB` 共享池上每口仅剩 `1.82 MiB`；若是 `64 MiB` 芯片上 $`M = 32`$ 口并发拥塞，单口上限同样跌破 `2 MiB`）。

在宏观队列理论上，浅缓冲之所以能在核心骨干与汇聚链路成立，依据的是 Appenzeller、Keslassy 与 McKeown 在 SIGCOMM 2004 证明的缓冲缩放定律 [[1]](https://dl.acm.org/doi/10.1145/1015467.1015499)。早期教科书经验法则认为路由器端口缓冲 $`B`$ 必须等于单条链路带宽时延积 $`B = C \times \text{RTT}`$（确保单条大象流在 TCP 乘性减窗腰斩后仍不断流，见 [NET-03](./03-tcp-congestion.md)）；但当瓶颈链路上并发复用着 $`N`$ 条统计独立、步调不同步的长连接 TCP 流时，中心极限定理使得窗口锯齿波峰波谷相互抵消，维持接近 `100%` 链路利用率所需的缓冲下降为：

$$B_{\text{Appenzeller}} = \frac{C \times \text{RTT}}{\sqrt{N}}$$

直接调用复算脚本检验一条 `10 Gbps`、跨区 `50 ms` RTT、承载 `10,000` 条独立长流的汇聚链路：

```bash
$ python3 tools/arith.py appbuf 10 50 10000
full BDP 59.60 MiB, BDP/sqrt(N) 610.4 KiB
```

完整带宽时延积原本高达 `59.60 MiB`，经 $`\sqrt{10000} = 100`$ 统计复用折减后仅需 `610.4 KiB`。然而，Appenzeller 法则有一个决定生死的数学前提——$`N`$ 条流必须相互独立、绝不同步 [[1]](https://dl.acm.org/doi/10.1145/1015467.1015499)。一旦数据中心应用自己制造出一声令下、数十台机器在同一微秒齐射回包的强相关流量，统计复用假设当场破产，浅缓冲芯片的软肋立刻暴露无遗。

## 第 2 章 · TCP Incast 与同步扇入坍缩：多对一查询的尾延迟的核心因素

在微服务、分布式存储与大模型基础设施中，最主流的东西向通信模式恰恰违背了「流间统计独立」假设——它叫做 Partition/Aggregate（分片扇出 / 同步汇聚） [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

### 2.1 四类典型 Partition/Aggregate 同步扇入现场

只要一次高层业务请求需要把子任务拆给 $`F`$ 台后端节点并行读取，且必须等全部 $`F`$ 台节点都返回数据（Barrier 同步屏障）才能拼出最终结果，就会在汇聚节点（Aggregator）所连的 ToR 下联出向端口上形成多对一 Incast（向内齐射） [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)：

1. **分布式搜索与推荐召回引擎**：检索网关收到一条用户查询，在同一微秒向 `16`–`64` 个倒排索引分片（Shard）广播 RPC 请求；各分片内存命中后几乎在同一百微秒窗口内将几十至几百 KiB 候选集打回网关网卡 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
2. **分布式块/文件存储（Ceph RADOS / HDFS 条带化读）**：客户端读取一个条带化（Striped）大块对象时，并行向多个 OSD / DataNode 拉取各 `64 KiB`–`256 KiB` 数据片；Nagle 等人于 2004 年在并行文件系统场景中首次命名了 TCP Incast，随后 Phanishayee 等人与 Vasudevan 等人（SIGCOMM 2009）系统量化了其吞吐坍缩并提出微秒级 `RTO_MIN` 缓解方案 [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)。
3. **分布式内存缓存批量聚合（Redis Cluster Pipeline / MGET）**：业务 Pod 发起跨多槽位批量热点键拉取，数十个 Redis 分片实例在亚毫秒内同步吐出响应帧。
4. **AI 训练 DataLoader 与推理 KV Cache 拉取**：训练节点每个 Step 开始前并发从远端分布式对象缓存拉取多路预处理样本，或 Prefill-Decode 分离架构下 Decode 节点并发从多个存储分片汇聚历史 KV 块（详见 [NET-18](./18-ai-collective-traffic.md) 与 [NET-20](./20-gpu-fabric-sre.md)）。

![16 节点扇入 50 μs 撑爆浅缓冲，触发 200 ms 超时](assets/09-microburst-kernel-bypass/fig-03.svg)

### 2.2 微突发队列积压算例与 `200 ms` `RTO_MIN` 尾延迟放大

我们用确定性算术把上图的微秒级灾难精确复现出来。假设同机架（或跨 Leaf-Spine 汇聚至目标 ToR）有 $`F = 16`$ 台 Worker 节点（每台配 `25 Gbps` 网卡，开启默认初始拥塞窗口 `initcwnd = 10` 或处于已建连稳态窗口），同时向一台连接在 `100 Gbps` 下联口上的 Aggregator 节点返回各约 `156 KB`（`152.6 KiB`）的分片结果，线速齐射仅持续 $`\Delta t = \mathbf{50\text{ }\mu\text{s}}`$：

- **瞬时入向汇聚总速率**：$`R_{\text{in}} = 16 \times 25\text{ Gbps} = \mathbf{400\text{ Gbps}}`$；
- **Aggregator 下联口最大排空速率**：$`R_{\text{out}} = \mathbf{100\text{ Gbps}}`$；
- **队列净积压速率**：$`R_{\text{net}} = R_{\text{in}} - R_{\text{out}} = 400 - 100 = \mathbf{300\text{ Gbps}}`$（每秒净攒 `37.5 GB` 队列）；
- **持续 `50 μs` 堆出的瞬时队列体积**：

$$\Delta Q = \frac{(F \cdot R_{\text{worker}} - R_{\text{agg}}) \times 10^9}{8} \times \Delta t = \frac{300 \times 10^9}{8} \times 50 \times 10^{-6} = \mathbf{1,875,000\text{ B}} \approx \mathbf{1.79\text{ MiB}}$$

直接用 `tools/arith.py` 校验该算例：

```bash
$ python3 tools/arith.py burst 16 25 100 50
queue buildup 1,875,000 B (1.79 MiB)
```

短短 `50 μs`（还不到人眼一次眨眼时间的两千分之一），这一个出向端口就已经积压了 `1.79 MiB` 数据。对照第 1.3 节算出的浅缓冲动态阈值：在一台多端口繁忙的 Tomahawk 3（`64 MiB`）或 Trident 3（`32 MiB`）ToR 上，单个普通单播队列分到的动态阈值上限往往只有 `0.8`–`1.5 MiB`。队列在第 `35`–`45 μs` 冲破阈值 $`T_i(t)`$，交换机 MMU 对随后到达的几十个报文无情执行尾丢包（Tail Drop）。

更严重的是尾丢包在 TCP 协议栈引发的重传超时放大（RTO Amplification） [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)：
1. 分片查询的每个 Worker 回复体量通常不大（几十至一百多 KiB），恰好处于一次突发窗口的最末尾几个报文最容易撞上满溢队列被丢弃；
2. 既然丢掉的是某条子流本轮回复的最后一个或全部剩余包，后续已没有新包继续发往接收端，接收端根本凑不齐触发快速重传（Fast Retransmit，见 [NET-03](./03-tcp-congestion.md)）所需的 3 个重复 ACK（DupACK）（即便现代 Linux 开启了 TLP 尾部丢包探测，若整窗尾部连丢或处于特定交互边界，依然有高概率退化为重传定时器超时）；
3. 一旦退化为超时重传（RTO），尽管机房内部真实物理往返时延（RTT）只有 `50`–`200 μs`，Linux 内核为防范广域网延时抖动硬编码的最小重传超时下限 `TCP_RTO_MIN` 默认高达 `200 ms`（对应内核常量 `HZ/5`，`include/net/tcp.h`）[[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)。
4. 由于 Aggregator 受制于同步屏障（`16` 个分片缺一不可），`15` 台没丢包的 Worker 在 `150 μs` 内就交完了卷，整条高层 RPC 请求却被那 1 台触发尾丢包的慢节点（Straggler）死死拖住，硬等 `200 ms` 超时重传后才返回——`50 μs` 的微突发把应用尾延迟整整放大了 `1,000` 倍以上。当并发扇入度 $`F`$ 从 `16` 继续增加到 `32`、`64` 时，每一轮查询几乎 `100%` 必中至少一路尾丢包，系统有效吞吐（Goodput）从数 Gbps 断崖式降至几 Mbps，即著名的 TCP Incast 吞吐坍缩 [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)。

### 2.3 M/M/1 排队非线性发散：为什么交换机瞬时利用率一过 80% 尾延迟就失控

即便没有极端同步齐射，只要端口在毫秒级窗口内的瞬时到达率逼近线速，排队时延也会呈双曲线爆炸。用排队论基准 M/M/1 模型（泊松到达率 $`\lambda`$，指数分布单包服务时间均值 $`S = 1/\mu`$，端口利用率 $`\rho = \lambda / \mu \in [0, 1)`$）刻画单个数据包在交换机队列中的平均系统驻留时间（排队等待 + 串行化发送） $`T`$：

$$T(\rho) = \frac{S}{1 - \rho}$$

以基准服务时间刻度 $`S = \mathbf{10\text{ }\mu\text{s}}`$ 为例（对应微突发簇或大帧调度单元），调用 `python3 tools/arith.py mm1 10 <util>` 计算不同利用率档位下的平均驻留时间：

```bash
$ python3 tools/arith.py mm1 10 90
mean sojourn 100.0 (unit of S)

$ python3 tools/arith.py mm1 10 99
mean sojourn 1000.0 (unit of S)
```

将利用率从 `10%` 到 `99%` 的完整复算结果绘出（`10% → 11.1 μs`、`30% → 14.3 μs`、`50% → 20.0 μs`、`70% → 33.3 μs`、`80% → 50.0 μs`、`90% → 100.0 μs`、`95% → 200.0 μs`、`99% → 1000.0 μs`），可以直观看到分母 $`(1 - \rho)`$ 趋零时的急剧拐点：

![链路利用率超 80% 后排队非线性发散，99% 时暴涨百倍](assets/09-microburst-kernel-bypass/fig-04.svg)

在 `50%` 利用率下，排队只让驻留时间翻 1 倍（`20.0 μs`）；跨过 `80%`（`50.0 μs`，`5×`）拐点后，斜率陡峭拉起：`90%` 利用率时驻留膨胀至 `100.0 μs`（`10×`），`95%` 时翻至 `200.0 μs`（`20×`），到 `99%` 时更是上涨百倍至 `1000.0 μs`（`1 ms`，`100×`）。更何况真实数据中心流量具有强烈的重尾自相似（Self-Similar）与 ON/OFF 突发特征（方差远大于泊松过程，Pollaczek–Khinchine 公式中突发变异系数 $`C_a^2 \gg 1`$ 会把等待时间再乘上数倍）。这也从数学上注定了：靠传统丢包反馈型拥塞控制（如标准 CUBIC 必须把队列彻底灌满触发丢包才肯缩窗）在浅缓冲数据中心里跑东西向业务，必然在「高排队抖动」与「尾丢包 RTO 坍缩」两头挨打 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

## 第 3 章 · 数据中心拥塞控制：ECN 显式拥塞通知、DCTCP 与主机 Pacing

既然浅缓冲交换机等不起「队列彻底塞满丢包后再通知发送端」，工程上的正解就是把拥塞信号从「丢包（Loss）」前移到「浅队列早期打标（Early Marking）」，并在宿主机发包出口把 `64 KiB` 的 TSO 突发块按微秒级节奏匀开。

### 3.1 RFC 3168 显式拥塞通知（ECN）：用 IP 头低 2 位传递早期水位

IETF 在 RFC 3168 中将 IPv4 头部 `ToS`（Type of Service）字节与 IPv6 头部 `Traffic Class` 字节的最低 2 个比特（Bit 6 与 Bit 7）标准化为 ECN（Explicit Congestion Notification）字段，与前 6 比特 DSCP 差分服务代码点互不干扰 [[7]](https://datatracker.ietf.org/doc/html/rfc3168)：

| ECN 2 比特编码 | 标准名称 | 物理含义与谁来写入 |
|---|---|---|
| `00` | `Non-ECT` | 发送端或当前连接不支持 ECN；交换机遇到拥塞时只能按传统方式丢包 |
| `10` | `ECT(0)` | ECN-Capable Transport (0)：发送端声明本报文支持 ECN（Linux 默认打标值） |
| `01` | `ECT(1)` | ECN-Capable Transport (1)：同表支持 ECN（供 L4S / Accurate ECN 等扩展区分） |
| `11` | `CE` | Congestion Experienced：沿途某台交换机检测到队列越过阈值，原地将 `10`/`01` 改写为 `11` 放行，不丢弃报文 |

为了让 IP 层的 `CE=11` 信号可靠传回传输层发送端（毕竟 ACK 走回程路径，交换机打标的是正向数据包），RFC 3168 同时在 TCP 头部标志字节启用了两个控制位——`ECE`（ECN-Echo）与 `CWR`（Congestion Window Reduced） [[7]](https://datatracker.ietf.org/doc/html/rfc3168)：
1. **三次握手协商**：客户端发 `SYN` 时同时置位 `ECE + CWR` 试探支持度；服务端若同意开启 ECN，在 `SYN+ACK` 中仅置位 `ECE`（不置 `CWR`）完成双向确认；此后双方发出的数据包 IP 头均携带 `ECT(0)=10`。
2. **闭环反馈**：当沿途 ToR 或 Spine 交换机出向队列检测到拥塞，把正向数据包的 IP 头改写为 `CE=11`；接收端内核收到 `CE=11` 后，在发回给发送端的 TCP `ACK` 报文中持续置位 `ECE`；发送端收到 `ECE` 执行缩窗动作，并在下一个发出的数据包 TCP 头置位 `CWR` 告知接收端「我已收到警告并完成降速，请停止回显 `ECE`」[[7]](https://datatracker.ietf.org/doc/html/rfc3168)。

然而，直接拿原版 RFC 3168 配标准 CUBIC 并不能治好数据中心 Incast。原因在于传统 RFC 3168 把 `ECE` 当作等同于丢包的二元重锤：只要一个 RTT 内收到哪怕 1 个 `CE` 包，CUBIC 立刻一刀砍掉 `30%`（Reno 更是直接腰斩 `50%`）拥塞窗口。在浅缓冲队列里，阈值设高了拦不住微突发丢包，阈值设低了又会导致轻微抖动就触发全网窗口腰斩，链路吞吐瞬间跌空（Underflow）[[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

### 3.2 DCTCP（Data Center TCP）：浅队列阈值 $`K`$ 与拥塞比例 $`\alpha`$ 平滑缩窗

Alizadeh 等人在 SIGCOMM 2010 提出的 DCTCP（后标准化为 IETF RFC 8257，并内置进主线 Linux 内核 `tcp_dctcp` 模块）用极简的两处改造，同时拿下了近零排队时延与满线速吞吐 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[8]](https://datatracker.ietf.org/doc/html/rfc8257) [[9]](https://docs.kernel.org/networking/dctcp.html)：

![DCTCP 在浅队列阈值 K 提前打标，维持百微秒级近空队列](assets/09-microburst-kernel-bypass/fig-05.svg)

1. **交换机侧：极浅的瞬时队列阶跃阈值 $`K`$**。抛弃传统 RED 复杂的平均队列长度滤波与随机概率曲线，交换机出口队列只看当前瞬时队列长度 $`Q_{\text{inst}}`$：只要新包入队时 $`Q_{\text{inst}} > K`$，100% 立即改写 `CE=11`；否则原样放行 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。理论推导给出维持单流锯齿不断流的下限为 $`K > (C \times \text{RTT}) / 7`$：按 SIGCOMM 2010 原论文与 Linux `dctcp` 文档的经典经验值（机房 `100`–`300 μs` RTT），`1 Gbps` 端口设 $`K = 20`$ 个包（约 `30 KB`），`10 Gbps` 端口设 $`K = \mathbf{65\text{ 包}}`$（约 `100 KB`，在 `10 Gbps` 口仅对应约 `80 μs` 排队）；推广到 `100 Gbps` 端口与 `100 μs` RTT 时，仅理论下限 $`(C \times \text{RTT}) / 7`$ 就已达 `179 KB`（约 `119 包`），仍只占 `100 Gbps` 链路约 `14 μs` 排空时间，剩余上兆字节的动态共享缓冲留作吸收瞬时突发的安全垫 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
2. **接收端侧：逐状态跳变精确回显**。不同于 RFC 3168 持续置位 `ECE` 直到收到 `CWR`，DCTCP 接收端跟踪每个到达包的 `CE` 状态并在状态翻转时立刻刷新延迟确认（Delayed ACK），让发送端精确统计出过去一个 RTT 内到底有多少字节被交换机打上了 `CE` 标 [[8]](https://datatracker.ietf.org/doc/html/rfc8257)。
3. **发送端侧：按拥塞程度 $`\alpha`$ 成比例微调窗口**。每个 RTT 结束时，发送端算出本轮被标记 `CE` 的已确认字节占比 $`F = \text{Bytes}_{\text{ECN}} / \text{Bytes}_{\text{Total}} \in [0, 1]`$，用指数加权移动平均更新拥塞估计因子 $`\alpha`$（Linux 内核参数 `dctcp_shift_g = 4`，即权重 $`g = 1/16`$）：

$$\alpha \leftarrow (1 - g) \cdot \alpha + g \cdot F$$

一旦本轮存在 `CE` 标记，发送端不再野蛮腰斩，而是严格按 $`\alpha`$ 的大小温和缩窗 [[8]](https://datatracker.ietf.org/doc/html/rfc8257)：

$$\text{cwnd} \leftarrow \text{cwnd} \times \left(1 - \frac{\alpha}{2}\right)$$

看清这个公式的威力：当队列刚刚擦边越过阈值 $`K`$（如 `10 Gbps` 口 `65 包`）、只有 `10%` 报文被打标（$`\alpha \approx 0.1`$）时，窗口只轻柔下调 `5%`（$`1 - 0.1/2 = 0.95`$），链路丝毫不会掉速；而当 `16` 路 Incast 齐射猛烈砸向端口、几乎 `100%` 报文越过阈值被打标（$`\alpha \to 1.0`$）时，公式自动退化为最大力度缩窗 `50%`（$`1 - 1/2 = 0.5`$），迅速刹住扇入洪峰。在 Linux 生产节点启用 DCTCP 并收紧机房内部路由级 `rto_min` 兜底只需三步 [[9]](https://docs.kernel.org/networking/dctcp.html)：

```bash
# 1. 加载并启用 DCTCP（Linux tcp_dctcp 带 TCP_CONG_NEEDS_ECN 标志会自动请求 ECN；设 tcp_ecn=1 可同时确保非 DCTCP 连接主动协商；tcp_ecn_fallback 默认为 1，内核文档允许按需设为 0）
$ modprobe tcp_dctcp
$ sysctl -w net.ipv4.tcp_congestion_control=dctcp
$ sysctl -w net.ipv4.tcp_ecn=1

# 2. 对机房东西向网段单独将路由级 RTO_MIN 从 200 ms 收紧至 5 ms（防极端尾丢包兜底）
$ ip route change 10.16.0.0/12 via 10.16.0.1 dev eth0 rto_min 5ms
```

### 3.3 主机发包步调（Host Pacing）：用 `tc fq` 与 EDT 熨平 `64 KiB` TSO 微突发

光治交换机还不够，微突发的另一大源头就在发送端服务器自己的网卡里。如 [NET-05](./05-linux-netstack.md) 第 2.2 节所述，为压低协议栈 CPU 开销，25G/100G 节点普遍开启 TSO（TCP Segmentation Offload），内核一次塞给网卡一个 `64 KiB`（`44 × 1460 B`）的超级 `sk_buff`。哪怕某条 TCP 连接的长期目标速率只有 `2 Gbps`，网卡硬件在拿到这 `64 KiB` 的瞬间，仍然会以物理网口满线速（`25 Gbps` 或 `100 Gbps`）把切出来的 `44` 个以太网帧背靠背（Back-to-Back，帧间仅隔 `12 B` IFG）一股脑砸向 ToR 交换机。几十台宿主机各自的 TSO 批次在微秒尺度一撞车，凭空就在交换机里造出了微突发 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)。

早期内核用令牌桶队列（如 `HTB`）做限速整形，但多核共享单个全局 `qdisc` 根锁在高速网卡下会产生严重的锁争用与尾延迟放大。Google（Eric Dumazet 等）自 Linux 4.20 起在 TCP 栈引入并推广 EDT（Earliest Departure Time，最早出发时间）架构，将限速与步调迁至 `BPF + FQ + EDT` [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)：
1. **给每个数据包贴上纳秒级出发时间戳**：TCP 协议栈（无论是 BBR 自带步调，还是为 CUBIC/DCTCP 开启 `sk_pacing_rate`）或挂载在 `tc` 层的 eBPF 限速程序，不再把包关进令牌桶阻塞等待，而是根据连接当前的 `pacing_rate` 直接算出该包允许离开主机的精确纳秒时刻，写入 `skb->tstamp`；
2. **`sch_fq`（Fair Queue）时间轮无锁调度**：网卡出口挂载 `fq` 队列规则，内部维护按流哈希隔离的红黑树/时间轮（或下发给支持硬件 Tx Launch Time 卸载的智能网卡，如 Intel `igc`/Mellanox `mlx5`），严格等到时钟达到 `skb->tstamp` 才将该帧送出网口，并配合 TCP 栈 TSO 自动切分（按速率控制单次突发量）与 `fq` 的 `quantum` 限制单次发包突发 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)。

线上检查网卡是否已启用 `fq` 步调并观察被延迟匀化的包计数（`throttled`）：

```bash
$ tc qdisc replace dev eth0 root fq maxrate 25gbit
$ tc -s qdisc show dev eth0
qdisc fq 8001: root refcnt 17 limit 10000p flow_limit 100p buckets 1024 orphan_mask 1023 quantum 3028b initial_quantum 15140b low_rate_threshold 550Kbit refill_delay 40ms
 Sent 94820193844 bytes 64109283 pkt (dropped 0, overlimits 0 requeues 12)
  flows 842 (inactive 610 throttled 28) gc 0 highprio 0 throttled 19402831 latency 14.2us
```

在云原生环境中，Cilium 的 Bandwidth Manager 同样废除了传统 `HTB`，直接利用 `eBPF + EDT + sch_fq` 为每个 Pod 实施零锁争用的纳秒级发包步调（详见 [NET-14](./14-container-cni.md)）。

### 3.4 抓到微秒级真凶：BST 峰值水位、INT 带内遥测与丢包镜像（MoD）

当业务怀疑微突发但需要铁证定位「哪一个毫秒、哪一条队列、哪一对源目 IP 把缓冲打爆了」时，现代数据中心交换机提供了四层递进的硬件遥测能力：

- **Broadcom BST（Buffer Statistics Tracking，硬件峰值水位锁存）**：ASIC 内部的 MMU 硬件电路在每一个时钟周期（纳秒级）实时比对各端口、各优先级队列（UC/MC Queue）及共享服务池（Service Pool）的占用信元数，自动锁存采样周期内的历史最高水位（Peak Watermark） [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。即使软件 Agent 每 `5 s` 才去读一次并清零（Clear-on-Read），哪怕这 `5 s` 里只发生过一次 `30 μs` 的微突发，BST 也能分毫不差地报出「`UC3` 队列峰值曾触达 `1.84 MiB`」。
- **gNMI Streaming Telemetry（流式遥测推送）**：取代低效的 SNMP 轮询，交换机 NOS（如 SONiC、Arista EOS）通过 gRPC/gNMI 按秒级或事件触发（On-Change）主动推送队列高水位、ECN 打标包数（`ecn_marked_packets`）与尾丢包增量。
- **INT（In-band Network Telemetry，带内路径遥测）**：由可编程交换芯片（如 Tofino 或支持 IFA/IOAM 的商用芯片）在转发业务数据包的同时，顺手把本跳交换机 ID、入出端口号、入队/出队纳秒时间戳与瞬时队列深度直接压入扩展头部（如 VXLAN-GPE / GENEVE TLV），由最后一跳 ToR 或接收端主机剥离上报 [[11]](https://p4.org/wp-content/uploads/sites/53/p4-spec/docs/INT_v2_0.pdf)。SRE 无需猜测路径，直接从慢请求报文自身就能读出「第 2 跳 Spine 排队 `4 μs`，第 3 跳目标 ToR 排队 `380 μs`」。
- **Mirror-on-Drop（MoD，丢包硬件镜像）与 Packet Trimming**：BST 只能告诉你「3 号口丢了包」，却不能告诉你「当时是谁发来的包把 3 号口塞爆的」。开启 ASIC 硬件级 MoD 后，每当 MMU 因超出动态阈值或 ACL 规则决定丢弃某个报文时，硬件自动截取该报文前 `128 B`（含外层隧道头与内层五元组）封装进 ERSPAN / PSAMP 隧道实时发往远端分析器（在超高速 AI 网络演进中，Packet Trimming 更进一步把被丢弃包削掉载荷仅留头部高优先级直送接收端，实现零等待精准重传，见 [NET-20](./20-gpu-fabric-sre.md)）。

## 第 4 章 · 突破内核单核包率墙：DPDK、XDP 与 AF_XDP 怎么选

解决了交换机浅缓冲排队后，高速数据面的第二堵物理高墙矗立在服务器 CPU 与内核网络栈的按包开销上。大块存储传输靠 TSO/GRO 把 `44` 个包合成 1 个超级包，单核就能轻松跑满 `100 Gbps`；可一旦面对四层负载均衡（每秒千万级新建/转发连接）、权威 DNS、DDoS SYN Flood 清洗或高频金融行情分发，流量全是由无法做 GRO 合并的 `64 B`–`128 B` 微小报文组成的，通用内核协议栈立刻撞上单核包率天花板 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

### 4.1 `148.8 Mpps` 线速算术与 Linux `sk_buff` 协议栈为什么卡在 `1.2`–`2.0 Mpps`

先算清 `100 Gbps` 以太网在最严苛最小帧下的理论包率上限。根据 IEEE 802.3 标准，最小合法以太网帧为 `64 B`（`14 B` 二层头 + `46 B` 最小载荷 + `4 B` FCS），加上物理层线缆上强制占用的 `8 B` 前导码/帧起始定界符（Preamble + SFD）与 `12 B` 最小帧间间隙（IFG），每发一帧在物理链路上固定消耗 $`64 + 8 + 12 = \mathbf{84\text{ B}} = \mathbf{672\text{ bits}}`$（见 [NET-01](./01-l2-l3-mtu.md)）。因此：

- **`10 Gbps` 最小帧线速**：$`10 \times 10^9 / 672 \approx \mathbf{14.88\text{ Mpps}}`$（每包时间预算 `67.2 ns`）；
- **`25 Gbps` 最小帧线速**：$`25 \times 10^9 / 672 \approx \mathbf{37.20\text{ Mpps}}`$（每包时间预算 `26.9 ns`）；
- **`100 Gbps` 最小帧线速**：$`100 \times 10^9 / 672 \approx \mathbf{148.8\text{ Mpps}}`$（准确值 `148.8095 Mpps`，每包时间预算仅 `6.72 ns`，在一颗 `3.0 GHz` 主频 CPU 上折合仅约 `20` 个时钟周期）。

反观通用 Linux 内核协议栈：在 Høiland-Jørgensen 等人的 CoNEXT 2018 基准实测中，单颗物理核即使在最早的 `iptables raw` 表直接丢包也仅能达到 `4.8 Mpps`，开启 `nf_conntrack` 连接跟踪后跌至 `1.8 Mpps`，完整软件路由转发与 Linux IPVS 四层负载均衡单核更分别落在 `1.2`–`2.0 Mpps` 区间 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)（距离 `100G` 线速 `148.8 Mpps` 差出近百倍）。概括 Linux 协议栈的逐包路径，吞掉数百纳秒开销的四大主要来源如下：
1. **`struct sk_buff` 分配、清零与释放**：每收到一帧都要在驱动里分配并初始化约 `256 B` 的 `sk_buff` 元数据头（跨越 4 条 `64 B` CPU Cache Line），仅内存分配器、原子引用计数增减与缓存行写失效就吃掉上百个时钟周期；
2. **逐包 IOMMU / DMA 映射与取消映射**：未启用持久页池复用的传统驱动路径频繁操作 DMA 总线地址映射；
3. **多层协议间接调用与锁开销**：从 NAPI 软中断进入 `netif_receive_skb()`，历经通用设备层、流量控制 `tc`、Netfilter 钩子链、路由表查表及 Spectre/Meltdown 缓解引入的间接分支开销（Retpoline）；
4. **内核态到用户态的上下文切换与 `copy_to_user()` 内存拷贝**：若由用户态代理（如普通 Socket 版负载均衡器）收发包，系统调用切换与套接字锁更是雪上加霜。

要跨越这道单核百万包率墙，工业界分化出了两条截然不同的技术路线：把网卡彻底搬去用户态死循环轮询的 DPDK，以及留在内核驱动最早入口就地截击的 XDP / `AF_XDP`。

### 4.2 全旁路轮询模式：DPDK（Data Plane Development Kit）的极致性能与运维代价

DPDK 的设计哲学极其干脆：既然 Linux 内核协议栈为了通用性背负了沉重的历史包袱，那就把整张物理网卡从内核手里夺走，交给用户态进程直接读写硬件寄存器 [[13]](https://doc.dpdk.org/guides/prog_guide/)：

1. **VFIO 用户态直接接管硬件（Kernel Bypass）**：通过 `dpdk-devbind.py` 解绑内核原生驱动（如 `mlx5_core` 或 `ice`；注：Mellanox/NVIDIA 网卡采用独特的 Bifurcated 分叉驱动架构，可在不解绑内核驱动下与内核共享硬件流表，但 Intel 系列网卡走标准 `vfio-pci` 时该网口会直接从 `ip link` 列表中从 `ip link` 列表中消失），借助 IOMMU 安全的 `vfio-pci` 驱动将网卡 PCIe BAR 配置空间与 DMA 描述符环直接 `mmap()` 映射进用户态进程虚拟地址空间 [[13]](https://doc.dpdk.org/guides/prog_guide/)。
2. **PMD（Poll Mode Driver）零中断死循环轮询**：彻底关停网卡收发硬中断，将每条用户态工作线程（lcore）通过 CPU 亲和性与内核启动参数 `isolcpus` 钉死在独占物理核上，执行 `while (1) { rte_eth_rx_burst(...); }` 每次批量拉取 `32` 个包指针——零中断上下文切换、零系统调用、零调度抖动 [[13]](https://doc.dpdk.org/guides/prog_guide/)。
3. **大页内存（Hugepages）+ 无锁环 + SIMD 向量化**：预先通过 `2 MiB` 或 `1 GiB` 大页内存分配固定对象池（`rte_mempool`），把原本数千页的页表项压缩为几条，大幅压低 CPU TLB Miss；配合 `rte_ring` 无锁环形队列与 SIMD 向量化批处理，在 CoNEXT 2018 同一平台上单核丢弃可达 `43.5 Mpps`（多核线性扩展至 PCIe 总线瓶颈 `115 Mpps`）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。Google 在 NSDI 2016 发表的软负载均衡器 Maglev 也凭借自研内核旁路批处理轮询引擎，单台普通服务器用 `5` 个收发线程（绑独立核）配合 `1` 个分发核即可跑满 `10 Gbps` 小包线速（实测逾 `12 Mpps`）[[16]](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud)。

然而，DPDK 的工程代价同样高昂：一是电费与算力硬税——哪怕半夜业务流量降到 `0 pps`，所有绑给 DPDK PMD 的独占核在 `top` 里永远显示 `100%` CPU 满载空转（虽可引入 Interrupt-DPDK 混合休眠模式，但会牺牲尾延迟确定性）；二是与 Linux 生态割裂——一旦网口被 `vfio-pci` 接管，内核没有了 `net_device`，SRE 赖以为生的 `ip addr`、`ip route`、`ss`、`tcpdump`、`iptables`、主机 BGP 守护进程（FRR/BIRD）全部无法直接作用于该网口，如需跑 TCP 甚至得在用户态自己重造一套协议栈（如 F-Stack / Seastar / VPP Host Stack）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

### 4.3 内核驱动快路径：XDP（eXpress Data Path）、`AF_XDP` 与 `io_uring` 零拷贝

能不能既拿到千万级包率，又不把网卡踢出 Linux 内核？Linux 4.8+ 引入并由 Høiland-Jørgensen 等人在 CoNEXT 2018 系统总结的 XDP（eXpress Data Path）给出了优雅解答：不旁路内核，而是把安全受控的 eBPF 程序直接塞进网卡驱动 NAPI `poll()` 收到 DMA 缓冲区的第一行代码处——此时连 `struct sk_buff` 都还没有分配 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

![XDP 在分配 sk_buff 前截获报文，兼顾线速转发与内核控制面](assets/09-microburst-kernel-bypass/fig-06.svg)

驱动仅将刚落入 Page Pool 内存页的报文起始/结束指针包装成极轻量的栈上结构 `struct xdp_buff`，直接调用 JIT 编译为原生机器码的 eBPF 函数，并根据返回值执行四路分流 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)：
- **`XDP_DROP`（原地极速丢弃）**：遇到匹配黑名单或畸形特征的 DDoS 攻击包，直接回收该内存页槽位进入下一轮 DMA，连一字节内核元数据都不分配。在 CoNEXT 2018 基准实测中，单核原生 `XDP_DROP` 高达 `24.0 Mpps`（即 `24 Mpps`），Cloudflare 已将其全面部署于全球边缘节点在网卡最前线秒级粉碎数百 Mpps 的洪水攻击（详见 [NET-13](./13-edge-ddos-outages.md)）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。
- **`XDP_TX`（改写头部后从原网口弹回）**：eBPF 调用 `bpf_xdp_adjust_head()` 向前腾出几十字节空间，压入外层 IP-in-IP（及后续扩展的 GUE）隧道头指向一致性哈希选出的后端 Real Server，直接挂入当前网卡的 `tx_ring` 发走。Meta（Facebook）开源的四层负载均衡器 Katran 正是用 XDP 替代了旧版 IPVS（CoNEXT 2018 实测其单核吞吐 `5.2 Mpps`、6 核 `29.3 Mpps`，相对单核 `1.2 Mpps` 的 IPVS 提升逾 4 倍），更因为无需独占物理核，得以把四层 LB 直接与后端业务混部在同一批机器上共享空闲 CPU [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。
- **`XDP_REDIRECT` + `AF_XDP`（零拷贝直送用户态套接字或另一张网卡）**：既可以把包直接转发到另一张物理网卡/`veth` 容器口（Cilium eBPF Host Routing 的核心加速手段，见 [NET-15](./15-k8s-service-ebpf.md)），也可以通过 Linux 4.18+ 引入的 `AF_XDP`（`XSK`）地址族将匹配的特定端口流量零拷贝导入用户态应用预先注册的连续内存块 UMEM [[14]](https://docs.kernel.org/networking/af_xdp.html)。`AF_XDP` 通过四条无锁单生产者/单消费者环形队列协同工作（用户态通过 Fill Ring 把空闲帧地址喂给内核驱动 DMA 收包，驱动通过 RX Ring 把收好包的描述符交给用户态；发包则经 TX Ring 提交、Completion Ring 回收），在支持零拷贝驱动（`XDP_ZEROCOPY`）并配合 `XDP_USE_NEED_WAKEUP` 等减少系统调用开销的机制（以及内核 NAPI 的 `SO_PREFER_BUSY_POLL` 忙轮询选项）后，单核用户态即可获得千万级包率吞吐 [[14]](https://docs.kernel.org/networking/af_xdp.html)。
- **`XDP_PASS`（无缝交还标准内核协议栈）**：凡是不属于快路径加速对象的报文——例如机架 BGP 路由协议（TCP `179`）、运维 SSH（TCP `22`）、ARP/NDP 邻居发现、ICMP 诊断包——只需返回一行 `XDP_PASS`，驱动照常为其分配 `sk_buff` 送进标准 Linux TCP/IP 栈。快路径拿走了千万级 pps 性能，控制面 100% 留住了 Linux 原生路由与运维工具 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。

部署 XDP 时必须盯紧三种挂载模式的巨大性能鸿沟（可用 `bpftool net show` 核验）：
1. **Native / Driver XDP（`drv` 模式，生产必选）**：网卡驱动原生实现 `ndo_bpf` 钩子（主流 `mlx5`、`ice`、`i40e`、`ixgbe`、`virtio_net` 均已支持），早于 `sk_buff` 执行，单核可达 `24.0 Mpps`；
2. **Offloaded XDP（`hw` 模式）**：直接将 eBPF 字节码编译卸载至支持可编程核的 SmartNIC（如 Netronome Agilio）硬件上执行，甚至零占宿主机 CPU；
3. **Generic XDP（`skb` 兼容回退模式，严禁误用于抗压生产）**：当老旧或虚拟网卡驱动不支持原生 XDP、而命令未显式指定 `xdpdrv` 时，内核会自动回退到已经分配完 `sk_buff` 之后才调用 eBPF 程序，失去了免分配 `sk_buff` 的核心红利（注：CoNEXT 2018 中测得的单核 `4.5 Mpps` 实为原生 XDP 更新计数后执行 `XDP_PASS` 交回 `iptables raw` 丢弃的开销对照，并非 Generic XDP 基准）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

把上述六种数据面路径在单颗现代 x86 物理核处理 `64 B`（`64B`）最小帧时的典型包率与 `100G` 线速天花板 `148.8 Mpps` 放在同一把标尺下对比，量级分野一目了然：

![单核 64B 包率差出数十倍，DPDK 与原生 XDP 跨过千万级门槛](assets/09-microburst-kernel-bypass/fig-07.svg)

补充一点：如果你的瓶颈并非「每秒千万个 `64 B` 小包」，而是「用户态存储服务或视频网关通过标准 TCP/UDP 发送数 `GiB/s` 大块载荷时，`send()` 系统调用里的 `copy_from_user()` 内存拷贝吃光了 CPU」，你根本不需要去改写 DPDK 或 XDP——在 Linux 6.0+ 内核中直接使用 `io_uring` 的零拷贝发送原语 `IORING_OP_SEND_ZC`（底层演进自 `MSG_ZEROCOPY`）[[17]](https://docs.kernel.org/networking/msg_zerocopy.html)。内核直接将用户态缓冲区的物理页固定（Pin Pages）并挂入 `sk_buff` 的分散-聚集片段数组 `skb_shinfo(skb)->frags[]` 交由网卡 DMA 发送，待网卡完成 DMA 发送并确认数据不再被重传引用后，再通过 `io_uring` 完成队列（CQE 二次通知 `IORING_CQE_F_NOTIF`）告知用户态可安全复用该内存块；根据内核 `MSG_ZEROCOPY` 文档，此类页固定与完成通知零拷贝机制通常在单次写入超过约 `10 KB` 时才能抵消额外开销并体现出显著的 CPU 节省 [[17]](https://docs.kernel.org/networking/msg_zerocopy.html)。

## 第 5 章 · 生产误区：盲目调大缓冲制造 Bufferbloat，盲目上 DPDK 丢掉可观测性

面对线上丢包与高包率压力，缺乏底层定量边界的团队最容易走向两个极端：遇到微突发丢包就要求采购深缓冲交换机或把主机/交换机队列拉到最大；遇到网络延迟偏高就拍板把业务网关重写成 DPDK。这两类直觉反应在生产机房里制造的次生事故往往比原发问题更严重。

### 5.1 三类主机数据面与两类交换缓冲的架构选型矩阵

先把主机侧三条技术路线放在统一的运维标尺上做终局裁定：

![云原生与四层网关优先选 XDP/AF_XDP，专有转发网元再上 DPDK](assets/09-microburst-kernel-bypass/fig-08.svg)

- **默认基线选「标准内核栈 + GRO/TSO + `tc fq`（EDT）」**：涵盖 `95%` 以上的业务微服务 Pod、RPC 通信、数据库与分布式存储节点。标准内核栈虽然 `64B` 小包转发停在 `1.2–2.0 Mpps`，但在开启 GRO/TSO 后单颗物理核足以跑满 `25G/100G` 大包吞吐，配合 `IORING_OP_SEND_ZC` 还能进一步砍掉发送端内存拷贝；最关键的是 NAPI 空闲时 CPU 占用接近 `0%`，且 `ss`、`tcpdump`、`perf`、`SKB_DROP_REASON` 等排障生态 `100%` 原生可用。
- **云原生快路径与边缘入口首选「Native XDP / `AF_XDP`」**：适用于任播边界 DDoS 清洗、L4 LB（四层负载均衡，如 Katran / Cilium Maglev 模式）、高频行情接入或自定义 UDP/QUIC 网关。原生驱动模式单核 `XDP_DROP` 可达 `24.0 Mpps`、四层负载均衡（Katran）单核实测 `5.2 Mpps`（支持 Linux 5.18+ XDP Multi-Buffer 处理巨型帧大包），无需独占物理核空转，业务低谷期 CPU 自动释放给同机混部的计算容器，同时靠 `XDP_PASS` 完整保留内核 BGP 控制面与 `netdev` 接口 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。
- **专有硬件级转发网元才上「DPDK 全轮询旁路」**：仅当业务属于公有云多租户 VPC 虚拟路由器、电信级 5G UPF / NFV 网元、硬件安全防火墙，或者确需单核数十 Mpps 级极限包率（CoNEXT 2018 同平台实测单核 `43.5 Mpps`）与亚微秒级转发抖动控制、且团队具备专职数据面研发能力自行维护用户态控制面同步（如 Linux CP 插件同步路由至 VPP）、`dpdk-pdump` 抓包管线及独占核隔离巡检时，才值得承担 `isolcpus` `100%` 空转与脱离内核标准生态的重税 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

同理，在交换机缓冲选型上必须严守「东西向浅缓冲 + ECN，南北向跨地域边界深缓冲」的物理分工：
- **机架 ToR 与 Clos Leaf/Spine 坚持浅缓冲商用芯片**：机房内部物理 RTT 仅 `50`–`200 μs`，浅缓冲（`32`–`165 MB`）配合浅阈值 ECN（如 `10 Gbps` 口 `65 包`，更高速率按 $`(C \times \text{RTT})/7`$ 设定）强迫发送端把排队水位锁死在百微秒以内；
- **跨地域 DCI / 互联网边界路由器使用深缓冲芯片（如 Jericho2 `8 GB` HBM）**：跨洋或跨省专线 RTT 高达 `30`–`150 ms`（见 [NET-10](./10-dci-backbone-srv6.md)），且公网客户端不支持 DCTCP，必须依靠毫秒级深缓冲承接长肥管道（Long Fat Network）的慢启动突发与速率降档汇聚。

### 5.2 三起典型反模式与故障复盘

#### 【示意】误区一：拿深缓冲或盲调大规模队列掩盖 Incast，酿成毫秒级队头膨胀（Bufferbloat）

现象：某混合业务机架同时部署了离线批量备份节点与在线低时延键值查询（P99 目标 `< 2 ms`）。由于备份拉取偶尔触发 ToR 端口 `tx_discards` 丢包，网络工程师为求「零丢包」，将该机架更换为深缓冲板卡（单队列可缓存超 `30 MiB`）并将宿主机 `txqueuelen` 与网卡 `rx_ring` 全部拉到顶，同时维持默认 CUBIC 拥塞控制未开 ECN。改动后端口丢包率确实降到了 `0`，但在线键值查询的 P99 延迟从 `1.1 ms` 恶化至 `26 ms`，线上大面积超时告警。

根因剖析：这正是 Gettys 与 Nichols 所警示的典型 Bufferbloat（缓冲膨胀） [[18]](https://queue.acm.org/detail.cfm?id=2071893)。未开启 ECN 的 CUBIC 属于「不撞南墙不回头（Loss-based）」算法——只要缓冲没满、没有丢包，离线备份大象流就会一个 RTT 接一个 RTT 地持续撑大 `cwnd`，直到把 `30 MiB` 缓冲严严实实灌满为止。在 `10 Gbps` 下联口上，排空 `30 MiB` 死水队列需要整整 $`30 \times 1048576 \times 8 / 10^{10} \approx \mathbf{25.2\text{ ms}}`$。当在线查询的 `128 B` 小请求到达同一端口队列末尾时，不得不排在几十兆备份数据后面苦等 `25.2 ms` 才能出队（队头阻塞，Head-of-Line Blocking）。

正解：立即恢复浅缓冲动态阈值配置，将离线备份流量划入低优先级差分服务队列（DSCP `CS1` 映射独立低权重调度队列），并对东西向全量开启 `DCTCP + ECN` 与宿主机 `tc fq` 步调——零丢包靠的是在 `100 KiB` 浅水位提前通知降速，绝不能靠修一座几十兆的死水库把低时延小包淹死在里面 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[18]](https://queue.acm.org/detail.cfm?id=2071893)。

#### 【示意】误区二：单边切 DCTCP 却遇对端 `tcp_ecn=0` 禁用 ECN 或中间盒洗白 ECN 位

现象：某推荐系统客户端集群为治理 Incast，通过配置中心将客户端内核统一修改为 `net.ipv4.tcp_congestion_control=dctcp`，但上线后 `200 ms` 尾延迟毛刺非但没减，重传率反而比原来用 CUBIC 时还高出 `40%`。

根因剖析：值班 SRE 在客户端执行 `ss -ti dst <分片服务端IP>` 检查活跃连接，发现输出里显示的是 `dctcp wscale:7,7 rto:204 ...` 却没有任何 `ecn` 字样。进一步排查揪出两处断裂：
1. 尽管 Linux 内核中 `tcp_dctcp` 带有 `TCP_CONG_NEEDS_ECN` 标志，即便主动端维持默认的 `net.ipv4.tcp_ecn=2`（被动模式：仅对普通拥塞控制接受入向 ECN、不主动发起） [[19]](https://docs.kernel.org/networking/ip-sysctl.html) [[9]](https://docs.kernel.org/networking/dctcp.html)，内核仍会自动发出带 ECN 协商标志的 `SYN`；但如果分片服务端仍跑在传统拥塞控制且将 `net.ipv4.tcp_ecn` 显式关成了 `0`（禁用 ECN），三次握手就会拒绝 ECN，导致客户端的 DCTCP 无法协商开启 ECN 而退化回丢包恢复。
2. 更有甚者，跨安全区的另一组节点虽然双端都配了 `tcp_ecn=1`，握手也协商出了 `ecn`，但中间串接的一台老旧旁路流量审计设备在重写 IP 头校验和时将 `ToS` 字节低 2 位清零（ECN Bleaching，洗白了交换机打上的 `CE=11`），导致交换机 `ecn_marked_packets` 飞速上涨，接收端 `nstat -az | grep TcpExtTCPECNRecv` 却恒为 `0`，发送端盲目冲刺直至撞爆队列尾丢包。

正解：启用 DCTCP 必须作为端到端工程变更执行——客户端与服务端统一启用 `dctcp` 并确保 `net.ipv4.tcp_ecn` 不为 `0`（推荐双端设为 `1` 以覆盖非 DCTCP 连接，`tcp_ecn_fallback` 默认即为 `1`），上线后用 `ss -ti` 验收活跃连接必须同时带有 `dctcp` 与 `ecn` 标志，并在收发双端用 `tcpdump -ni eth0 -vvv 'tcp'` 抽检抓包确认 IP 头显示 `[tos 0x2,ECT(0)]` 及拥塞时能看到 `[tos 0x3,CE]` [[8]](https://datatracker.ietf.org/doc/html/rfc8257) [[9]](https://docs.kernel.org/networking/dctcp.html)。

#### 【示意】误区三：DPDK 网关漏配内核完全隔离（`isolcpus` / `nohz_full`）引发周期性全口断流

现象：某自研 DPDK 四层转发网关平时压测 `40 Mpps` 稳如泰山，但投入生产后每隔整点就会出现持续 `15`–`40 ms` 的网卡硬件丢包洪峰（通过 DPDK `xstats` 读到 `rx_missed_errors` 每次上涨数十万包），期间大量长连接超时重传。

根因剖析：研发团队在 DPDK 启动参数里只用了 `-l 4-11`（底层调用 `pthread_setaffinity_np` 将 PMD 轮询线程绑在 `CPU 4..11`），却没有在宿主机 GRUB 内核启动参数中把 `CPU 4..11` 从 Linux CFS 通用进程调度器与周期时钟中断中彻底摘除。每逢整点，宿主机上的日志压缩 Agent（`gzip`）与安全基线扫描进程启动，内核调度器名正言顺地将普通进程调度到 `CPU 4..11` 上抢占了 DPDK PMD 线程 `20 ms`。要知道在 `20 Mpps` 流量下，PMD 线程只要被挂起停转 `200 μs`，网卡仅 `4096` 深度的硬件接收环（`rx_ring`）就会彻底灌满溢出。此外，由于网卡已交由 `vfio-pci` 接管，值班运维习惯性敲下的 `ethtool -S` 与 `tcpdump` 直接报错 `No such device`，耽误了半小时才找到 DPDK 内部管理套接字导出统计。

正解：凡部署生产 DPDK PMD 独占轮询核，宿主机内核命令行必须配齐三件套 `isolcpus=4-11 nohz_full=4-11 rcu_nocbs=4-11` 并迁移所有系统硬中断亲和性（`irqaffinity=0-3`），严禁任何业务或监控守护进程踏入轮询核半步；同时必须预先集成 `dpdk-pdump` 抓包工具与 Prometheus Exporter 暴露 `rte_eth_xstats_get()` 硬件丢包指标，补齐脱离内核后的可观测护栏 [[13]](https://doc.dpdk.org/guides/prog_guide/)。

## 第 6 章 · Runbook：微突发丢包、Incast 尾延迟与高速数据面排障清单

当线上出现「分钟级平均带宽很低（`< 30%`），但业务偶发 `200 ms` 尾延迟毛刺、TCP 重传上升或百万级小包丢弃」时，按以下三路定界决策树（每次间隔 `5 s` 采集计数器差值，严禁只看静态平均值）逐项排查收敛：

![尾延迟毛刺与丢包按交换机水位、ECN 闭环与主机包率三路定界](assets/09-microburst-kernel-bypass/fig-09.svg)

- [ ] **1. 排除分钟级均值假象，直接核查交换机出向丢包计数**：登录疑似汇聚瓶颈的 ToR/Leaf 交换机（或查监控原始计数器），间隔 `5 s` 对比目标服务器下联口的出向丢包增量（SONiC `show queue counters <iface>`、EOS `show interfaces <iface> counters discards` 或 SNMP `ifOutDiscards` / `tx_discards`）。判据：若 `tx_discards` / `uc_drop_packets` 增量 `> 0` 且物理层 `FCS/CRC` 为 `0`，在排除出向 ACL/QoS 策略限速、MTU 越限丢弃与单一成员链路持续拥塞后，即可定位为交换机出向队列微突发溢出。
- [ ] **2. 读取交换机片上 MMU 峰值水位（BST）与动态阈值档位**：在交换机执行 `show buffer-pool watermark` / Broadcom BST 峰值查询，对比出向队列峰值字节数与当前共享池动态阈值系数 $`\alpha`$。判据：若单口峰值水位频繁顶到 `1`–`2 MiB` 上限触发尾丢包，核查该队列动态阈值是否被误配在极低档位（如 $`\alpha = 1/8`$），按规范恢复至合理档位（如 $`\alpha = 1`$ 或 `2`）并转入第 3–6 步治本。
- [ ] **3. 开启硬件丢包镜像（MoD）或 INT 锁定同步扇入源**：对持续发生微突发尾丢包的 ToR 端口临时挂载 Mirror-on-Drop（MoD）规则将丢弃包前 `128 B` 镜像至采集机抓包（支持 INT 的网络直接查遥测队列高延迟跳点）。判据：统计同一毫秒内被丢弃报文的源 IP 分布；若出现数十个存储/缓存/计算分片源 IP 指向同一目标聚合 IP，即锁定 Partition/Aggregate TCP Incast 现场（可用 `python3 tools/arith.py burst <F> <in_G> <out_G> <us>` 复核突发规模）。
- [ ] **4. 核对主机侧 TCP `RTO_MIN` 放大现场与东西向路由兜底**：在慢请求发送端执行 `ss -ti dst <聚合端IP>` 与 `nstat -az | grep -E 'TcpRetransSegs|TCPLostRetransmit|TCPSynRetrans'`。判据：若观察到 `retrans` 伴随 `rto:204`（约 `200 ms`）且应用超时毛刺恰好卡在 `200 ms` 整数倍，除开启 ECN/DCTCP 外，可对机房内部子网路由按需下调 `ip route change <机房CIDR> ... rto_min 5ms` 切断百毫秒死等放大。
- [ ] **5. 验收双端 ECN 与 DCTCP 握手生效状态**：在收发双端同时核查 `sysctl net.ipv4.tcp_congestion_control net.ipv4.tcp_ecn`，并跑 `ss -ti` 检查已建立长连接属性。判据：严禁任何一端停留在关闭值 `tcp_ecn=0`（若仅使用 `dctcp`，内核凭 `TCP_CONG_NEEDS_ECN` 在默认 `2` 下也会协商 ECN，但统一设为 `1` 可避免非 DCTCP 拥塞控制主动建连漏协商），且 `ss -ti` 输出中必须同时出现 `dctcp` 与 `ecn`（若只见 `dctcp` 不见 `ecn`，说明握手未协商出 ECN，算法已退化失效）。
- [ ] **6. 对齐交换机 ECN 浅队列阈值 $`K`$ 与主机 CE 收包计数器**：对比交换机端口 `ecn_marked_packets`（`Cepkts`）增量与接收端主机 `nstat -az | grep -E 'TcpExtTCPECNRecv|IpExtInCEPkts'` 增量，必要时用 `tcpdump -ni eth0 -vvv -c 50 'tcp'` 抽查 IP 头低 2 位。判据：`10 Gbps` 口 DCTCP 标记阈值 $`K`$ 经典经验值约 `65 包`（`100 KB`），`100 Gbps` 口需按 $`(C \times \text{RTT})/7`$ 相应上调（如 `100 μs` RTT 下理论下限约 `119 包` / `179 KB`）；若交换机 `ecn_marked_packets` 上涨而接收端 `IpExtInCEPkts == 0`，说明路径中间防火墙或负载均衡器洗白了 IP `ToS` 低 2 位，必须修复中间设备透传策略。
- [ ] **7. 启用宿主机 `tc fq` 与 EDT 步调拆散 `64 KiB` TSO 突发**：在微突发发送端执行 `tc -s qdisc show dev eth0` 检查根队列调度器及 `ss -ti` 中的 `pacing_rate`。判据：高速物理网口应挂载 `fq`（Fair Queue，支持 Earliest Departure Time 时间轮步调，`throttled` 计数正常递增），避免 `pfifo_fast` 下 `64 KiB` TSO 大包以线速背靠背砸向浅缓冲 ToR。
- [ ] **8. 核查单机百万包率软中断瓶颈与 `sk_buff` 分配热点**：当小包场景带宽未满但丢包时，运行 `sar -n DEV 1 3` 看 `rxpck/s`（pps）、`mpstat -P ALL 1 3` 看单核 `%soft`，并用 `perf top -C <高负载核>` 采样内核热点函数。判据：若单核 pps 卡在 `1.2`–`2.0 Mpps`、`%soft` 达 `100%`，且火焰图顶部被 `__alloc_skb`、`kmem_cache_alloc`、`nf_hook_slow` 占据，说明已触及通用内核栈单核包率墙，需评估 `NOTRACK` 旁路或引入 XDP 快路径。
- [ ] **9. 审计 XDP 程序挂载模式（严防误落入 `skb` 兼容慢路径）**：在启用 XDP 的四层 LB 或清洗节点执行 `bpftool net show dev eth0`（或 `ip link show dev eth0`）与 `ethtool -S eth0 | grep xdp`。判据：生产环境必须显示 `xdp` / `drv`（Native 原生驱动模式，单核 `XDP_DROP` 可达 `24.0 Mpps` 级）或 `hw`；若显示 `xdpgeneric` / `skb`（报文已分配 `sk_buff`，退化至常规协议栈量级），说明网卡未走原生驱动钩子，需升级网卡驱动或改用显式 `xdpdrv` 标志重新挂载。
- [ ] **10. 排查 `AF_XDP` 零拷贝队列分流与 UMEM 环饥饿**：对采用 `AF_XDP` 的高性能用户态网关，执行 `ethtool -n eth0` 检查硬件流导向（`ntuple`）规则与 `ethtool -S eth0 | grep -E 'xsk|rx_xdp_redirect'`。判据：发往 `AF_XDP` 的业务流必须通过 RSS 或 `ethtool -N` 隔离至专属硬件队列并开启 `XDP_ZEROCOPY`；若出现零拷贝接收丢包，重点排查用户态进程是否未及时往 Fill Ring 补充空闲 UMEM 帧描述符。
- [ ] **11. 巡检 DPDK 专有节点的物理核完全隔离与大页内存水位**：在 DPDK 宿主机核查 `/proc/cmdline`、`/proc/meminfo | grep HugePages` 以及 `ps -eLo psr,comm,pcpu | awk '$1 >= 4'`（检查是否有杂散线程混入轮询核）。判据：所有 PMD 轮询核必须同时配置 `isolcpus`、`nohz_full` 与 `rcu_nocbs`，核上除 PMD 线程外不得出现任何守护进程或网卡硬中断；`HugePages_Free` 充足且无跨 NUMA 节点内存借用。
- [ ] **12. 大块传输 CPU 访存饱和时评估 `io_uring` 发送零拷贝**：在单流吞吐高但 `perf top` 显示 `copy_user_enhanced_fast_string` / `_copy_from_iter` 吃掉大量 CPU 的存储或流媒体节点，检查内核版本（`uname -r >= 6.0`）与网卡 `ethtool -k eth0 | grep scatter-gather`。判据：确认 `scatter-gather: on` 与硬件校验和卸载开启后，优先在应用层接入 `IORING_OP_SEND_ZC`（或 `MSG_ZEROCOPY`）消除用户态拷贝，无需盲目改造整套 DPDK 用户态 TCP 栈。

## 延伸阅读

- 📎 [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：重传定时器 `RTO` 计算、快速重传/SACK/TLP 机制，以及丢包型 CUBIC 与模型驱动型 BBR 的底层窗口控制对比。
- 📎 [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：标准内核路径中 `rx_ring`、NAPI `netdev_budget`、`struct sk_buff` 四指针布局、GRO/TSO `44×MSS` 聚包卸载与 `SKB_DROP_REASON` 排障闭环。
- 📎 [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：如何利用原生 `XDP_DROP` 与 eBPF SYN Cookie 在公网边缘节点单机抗住数千万 pps 的洪水攻击。
- 📎 [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：Cilium 如何结合 XDP、`XDP_REDIRECT`、Maglev 一致性哈希与 EDT Bandwidth Manager 构建云原生高速服务转发面。
- 📎 [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：当 RDMA 网卡彻底绕过操作系统内核在硬件中终止传输层时，浅缓冲交换机上的 ECN（DCQCN）与优先级流控（PFC）水线如何协同防丢包与防死锁。
- 📎 [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：Appenzeller 缓冲公式、Incast `burst` 队列积压公式、M/M/1 驻留公式的集中汇总与 `tools/arith.py` 一键复算手册。

## 参考文献

[1] Guido Appenzeller, Isaac Keslassy & Nick McKeown. Sizing Router Buffers (ACM SIGCOMM, 2004) [https://dl.acm.org/doi/10.1145/1015467.1015499](https://dl.acm.org/doi/10.1145/1015467.1015499)

[2] Abhijit K. Choudhury & Ellen L. Hahne. Dynamic Queue Length Thresholds for Shared-Memory Packet Switches (IEEE/ACM Transactions on Networking, 1998) [https://doi.org/10.1109/90.664262](https://doi.org/10.1109/90.664262)

[3] Qiao Zhang, Vincent Liu, Hongyi Zeng & Arvind Krishnamurthy. High-Resolution Measurement of Data Center Microbursts (ACM IMC, 2017) [https://dl.acm.org/doi/10.1145/3131365.3131375](https://dl.acm.org/doi/10.1145/3131365.3131375)

[4] Broadcom Inc. StrataXGS Switch Solutions (Trident and Tomahawk Ethernet Switch Product Family) [https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)

[5] Vijay Vasudevan, Amar Phanishayee, Hiral Shah, Elie Krevat, David G. Andersen, Gregory R. Ganger, Garth A. Gibson & Brian Mueller. Safe and Effective Fine-grained TCP Retransmissions for Datacenter Communication (ACM SIGCOMM, 2009) [https://dl.acm.org/doi/10.1145/1592568.1592604](https://dl.acm.org/doi/10.1145/1592568.1592604)

[6] Mohammad Alizadeh, Albert Greenberg, David A. Maltz, Jitendra Padhye, Parveen Patel, Balaji Prabhakar, Sudipta Sengupta & Murari Sridharan. Data Center TCP (DCTCP) (ACM SIGCOMM, 2010) [https://dl.acm.org/doi/10.1145/1851182.1851192](https://dl.acm.org/doi/10.1145/1851182.1851192)

[7] K. K. Ramakrishnan, Sally Floyd & David Black. The Addition of Explicit Congestion Notification (ECN) to IP. RFC 3168 (2001) [https://datatracker.ietf.org/doc/html/rfc3168](https://datatracker.ietf.org/doc/html/rfc3168)

[8] Stephen Bensley, Dave Thaler, Praveen Balasubramanian, Lars Eggert & Glenn Judd. Data Center TCP (DCTCP): TCP Congestion Control for Data Centers. RFC 8257 (2017) [https://datatracker.ietf.org/doc/html/rfc8257](https://datatracker.ietf.org/doc/html/rfc8257)

[9] Linux Kernel Organization. Data Center TCP (DCTCP) Congestion Control Documentation (Documentation/networking/dctcp.rst) (2024) [https://docs.kernel.org/networking/dctcp.html](https://docs.kernel.org/networking/dctcp.html)

[10] Stanislav Fomichev, Eric Dumazet, Willem de Bruijn, Vlad Dumitrescu, Bill Sommerfeld & Peter Oskolkov. Replacing HTB with EDT and BPF (Netdev 0x14, 2020) [https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)

[11] The P4.org Applications Working Group. In-band Network Telemetry (INT) Dataplane Specification, Version 2.0 (2020) [https://p4.org/wp-content/uploads/sites/53/p4-spec/docs/INT_v2_0.pdf](https://p4.org/wp-content/uploads/sites/53/p4-spec/docs/INT_v2_0.pdf)

[12] Toke Høiland-Jørgensen, Jesper Dangaard Brouer, Daniel Borkmann, John Fastabend, Tom Herbert, David Ahern & David Miller. The eXpress Data Path: Fast Programmable Packet Processing in the Operating System Kernel (ACM CoNEXT, 2018) [https://dl.acm.org/doi/10.1145/3281411.3281443](https://dl.acm.org/doi/10.1145/3281411.3281443)

[13] Linux Foundation. Data Plane Development Kit (DPDK) Programmer's Guide: Poll Mode Driver and Environment Abstraction Layer (2024) [https://doc.dpdk.org/guides/prog_guide/](https://doc.dpdk.org/guides/prog_guide/)

[14] Linux Kernel Organization. AF_XDP — Address Family for eXpress Data Path (Documentation/networking/af_xdp.rst) (2024) [https://docs.kernel.org/networking/af_xdp.html](https://docs.kernel.org/networking/af_xdp.html)

[15] Nikita Shirokov & Ranjeeth Dasineni. Open-sourcing Katran, a Scalable Network Load Balancer (Meta Engineering Blog, 2018) [https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)

[16] Danielle E. Eisenbud, Cheng Yi, Carlo Contavalli, Cody Smith, Roman Kononov, Eric Mann-Hielscher, Ardas Cilingiroglu, Bin Cheyney, Wentao Shang & Jinnah Dylan Hosein. Maglev: A Fast and Reliable Software Network Load Balancer (USENIX NSDI, 2016) [https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud)

[17] Linux Kernel Organization. MSG_ZEROCOPY (Documentation/networking/msg_zerocopy.rst) [https://docs.kernel.org/networking/msg_zerocopy.html](https://docs.kernel.org/networking/msg_zerocopy.html)

[18] Jim Gettys & Kathleen Nichols. Bufferbloat: Dark Buffers in the Internet (ACM Queue / Communications of the ACM, 2011) [https://queue.acm.org/detail.cfm?id=2071893](https://queue.acm.org/detail.cfm?id=2071893)

[19] Linux Kernel Organization. IP Sysctl Documentation (Documentation/networking/ip-sysctl.rst) (2024) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

---

上一篇：[NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md) · [目录](./README.md) · 下一篇：[NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md)


