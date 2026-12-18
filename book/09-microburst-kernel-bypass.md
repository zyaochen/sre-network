# NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP

> 数据中心东西向网络的尾延迟毛刺与高包率丢弃受限于两道物理边界。一是机架顶（ToR）商用浅缓冲交换芯片仅靠 `32`–`165 MB` 片上共享 SRAM 吸收微秒级多对一扇入，`16×25 Gbps` 同步突发 `50 μs` 即可堆出 `1.79 MiB` 队列并诱发 `200 ms` TCP 超时重传；二是通用 Linux 内核协议栈逐包分配 `sk_buff`，单核上限停在 `1.2`–`2.0 Mpps`，远低于 `100 Gbps` 最小帧线速 `148.8 Mpps`。
>
> 本篇从交换机片上 MMU 动态阈值与排队论出发，核算微突发（Microburst）与 TCP Incast 的定量边界，拆解 ECN/DCTCP 与主机侧 Earliest Departure Time（EDT）步调发包的协同控制，并对比 Linux 内核栈、原生 XDP、`AF_XDP`、DPDK 与 `io_uring` 零拷贝的选型边界与排障清单。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **分钟级 SNMP/Prometheus 监控会把 `50 μs` 线速突发平均稀释 $`1.2 \times 10^6`$ 倍，只看带宽均值抓不到微突发丢包**。在 `100 Gbps` 端口上，持续 `50 μs` 的满载突发可灌入 `625,000 B`（`0.60 MiB`）报文，但摊入 `60 s` 采样窗口后仅拉高平均利用率约 `0.000083%` [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。定界微突发必须直接读取交换机端口出向丢包计数（`ifOutDiscards` / `tx_discards`）与片上缓冲峰值水位寄存器（Broadcom BST）。
- **商用交换芯片带宽每翻 16 倍片上 SRAM 仅涨约 5 倍，单口微秒级缓冲余量随速率升级持续收窄**。从 `3.2 Tbps` 的 Trident 3（`32 MB`）演进至 `51.2 Tbps` 的 Tomahawk 5（`165 MB`），折合每 `100G` 端口均摊缓冲从 `1.00 MB`（满载排空时间 `80.0 μs`）缩水至 `0.32 MB`（`25.8 μs`）。相比之下，配备 `8 GB` 片外 HBM 的广域边界路由器芯片（StrataDNX Jericho2 单芯片 `4.8 Tbps` 全双工）每 `100G` 口约 `166.7 MB`、`13.3 ms`，两者相差两个数量级 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。
- **Partition/Aggregate 多对一同步扇入是浅缓冲溢出的首要诱因，单次尾丢包会被 TCP `RTO_MIN` 放大成 `200 ms` 级请求停顿**。`16` 台 `25 Gbps` 存储或计算节点向同机架 `100 Gbps` 聚合节点同步回复 `50 μs`，汇聚 `400 Gbps` 入向流量，净积压速率达 `300 Gbps`。短短 `50 μs` 内即可堆起 `1,875,000 B`（`1.79 MiB`）队列并越过端口动态阈值 $`\alpha`$，导致窗口尾部报文被丢弃且凑不够 3 个重复 ACK，迫使发送端等待 Linux 默认 `200 ms` `TCP_RTO_MIN` [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604) [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
- **化解东西向微突发靠「交换机浅阈值 ECN + DCTCP 比例缩窗 + 发端 EDT 步调」，而非改换深缓冲**。交换机队列越过浅阈值 $`K`$ 时立即改写 IP 头 `CE=11` 标志：原论文与 Linux 文档经验值为 `1 Gbps` 口 `20 包`（`30 KB`）、`10 Gbps` 口 `65 包`（`100 KB`），高速端口按 $`(C \times \text{RTT})/7`$ 相应放大。发送端按标记字节占比 $`\alpha`$ 执行 $`\text{cwnd} \leftarrow \text{cwnd} \times (1 - \alpha / 2)`$ 平滑缩窗 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[8]](https://datatracker.ietf.org/doc/html/rfc8257)；配合宿主机 `tc qdisc fq`（基于最早出发时间 EDT）将 `64 KiB` TSO 超级包按微秒级时间轴均匀发出 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)，既保住满吞吐又将排队压在百微秒内。
- **突破单核 `1.2`–`2.0 Mpps` 包率上限时，云原生节点与四层网关首选原生 XDP / `AF_XDP`，专有转发网元再选 DPDK**。`100 Gbps` 以太网最小 `64 B` 帧线速高达 `148.8 Mpps`。原生 XDP 在驱动分配 `sk_buff` 之前挂载 eBPF 程序，单核 `XDP_DROP` 可达 `24.0 Mpps`（同口转发 `XDP_TX` 略低），也可经 `AF_XDP` 零拷贝直送用户态，并完整保留 Linux 路由、BGP 与 SSH 控制面 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[14]](https://docs.kernel.org/networking/af_xdp.html) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。DPDK 全轮询旁路在同一测试平台上单核丢弃可达 `43.5 Mpps`（随硬件世代更高），但须付出独占物理核 `100%` 空转与标准内核观测工具失效的运维代价 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

本文按四个网络运维维度剖析微秒级队列与高包率数据面。连通与寻址涵盖 IP 头 2 比特 ECN 透传、XDP 驱动层头部原地改写（如 Katran IPIP/GUE）与 VFIO 用户态映射；容量与排队聚焦片上共享 SRAM 动态阈值、Appenzeller 缓冲缩放、Incast 扇入积压与 M/M/1 高利用率发散；故障域与收敛分析慢分片尾丢包如何拖慢聚合请求，以及未隔离 CPU 的 DPDK 线程被抢占后引发的丢包；可观测与排查打通交换机峰值水位（BST）、丢包镜像（MoD）、内核 ECN 计数器与 `bpftool` 审计。

![东西向数据面同时受制于浅缓冲微突发与单核包率墙](assets/09-microburst-kernel-bypass/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与配置工具 |
|---|---|---|---|
| 第 1 章 · 监控盲区与浅缓冲芯片 | 带宽均值仅 15% 为何还在狂丢包？ToR 芯片到底有多少缓冲？ | 采样平均稀释、片上 SRAM、动态阈值 $`\alpha`$、$`\text{BDP}/\sqrt{N}`$ | 交换机 `tx_discards`、BST 峰值水位、`arith.py appbuf` |
| 第 2 章 · TCP Incast 与排队发散 | 为什么 16 分片查询偶发卡顿整整 `200 ms`？利用率能跑到 90% 吗？ | 多对一扇入 `burst` 算式、`RTO_MIN`、M/M/1 驻留公式 | `ss -ti`、`nstat` 重传计数、`arith.py burst / mm1` |
| 第 3 章 · ECN、DCTCP 与主机步调 | 不换深缓冲交换机，怎样消除 Incast 尾丢包与 TSO 突发？ | RFC 3168 `CE=11`、DCTCP 阈值 $`K`$ 与 $`\alpha`$、EDT `tc fq`、MoD/INT | `sysctl tcp_ecn`、`tc -s qdisc`、Streaming Telemetry |
| 第 4 章 · DPDK、XDP 与 `AF_XDP` | 单核卡在百万 pps 时，该上 DPDK 全旁路还是内核 XDP？ | `148.8 Mpps` 线速、`xdp_buff`、UMEM 零拷贝、PMD 轮询、`SEND_ZC` | `bpftool net show`、`ethtool -S xdp_*`、`dpdk-devbind.py` |
| 第 5–6 章 · 生产误区与 Runbook | 调大缓冲和乱上 DPDK 踩过哪些坑？线上毛刺按什么顺序查？ | Bufferbloat、ECN 洗白、`isolcpus` 饥饿、12 项排障清单 | `tcpdump -v`（验 ToS）、`ss -ti`、`perf` |

## 第 1 章 · 分钟级监控平均值只有 15%，交换机为何在微秒级丢包

生产值班中常见一类认知错位：存储或搜索团队拿着应用端 `200 ms` 超时日志与 `TCP Retransmission` 抓包排查，Prometheus 上 ToR 下联口曲线却平缓停在 `15 Gbps`（`100 Gbps` 端口利用率仅 `15%`）。其根源在于监控采样时间尺度与交换机硬件缓冲时间尺度相差六个数量级 [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。

### 1.1 采样窗口的百万倍稀释效应：`rate(ifOutOctets[1m])` 为什么失明

传统网络监控靠 SNMP 轮询 `ifHCOutOctets`，或通过 gNMI 每 `15 s`–`60 s` 采集一次端口累计发包字节数 $`C(t)`$，再用 PromQL 计算窗口斜率：

$$\bar{R}_{[t-\Delta T, t]} = \frac{C(t) - C(t - \Delta T)}{\Delta T} \times 8$$

当窗口长度取 $`\Delta T = 60\text{ s}`$ 时，它输出的只是这 `60,000,000 μs` 内的算术平均比特率。而在 `100 Gbps` 高速以太网上，发送一个标准 `1500 B` 帧的物理串行化时间（可由 `python3 tools/arith.py serial 1500 100` 复算）仅为 `0.120 μs`（`120 ns`）。

设某台 `100 Gbps` ToR 下联口在 `60 s` 周期的前 `59.99995 s` 空闲，仅在某次分布式查询扇入的 `50 μs` 内涌入满载甚至超载流量。按 `0.05 ms` 调用 `python3 tools/arith.py bdp 100 0.05` 可知，`100 Gbps` 线速在 `50 μs` 内可传输 `625,000 B`（约 `0.60 MiB`，折合 `416` 个标准 `1500 B` 帧）。若多入向口在这 `50 μs` 内同时灌包，端口缓冲会被填满并触发硬件尾丢包（Tail Drop）。但在 `60 s` 监控曲线上，该尖峰被稀释了 $`60\text{ s} / 50\text{ }\mu\text{s} = \mathbf{1.2 \times 10^6}`$ 倍，贡献的平均速率增量只有：

$$\Delta \bar{R} = 100\text{ Gbps} \times \frac{50 \times 10^{-6}\text{ s}}{60\text{ s}} \approx 0.0000833\text{ Gbps} = 0.0833\text{ Mbps} = 83.3\text{ kbps}$$

即便每毫秒都出现一次 `50 μs` 的 `100 Gbps` 满载突发，一分钟平均带宽也不过 `5 Gbps`（利用率 `5%`）。Zhang 等人在 ACM IMC 2017 以 `25 μs` 分辨率轮询大型生产数据中心交换机实测发现：约 `90%` 的丢包发生在 ToR 至服务器方向，短于 `1 ms` 的微突发占绝大多数拥塞事件。其测量机架上超过 `70%` 的突发仅持续数十微秒，P90 持续时间不超过 `200 μs`，在秒级与分钟级带宽图上几乎不可见 [[3]](https://dl.acm.org/doi/10.1145/3131365.3131375)。因此不要用 `ifOutOctets` 分钟均值判断网络是否拥塞，直接证据是单调递增的硬件丢包计数器（`ifOutDiscards` / `mmu_drop`）与微秒级硬件峰值水位。

### 1.2 浅缓冲商用交换芯片（SRAM）与广域深缓冲路由器（HBM）的物理鸿沟

既然 `50 μs` 突发就能攒出近兆字节队列，为什么 ToR 与 Spine 交换机不配几 GiB 内存？限制来自高速交换芯片（ASIC）的存储器带宽与芯片面积成本 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。

一台总交换容量 `51.2 Tbps`（如 `64 × 800 Gbps` 或 `512 × 100 Gbps`）的单芯片交换机在全端口满载收发时，缓冲存储器所需总读写带宽达 $`2 \times 51.2\text{ Tbps} = 102.4\text{ Tbps}`$（`12.8 TB/s`，十进制 $`1.28 \times 10^{13}\text{ B/s}`$），且每 `64 B`–`256 B` 信元（Cell）的随机读写延迟须压在十纳秒级：

- **商用浅缓冲交换芯片（Shallow-Buffer Merchant Silicon，片上 SRAM）**：普通片外 DDR4/DDR5 内存带宽仅几十 `GB/s`，差出两百倍以上。能在单颗裸片（Die）上提供数十 `TB/s` 随机带宽并保持亚微秒时延（Cut-Through / Store-and-Forward 约 `400`–`800 ns`）的介质，是直接蚀刻在 ASIC 内部的片上静态随机存储器（On-Chip SRAM） [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。然而 6 晶体管（6T）SRAM 极占晶圆面积，即便在 5 nm 制程下，百余 MiB 的 SRAM 也会占掉近半颗芯片。因此主流 Clos 交换芯片（Broadcom StrataXGS Trident / Tomahawk、NVIDIA Spectrum、Cisco Silicon One 交换形态）均采用片上共享浅缓冲，整芯片共享 `32`–`165 MB`。
- **深缓冲路由器芯片（Deep-Buffer Silicon，片上 SRAM + 片外 HBM/GDDR）**：面向跨地域骨干网（WAN）与数据中心边界互联（DCI，见 [NET-10](./10-dci-backbone-srv6.md)）的芯片（如 Broadcom StrataDNX Jericho2 / Jericho3），需应对 `50`–`150 ms` 跨洋 RTT 与 `100G → 10G` 降速汇聚，因而借助虚拟输出队列（VOQ）与 2.5D CoWoS 片外高带宽内存（HBM，容量 `4`–`16 GiB`）提供毫秒级缓冲。代价是功耗翻倍、采购成本更高、转发流水线时延升至数微秒，在东西向微秒级流量下大缓冲反而会引发队头排队膨胀 [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs) [[18]](https://queue.acm.org/detail.cfm?id=2071893)。

对比近三代商用芯片总带宽、缓冲介质与折合每 `100G` 端口缓冲余量可见：芯片总交换带宽翻了 16 倍（`3.2 Tbps` → `51.2 Tbps`），片上 SRAM 仅增长约 5 倍（`32 MB` → `165 MB`），单口满载排空时间从 `80.0 μs` 降至 `25.8 μs`：

![商用浅缓冲芯片按 100G 口摊薄不足 1 MB，远小于广域网深缓冲](assets/09-microburst-kernel-bypass/fig-02.svg)

对照上图逐行验证物理算式（均按全双工端口总容量与厂商十进制 `MB`/`GB` 口径折算）：
- **Broadcom Trident 3（BCM56870，典型 `25G/100G` ToR）**：总容量 `3.2 Tbps`（等效 `32 × 100G` 口），片上共享 SRAM `32 MB`，均摊每 `100G` 口 `1.00 MB`，`100 Gbps` 线速满载排空时间为 $`1.00 \times 10^6 \times 8 / 10^{11} = \mathbf{80.0\text{ }\mu\text{s}}`$ [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)；
- **Broadcom Tomahawk 3（BCM56980，主流 `100G/400G` Leaf/Spine）**：总容量 `12.8 Tbps`（等效 `128 × 100G` 口），片上共享 SRAM `64 MB`，均摊每 `100G` 口降至 `0.50 MB`，满载排空时间缩短至 `40.0 μs`；
- **Broadcom Tomahawk 5（BCM78900，高密 `400G/800G` Spine）**：总容量 `51.2 Tbps`（等效 `512 × 100G` 口），片上共享 SRAM `165 MB`，均摊每 `100G` 仅剩 `0.32 MB`（约 `322 KB`），满载排空时间仅 `25.8 μs`；
- **Broadcom StrataDNX Jericho2（BCM88690，广域边界深缓冲路由）**：单芯片全双工容量 `4.8 Tbps`（等效 `48 × 100G` 口；厂商按收发双向标称 `9.6`/`10 Tbps`），外挂 `8 GB` HBM，均摊每 `100G` 口 `166.7 MB`，满载可缓存 `13.3 ms`，是同速率浅缓冲芯片的 `160`–`500` 倍。

### 1.3 MMU 共享缓冲池动态阈值（Dynamic Threshold $`\alpha`$）与 Appenzeller 法则

面对有限的 `32`–`165 MB` 片上 SRAM，交换机内存管理单元（MMU）不能静态平分给 `128` 个端口：静态切分下即使只有 1 口拥塞也只能用 `0.50 MiB`，其余 `63.5 MiB` 闲置。反过来，若完全先到先得不设上限，1 个过载端口会耗尽全片 `64 MiB`，令同芯片其余 `127` 口连 BGP 心跳包都发不出去。

主流浅缓冲交换芯片的 MMU 普遍采用 Choudhury 与 Hahne 在 1998 年提出的动态阈值算法（Dynamic Queue Length Thresholds，简称 DT 或 $`\alpha`$ 切分） [[2]](https://doi.org/10.1109/90.664262)。MMU 仅为每个队列保留极小私有保底缓冲（Min Guarantee，数 KiB 至十余 KiB），其余绝大部分 SRAM 划入全局共享池（总容量 $`B_{\text{shared}}`$）。任意时刻 $`t`$，设共享池剩余空闲字节为 $`B_{\text{rem}}(t)`$，则单条输出队列 $`i`$ 允许占用的上限 $`T_i(t)`$ 正比于当前剩余空闲池：

$$T_i(t) = \alpha \cdot B_{\text{rem}}(t)$$

无量纲系数 $`\alpha`$ 通常配置为 2 的幂次，在 Broadcom SONiC / EOS / NX-OS 中常见档位为 $`1/8, 1/4, 1/2, 1, 2, 4, 8`$ [[2]](https://doi.org/10.1109/90.664262)。该算法同时兼顾单口突发吸收与多口公平隔离：

- **单端口突发场景（$`M = 1`$ 个拥塞队列）**：稳态触顶时 $`Q = T_1 = \alpha (B_{\text{shared}} - Q)`$，单队列最高可借用共享池比例为：
  $$\frac{Q_{\max}}{B_{\text{shared}}} = \frac{\alpha}{1 + \alpha}$$
  若配 $`\alpha = 8`$，单口最多借走 $`8 / (1 + 8) = \mathbf{88.9\%}`$（`32 MiB` 池中约 `28.4 MiB`），同时留出 `11.1%` 保护空闲端口的控制报文；若配 $`\alpha = 1`$，单口最多借走 `50%`。
- **多端口并发拥塞场景（$`M`$ 个队列同时满载）**：由对称性 $`Q = \alpha (B_{\text{shared}} - M \cdot Q)`$，每队列上限收缩为：
  $$Q_i = \frac{\alpha}{1 + M \cdot \alpha} B_{\text{shared}}$$
  当机架内同时有 $`M = 16`$ 个下联口突发且 $`\alpha = 2`$ 时，单口上限从独享时的 `66.7%` 降至 $`2 / (1 + 32) \approx \mathbf{6.06\%}`$。在 `30 MiB` 共享池上每口仅剩 `1.82 MiB`；在 `64 MiB` 芯片上 `32` 口并发拥塞时，单口上限同样低于 `2 MiB`。

在队列理论上，浅缓冲用于核心与汇聚链路的依据是 Appenzeller、Keslassy 与 McKeown 在 SIGCOMM 2004 证明的缓冲缩放定律 [[1]](https://dl.acm.org/doi/10.1145/1015467.1015499)。早期经验法则要求路由器缓冲 $`B = C \times \text{RTT}`$，以确保单条大象流乘性减窗减半后不断流（见 [NET-03](./03-tcp-congestion.md)）。但当链路复用 $`N`$ 条统计独立、步调不同步的长连接 TCP 流时，中心极限定理使窗口锯齿相互抵消，维持近 `100%` 利用率所需缓冲缩减为：

$$B_{\text{Appenzeller}} = \frac{C \times \text{RTT}}{\sqrt{N}}$$

调用复算脚本检验一条 `10 Gbps`、跨区 `50 ms` RTT、承载 `10,000` 条独立长流的汇聚链路：

```bash
$ python3 tools/arith.py appbuf 10 50 10000
full BDP 59.60 MiB, BDP/sqrt(N) 610.4 KiB
```

完整带宽时延积为 `59.60 MiB`，经 $`\sqrt{10000} = 100`$ 折减后仅需 `610.4 KiB`。但 Appenzeller 法则依赖一个关键前提：$`N`$ 条流必须相互独立、彼此不同步 [[1]](https://dl.acm.org/doi/10.1145/1015467.1015499)。一旦数据中心应用在同一微秒触发数十台机器同步回包，统计复用前提即失效，浅缓冲会迅速溢出。

## 第 2 章 · TCP Incast 与同步扇入坍缩：多对一查询尾延迟的核心成因

在微服务、分布式存储与大模型基础设施中，最常见的东西向模式恰恰违背「流间统计独立」假设，即 Partition/Aggregate（分片扇出 / 同步汇聚） [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

### 2.1 四类典型 Partition/Aggregate 同步扇入现场

只要一次高层业务请求将子任务发往 $`F`$ 台后端节点并行读取，并等待全部 $`F`$ 台返回（Barrier 同步屏障）再拼接结果，就会在汇聚节点（Aggregator）所连 ToR 下联口上形成多对一 Incast [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)：

1. **分布式搜索与推荐召回引擎**：检索网关收到查询后，在同一微秒向 `16`–`64` 个倒排索引分片（Shard）广播 RPC。各分片内存命中后几乎在同一百微秒窗口内将数十至数百 KiB 候选集发回网关 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
2. **分布式块/文件存储（Ceph RADOS / HDFS 条带化读）**：客户端读条带化大块对象时，并行向多个 OSD / DataNode 拉取各 `64 KiB`–`256 KiB` 数据片。Nagle 等人于 2004 年在并行文件系统场景命名了 TCP Incast，Phanishayee 等人与 Vasudevan 等人（SIGCOMM 2009）量化了其吞吐坍缩并提出微秒级 `RTO_MIN` 缓解方案 [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)。
3. **分布式内存缓存批量聚合（Redis Cluster Pipeline / MGET）**：业务 Pod 发起跨多槽位批量拉取，数十个 Redis 分片在亚毫秒内同步吐出响应帧。
4. **AI 训练 DataLoader 与推理 KV Cache 拉取**：训练节点每个 Step 开始前并发从对象缓存拉取多路样本，或 Prefill-Decode 分离架构下 Decode 节点并发汇聚多份历史 KV 块（见 [NET-18](./18-ai-collective-traffic.md) 与 [NET-20](./20-gpu-fabric-sre.md)）。

![16 节点扇入 50 μs 撑爆浅缓冲，触发 200 ms 超时](assets/09-microburst-kernel-bypass/fig-03.svg)

### 2.2 微突发队列积压算例与 `200 ms` `RTO_MIN` 尾延迟放大

用算术复现上图的微秒级拥塞。设 $`F = 16`$ 台 Worker 节点（每台配 `25 Gbps` 网卡，处于 `initcwnd = 10` 或稳态窗口）同时向连在 `100 Gbps` 下联口的 Aggregator 返回各约 `156 KB`（`152.6 KiB`）分片结果，线速齐射持续 $`\Delta t = \mathbf{50\text{ }\mu\text{s}}`$：

- **瞬时入向汇聚总速率**：$`R_{\text{in}} = 16 \times 25\text{ Gbps} = \mathbf{400\text{ Gbps}}`$；
- **Aggregator 下联口最大排空速率**：$`R_{\text{out}} = \mathbf{100\text{ Gbps}}`$；
- **队列净积压速率**：$`R_{\text{net}} = R_{\text{in}} - R_{\text{out}} = 400 - 100 = \mathbf{300\text{ Gbps}}`$（每秒净攒 `37.5 GB` 队列）；
- **持续 `50 μs` 堆出的瞬时队列体积**：

$$\Delta Q = \frac{(F \cdot R_{\text{worker}} - R_{\text{agg}}) \times 10^9}{8} \times \Delta t = \frac{300 \times 10^9}{8} \times 50 \times 10^{-6} = \mathbf{1,875,000\text{ B}} \approx \mathbf{1.79\text{ MiB}}$$

用 `tools/arith.py` 校验该算例：

```bash
$ python3 tools/arith.py burst 16 25 100 50
queue buildup 1,875,000 B (1.79 MiB)
```

短短 `50 μs` 内，该出向端口已积压 `1.79 MiB` 数据。对照第 1.3 节算出的浅缓冲动态阈值，在多端口繁忙的 Tomahawk 3（`64 MiB`）或 Trident 3（`32 MiB`）ToR 上，单个普通单播队列上限常仅 `0.8`–`1.5 MiB`。队列在第 `35`–`45 μs` 越过阈值 $`T_i(t)`$，交换机 MMU 对后续报文执行尾丢包（Tail Drop）。

更关键的是尾丢包在 TCP 栈引发的重传超时放大（RTO Amplification） [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)：
1. 每个 Worker 单轮返回的响应体量往往只有几十至一百多 KiB，处于突发尾部的数据包进入交换机时队列水位最高，因此最容易在越过动态阈值后被 MMU 丢弃；
2. 由于丢掉的是本轮回复的末尾或剩余报文，发送端随后不再有新的数据包发往接收端，接收端无法凑齐触发快速重传（见 [NET-03](./03-tcp-congestion.md)）所需的 3 个重复 ACK。即便现代 Linux 默认开启了 TLP（Tail Loss Probe）尾部丢包探测机制，在多路齐射导致整窗尾部连续丢失的场景下，连接仍有高概率退化为重传定时器超时；
3. 一旦退化为超时重传（RTO），尽管数据中心机房内部的真实往返时延（RTT）仅 `50`–`200 μs`，Linux 内核为防范广域网抖动硬编码的最小重传超时 `TCP_RTO_MIN` 默认仍高达 `200 ms`（对应内核宏 `HZ/5`，定义于 `include/net/tcp.h`）[[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)；
4. 受上层分布式查询的同步屏障约束，`15` 台未发生丢包的 Worker 虽然在 `150 μs` 内就完成了全部回传，整条上游 RPC 却仍会被那 `1` 台丢包的慢节点（Straggler）拖住，必须空等 `200 ms` 超时重传完成。`50 μs` 的微突发由此把应用侧尾延迟放大了 `1,000` 倍以上。当并行扇入度 $`F`$ 进一步升至 `32` 或 `64` 时，几乎每一轮查询都至少会有一路撞上尾丢包，系统整体有效吞吐（Goodput）会从数 Gbps 骤降至几 Mbps，形成典型的 TCP Incast 吞吐坍缩 [[5]](https://dl.acm.org/doi/10.1145/1592568.1592604)。

### 2.3 M/M/1 排队非线性发散：为什么交换机瞬时利用率一过 80% 尾延迟就失控

即便没有同步齐射，只要端口在毫秒级窗口内的瞬时到达率逼近线速，排队时延也会呈双曲线陡升。在 M/M/1 模型中，设泊松到达率为 $`\lambda`$、指数分布单包服务时间均值为 $`S = 1/\mu`$、端口利用率为 $`\rho = \lambda / \mu \in [0, 1)`$，数据包在交换机队列中的平均系统驻留时间（排队等待加串行化发送） $`T`$ 为：

$$T(\rho) = \frac{S}{1 - \rho}$$

以基准服务时间刻度 $`S = \mathbf{10\text{ }\mu\text{s}}`$ 为例（对应微突发簇或大帧调度单元），调用 `python3 tools/arith.py mm1 10 <util>` 计算不同利用率下的平均驻留时间：

```bash
$ python3 tools/arith.py mm1 10 90
mean sojourn 100.0 (unit of S)

$ python3 tools/arith.py mm1 10 99
mean sojourn 1000.0 (unit of S)
```

将利用率从 `10%` 到 `99%` 的复算结果绘出：`10% → 11.1 μs`、`30% → 14.3 μs`、`50% → 20.0 μs`、`70% → 33.3 μs`、`80% → 50.0 μs`、`90% → 100.0 μs`、`95% → 200.0 μs`、`99% → 1000.0 μs`，可直观看到分母 $`(1 - \rho)`$ 趋零时的急剧拐点：

![链路利用率超 80% 后排队非线性发散，99% 时暴涨百倍](assets/09-microburst-kernel-bypass/fig-04.svg)

在 `50%` 利用率下，排队仅使驻留时间翻 1 倍（`20.0 μs`）；跨过 `80%`（`50.0 μs`，`5×`）拐点后曲线陡升：`90%` 时达 `100.0 μs`（`10×`），`95%` 时为 `200.0 μs`（`20×`），`99%` 时达 `1000.0 μs`（`1 ms`，`100×`）。真实数据中心流量还具备重尾自相似与 ON/OFF 突发特征，方差大于泊松过程，Pollaczek–Khinchine 公式中的突发变异系数 $`C_a^2 \gg 1`$ 会把等待时间再乘上数倍。因此，依赖队列填满丢包才缩窗的传统算法（如标准 CUBIC）在浅缓冲机房中难以同时兼顾低抖动与低丢包 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

## 第 3 章 · 数据中心拥塞控制：ECN 显式拥塞通知、DCTCP 与主机 Pacing

浅缓冲交换机等不起队列填满丢包再反馈，有效解法是把拥塞信号从「丢包（Loss）」前移到「浅队列早期打标（Early Marking）」，并在宿主机出口把 `64 KiB` 的 TSO 突发块按微秒级节奏匀开。

### 3.1 RFC 3168 显式拥塞通知（ECN）：用 IP 头低 2 位传递早期水位

IETF 在 RFC 3168 中将 IPv4 头部 `ToS` 字节与 IPv6 头部 `Traffic Class` 字节的最低 2 个比特（Bit 6 与 Bit 7）定义为 ECN 字段，与前 6 比特 DSCP 互不干扰 [[7]](https://datatracker.ietf.org/doc/html/rfc3168)：

| ECN 2 比特编码 | 标准名称 | 物理含义与谁来写入 |
|---|---|---|
| `00` | `Non-ECT` | 发送端或当前连接不支持 ECN；交换机遇到拥塞时只能按传统方式丢包 |
| `10` | `ECT(0)` | ECN-Capable Transport (0)：发送端声明本报文支持 ECN（Linux 默认打标值） |
| `01` | `ECT(1)` | ECN-Capable Transport (1)：同表支持 ECN（供 L4S / Accurate ECN 等扩展区分） |
| `11` | `CE` | Congestion Experienced：沿途某台交换机检测到队列越过阈值，原地将 `10`/`01` 改写为 `11` 放行，不丢弃报文 |

为将 IP 层 `CE=11` 信号传回传输层发送端（交换机标记正向数据包，ACK 走回程路径），RFC 3168 在 TCP 头部标志字节启用了 `ECE`（ECN-Echo）与 `CWR`（Congestion Window Reduced）两位 [[7]](https://datatracker.ietf.org/doc/html/rfc3168)：
1. **三次握手协商**：客户端发 `SYN` 时置位 `ECE + CWR`；服务端若同意开启 ECN，在 `SYN+ACK` 中仅置位 `ECE`（不置 `CWR`）完成确认，此后双方发出的数据包均携带 `ECT(0)=10`。
2. **反馈机制**：沿途 ToR 或 Spine 交换机检测到拥塞时，把正向数据包 IP 头改写为 `CE=11`。接收端收到 `CE=11` 后，在回传 TCP `ACK` 中持续置位 `ECE`。发送端收到 `ECE` 执行缩窗，并在下一个发出的数据包置位 `CWR`，通知接收端停止回显 `ECE` [[7]](https://datatracker.ietf.org/doc/html/rfc3168)。

然而，原版 RFC 3168 配标准 CUBIC 仍无法根治数据中心 Incast。传统 RFC 3168 把 `ECE` 视为等同于丢包的二元信号：单个 RTT 内只要收到 1 个 `CE` 包，CUBIC 立即削减 `30%`（Reno 削减 `50%`）拥塞窗口。在浅缓冲队列中，阈值设高挡不住微突发丢包，设低又会因轻微抖动导致窗口减半、链路吞吐骤降（Underflow）[[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。

### 3.2 DCTCP（Data Center TCP）：浅队列阈值 $`K`$ 与拥塞比例 $`\alpha`$ 平滑缩窗

Alizadeh 等人在 SIGCOMM 2010 提出的 DCTCP（后标准化为 RFC 8257，内置于 Linux 内核 `tcp_dctcp` 模块）通过两项改动兼顾近零排队时延与满线速吞吐 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[8]](https://datatracker.ietf.org/doc/html/rfc8257) [[9]](https://docs.kernel.org/networking/dctcp.html)：

![DCTCP 在浅队列阈值 K 提前打标，维持百微秒级近空队列](assets/09-microburst-kernel-bypass/fig-05.svg)

1. **交换机侧：极浅的瞬时队列阶跃阈值 $`K`$**。DCTCP 抛弃传统 RED（Random Early Detection）的指数加权平均队列滤波与随机概率曲线，只直接比对交换机出向端口的当前瞬时队列长度 $`Q_{\text{inst}}`$：每当新报文入队时，若 $`Q_{\text{inst}} > K`$ 就 100% 原地改写 IP 头为 `CE=11`，否则原样放行 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。为了确保单条长流在锯齿状缩窗期间不至于把交换机队列排空断流，理论阈值下限满足 $`K > (C \times \text{RTT}) / 7`$。按原论文与 Linux `dctcp` 内核文档在 `100`–`300 μs` 机房 RTT 下的经验值，`1 Gbps` 端口设为 $`K = 20`$ 包（约 `30 KB`），`10 Gbps` 端口设为 $`K = \mathbf{65\text{ 包}}`$（约 `100 KB`，仅对应 `80 μs` 排队）。按同一公式推广到 `100 Gbps` 端口与 `100 μs` RTT 场景时，理论下限 $`(C \times \text{RTT}) / 7`$ 约为 `179 KB`（约 `119 包`），满载排空耗时仅约 `14 μs`，交换机剩余的上兆字节动态共享缓冲可以全部留作吸收短时多流齐射的安全垫 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192)。
2. **接收端侧：逐状态跳变精确回显**。不同于传统 RFC 3168 在收到任意 `CE` 包后持续置位 `ECE` 直至收到发送端 `CWR` 才复位，DCTCP 接收端会在连接上下文中持续跟踪每个到达数据包的 `CE` 状态位；一旦相邻数据包在 `CE=1` 与 `CE=0` 之间发生状态翻转，就立刻打破延迟确认（Delayed ACK）等待并单独回发 `ACK`，确保发送端能够精确统计过去一个 RTT 内被打 `CE` 标的字节比例 [[8]](https://datatracker.ietf.org/doc/html/rfc8257)。
3. **发送端侧：按拥塞程度 $`\alpha`$ 成比例微调窗口**。每个 RTT 结束时，发送端算出本轮被标记 `CE` 的已确认字节占比 $`F = \text{Bytes}_{\text{ECN}} / \text{Bytes}_{\text{Total}} \in [0, 1]`$，用指数加权移动平均更新拥塞估计因子 $`\alpha`$（Linux 内核参数 `dctcp_shift_g = 4`，权重 $`g = 1/16`$）：

$$\alpha \leftarrow (1 - g) \cdot \alpha + g \cdot F$$

一旦本轮存在 `CE` 标记，发送端按 $`\alpha`$ 大小成比例缩窗 [[8]](https://datatracker.ietf.org/doc/html/rfc8257)：

$$\text{cwnd} \leftarrow \text{cwnd} \times \left(1 - \frac{\alpha}{2}\right)$$

当队列刚越过阈值 $`K`$（如 `10 Gbps` 口 `65 包`）、仅 `10%` 报文被打标（$`\alpha \approx 0.1`$）时，窗口只下调 `5%`（$`1 - 0.1/2 = 0.95`$），链路不掉速。而当 `16` 路 Incast 齐射使近 `100%` 报文被打标（$`\alpha \to 1.0`$）时，公式自动执行最大 `50%` 缩窗（$`1 - 1/2 = 0.5`$），迅速压住扇入流量。在 Linux 生产节点启用 DCTCP 并收紧机房内部路由级 `rto_min` 兜底只需三步 [[9]](https://docs.kernel.org/networking/dctcp.html)：

```bash
# 1. 加载并启用 DCTCP（Linux tcp_dctcp 带 TCP_CONG_NEEDS_ECN 标志会自动请求 ECN；设 tcp_ecn=1 可同时确保非 DCTCP 连接主动协商；tcp_ecn_fallback 默认为 1，内核文档允许按需设为 0）
$ modprobe tcp_dctcp
$ sysctl -w net.ipv4.tcp_congestion_control=dctcp
$ sysctl -w net.ipv4.tcp_ecn=1

# 2. 对机房东西向网段单独将路由级 RTO_MIN 从 200 ms 收紧至 5 ms（防极端尾丢包兜底）
$ ip route change 10.16.0.0/12 via 10.16.0.1 dev eth0 rto_min 5ms
```

### 3.3 主机发包步调（Host Pacing）：用 `tc fq` 与 EDT 均匀化 `64 KiB` TSO 突发

微突发的另一源头在发送端网卡。如 [NET-05](./05-linux-netstack.md) 第 2.2 节所述，25G/100G 节点普遍开启 TSO，内核一次将 `64 KiB`（`44 × 1460 B`）的 `sk_buff` 交给网卡。即便某条 TCP 连接长期目标速率仅 `2 Gbps`，网卡收到这 `64 KiB` 后仍会以物理线速（`25 Gbps` 或 `100 Gbps`）把 `44` 个帧背靠背（帧间仅隔 `12 B` IFG）发往 ToR。几十台宿主机的 TSO 批次在微秒尺度撞车，就会在交换机里制造微突发 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)。

早期内核用令牌桶队列（如 `HTB`）限速，但多核共享单个全局 `qdisc` 根锁在高速网卡下会引发锁争用与尾延迟放大。Google（Eric Dumazet 等）自 Linux 4.20 起在 TCP 栈引入 EDT（Earliest Departure Time，最早出发时间）架构，将限速与步调迁至 `BPF + FQ + EDT` [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)：
1. **给数据包写入纳秒级出发时间戳**：TCP 协议栈（BBR 自带步调，或为 CUBIC/DCTCP 开启 `sk_pacing_rate`）及 `tc` 层 eBPF 程序不再阻塞在令牌桶中，而是依据 `pacing_rate` 计算包允许离开发送端的精确纳秒时刻，写入 `skb->tstamp`。
2. **`sch_fq`（Fair Queue）时间轮调度**：网卡出口挂载 `fq` 队列规则，按流哈希维护红黑树/时间轮（或下发给支持硬件 Tx Launch Time 卸载的智能网卡，如 Intel `igc` / Mellanox `mlx5`），等到时钟达到 `skb->tstamp` 才发送。它配合 TCP 栈 TSO 自动切分与 `fq` 的 `quantum` 控制单次突发量 [[10]](https://netdevconf.info/0x14/session.html?talk-replacing-HTB-with-EDT-and-BPF)。

线上检查网卡是否已启用 `fq` 步调并观察被延迟匀化的包计数（`throttled`）：

```bash
$ tc qdisc replace dev eth0 root fq maxrate 25gbit
$ tc -s qdisc show dev eth0
qdisc fq 8001: root refcnt 17 limit 10000p flow_limit 100p buckets 1024 orphan_mask 1023 quantum 3028b initial_quantum 15140b low_rate_threshold 550Kbit refill_delay 40ms
 Sent 94820193844 bytes 64109283 pkt (dropped 0, overlimits 0 requeues 12)
  flows 842 (inactive 610 throttled 28) gc 0 highprio 0 throttled 19402831 latency 14.2us
```

在云原生环境中，Cilium 的 Bandwidth Manager 同样以 `eBPF + EDT + sch_fq` 取代 `HTB`，为每个 Pod 实施零锁争用的纳秒级发包步调（见 [NET-14](./14-container-cni.md)）。

### 3.4 微秒级定位工具：BST 峰值水位、INT 带内遥测与丢包镜像（MoD）

需要定位具体毫秒、队列与源目 IP 引发的微突发时，现代数据中心交换机提供四层硬件遥测能力：

- **Broadcom BST（Buffer Statistics Tracking，硬件峰值水位锁存）**：ASIC 内部 MMU 在每个时钟周期比对各端口、优先级队列及共享服务池的占用信元数，锁存周期内历史最高水位（Peak Watermark） [[4]](https://www.broadcom.com/products/ethernet-connectivity/switching/strataxgs)。即使软件 Agent 每 `5 s` 读取并清零一次（Clear-on-Read），期间只要出现过一次 `30 μs` 突发，BST 也能准确记录「`UC3` 队列峰值曾触达 `1.84 MiB`」。
- **gNMI Streaming Telemetry（流式遥测推送）**：取代低效的 SNMP 轮询，交换机 NOS（SONiC、Arista EOS 等）通过 gRPC/gNMI 按秒级或事件触发（On-Change）推送队列高水位、ECN 打标包数（`ecn_marked_packets`）与尾丢包增量。
- **INT（In-band Network Telemetry，带内路径遥测）**：可编程芯片（如 Tofino 或支持 IFA/IOAM 的商用芯片）在转发业务包时，将交换机 ID、入出端口号、入队/出队纳秒时间戳与瞬时队列深度写入扩展头部（如 VXLAN-GPE / GENEVE TLV），由末跳 ToR 或接收端主机剥离上报 [[11]](https://p4.org/wp-content/uploads/sites/53/p4-spec/docs/INT_v2_0.pdf)。由此可直接从慢请求报文读出「第 2 跳 Spine 排队 `4 μs`，第 3 跳目标 ToR 排队 `380 μs`」。
- **Mirror-on-Drop（MoD，丢包硬件镜像）与 Packet Trimming**：BST 仅指出哪个口丢了包，无法指出源流。开启 ASIC 硬件 MoD 后，每当 MMU 因越过动态阈值或 ACL 规则丢包，硬件截取前 `128 B`（含外层隧道头与内层五元组）经 ERSPAN / PSAMP 隧道发往分析器。在 AI 网络演进中，Packet Trimming 则削去被丢弃包的载荷仅留头部高优直送接收端，缩短重传等待（见 [NET-20](./20-gpu-fabric-sre.md)）。

## 第 4 章 · 突破内核单核包率墙：DPDK、XDP 与 AF_XDP 怎么选

解决了交换机浅缓冲排队后，高速数据面的第二道限制在服务器 CPU 与内核网络栈的按包开销。大块存储靠 TSO/GRO 把 `44` 个包合成 1 个超级包，单核即可跑满 `100 Gbps`；但四层负载均衡、权威 DNS、DDoS SYN Flood 清洗或行情分发面对的是无法 GRO 合并的 `64 B`–`128 B` 小包，通用内核协议栈会很快触及单核包率上限 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

### 4.1 `148.8 Mpps` 线速算术与 Linux `sk_buff` 协议栈为什么卡在 `1.2`–`2.0 Mpps`

按 IEEE 802.3 标准，最小以太网帧为 `64 B`（`14 B` 二层头 + `46 B` 最小载荷 + `4 B` FCS），加上 `8 B` 前导码/帧起始定界符与 `12 B` 帧间间隙（IFG），每帧在线路上固定消耗 $`64 + 8 + 12 = \mathbf{84\text{ B}} = \mathbf{672\text{ bits}}`$（见 [NET-01](./01-l2-l3-mtu.md)）：

- **`10 Gbps` 最小帧线速**：$`10 \times 10^9 / 672 \approx \mathbf{14.88\text{ Mpps}}`$（每包时间预算 `67.2 ns`）；
- **`25 Gbps` 最小帧线速**：$`25 \times 10^9 / 672 \approx \mathbf{37.20\text{ Mpps}}`$（每包时间预算 `26.9 ns`）；
- **`100 Gbps` 最小帧线速**：$`100 \times 10^9 / 672 \approx \mathbf{148.8\text{ Mpps}}`$（准确值 `148.8095 Mpps`，每包仅 `6.72 ns`，在 `3.0 GHz` CPU 上约 `20` 个时钟周期）。

在 Høiland-Jørgensen 等人的 CoNEXT 2018 基准实测中，单颗物理核即使在最早的 `iptables raw` 表直接丢包也仅达 `4.8 Mpps`，开启 `nf_conntrack` 后跌至 `1.8 Mpps`，软件路由与 Linux IPVS 四层负载均衡单核则落在 `1.2`–`2.0 Mpps` 区间，距 `100G` 线速 `148.8 Mpps` 差出近百倍 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。通用内核逐包路径的主要开销来自四处：
1. **`struct sk_buff` 分配、清零与释放**：每帧均需分配并初始化约 `256 B` 的 `sk_buff` 元数据头（跨越 4 条 `64 B` Cache Line），分配器、原子引用计数与缓存行写失效耗掉上百周期；
2. **逐包 IOMMU / DMA 映射与取消映射**：未启用持久页池复用的传统驱动频繁操作 DMA 映射；
3. **多层协议间接调用与锁开销**：从 NAPI 软中断进入 `netif_receive_skb()`，历经设备层、`tc`、Netfilter 钩子链、路由查表及 Spectre/Meltdown 缓解引入的 Retpoline 间接分支开销；
4. **内核态到用户态切换与 `copy_to_user()` 拷贝**：普通 Socket 代理还额外承受系统调用与套接字锁开销。

跨越单核百万包率上限分化出两条路线：将网卡整体移入用户态轮询的 DPDK，以及留在内核驱动最早入口截击的 XDP / `AF_XDP`。

### 4.2 全旁路轮询模式：DPDK（Data Plane Development Kit）的性能与运维代价

DPDK 将物理网卡从内核接管，交给用户态进程直接读写硬件寄存器 [[13]](https://doc.dpdk.org/guides/prog_guide/)：

1. **VFIO 用户态接管硬件（Kernel Bypass）**：通过 `dpdk-devbind.py` 解绑内核驱动（如 `ice`），借助 `vfio-pci` 将网卡 PCIe BAR 与 DMA 描述符环 `mmap()` 映射进用户态地址空间 [[13]](https://doc.dpdk.org/guides/prog_guide/)。Mellanox/NVIDIA 网卡支持 Bifurcated 分叉驱动，可在不解绑内核驱动时共享硬件流表；而走标准 `vfio-pci` 的 Intel 网卡会直接从 `ip link` 列表中消失。
2. **PMD（Poll Mode Driver）零中断轮询**：关闭收发硬中断，将用户态工作线程（lcore）经 CPU 亲和性与内核 `isolcpus` 固定在独占物理核上，执行 `while (1) { rte_eth_rx_burst(...); }` 批量拉取 `32` 个包指针，消除中断切换、系统调用与调度抖动 [[13]](https://doc.dpdk.org/guides/prog_guide/)。
3. **大页内存（Hugepages）、无锁环与 SIMD 向量化**：以 `2 MiB` 或 `1 GiB` 大页预分配对象池（`rte_mempool`）降低 CPU TLB Miss，配合 `rte_ring` 无锁队列与 SIMD 批处理，在 CoNEXT 2018 同平台上单核丢弃可达 `43.5 Mpps`（多核线性扩展至 PCIe 瓶颈 `115 Mpps`）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。Google Maglev（NSDI 2016）凭借自研旁路批处理轮询引擎，用 `5` 个绑核收发线程配 `1` 个分发核即可跑满 `10 Gbps` 小包线速（实测逾 `12 Mpps`）[[16]](https://www.usenix.org/conference/nsdi16/technical-sessions/presentation/eisenbud)。

DPDK 的代价同样明确。其一，即使业务流量降至 `0 pps`，所有 PMD 独占核仍显示 `100%` CPU 空转（混合中断休眠模式又会削弱尾延迟确定性）。其二，网口交由 `vfio-pci` 后内核失去 `net_device`，`ip addr`、`ip route`、`ss`、`tcpdump`、`iptables` 与 FRR/BIRD 均无法直接作用于该网口；若需 TCP 支持，还须引入用户态协议栈（如 F-Stack / Seastar / VPP Host Stack）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

### 4.3 内核驱动快路径：XDP（eXpress Data Path）、`AF_XDP` 与 `io_uring` 零拷贝

Linux 4.8+ 引入并由 Høiland-Jørgensen 等人在 CoNEXT 2018 总结的 XDP（eXpress Data Path）选择另一条路径：不旁路内核，而是把 eBPF 程序挂载到驱动 NAPI `poll()` 收到 DMA 缓冲区的第一行代码处，此时尚未分配 `struct sk_buff` [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

![XDP 在分配 sk_buff 前截获报文，兼顾线速转发与内核控制面](assets/09-microburst-kernel-bypass/fig-06.svg)

驱动仅将刚落入 Page Pool 的报文起止指针包装成栈上结构 `struct xdp_buff`，调用 JIT 编译的 eBPF 函数，按返回值四路分流 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)：
- **`XDP_DROP`（原地丢弃）**：命中黑名单或畸形特征的 DDoS 包直接回收页槽位，不分配内核元数据。CoNEXT 2018 实测单核原生 `XDP_DROP` 达 `24.0 Mpps`（即 `24 Mpps`），Cloudflare 已将其用于全球边缘节点抵御数百 Mpps 洪水攻击（见 [NET-13](./13-edge-ddos-outages.md)）[[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。
- **`XDP_TX`（改头后原口发回）**：调用 `bpf_xdp_adjust_head()` 向前腾出空间，压入外层 IP-in-IP（或 GUE）隧道头指向一致性哈希选出的后端，直接写入当前网卡 `tx_ring`。Meta 开源四层负载均衡器 Katran 用 XDP 替代旧版 IPVS（CoNEXT 2018 实测单核 `5.2 Mpps`、6 核 `29.3 Mpps`，较单核 `1.2 Mpps` 的 IPVS 提升逾 4 倍），且无需独占物理核，可与后端业务混部共享空闲 CPU [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。
- **`XDP_REDIRECT` + `AF_XDP`（零拷贝直送用户态或另一网卡）**：可直接转发至另一物理网卡或 `veth` 容器口（Cilium eBPF Host Routing 的核心路径，见 [NET-15](./15-k8s-service-ebpf.md)），也可经 Linux 4.18+ 引入的 `AF_XDP`（`XSK`）将匹配流量零拷贝导入用户态注册的连续内存块 UMEM [[14]](https://docs.kernel.org/networking/af_xdp.html)。`AF_XDP` 靠四条无锁环形队列协作：用户态经 Fill Ring 提供空闲帧地址，驱动经 RX Ring 交付收包描述符；发包经 TX Ring 提交、Completion Ring 回收。启用 `XDP_ZEROCOPY` 驱动并配合 `XDP_USE_NEED_WAKEUP` 与 `SO_PREFER_BUSY_POLL` 后，单核用户态可达千万级包率 [[14]](https://docs.kernel.org/networking/af_xdp.html)。
- **`XDP_PASS`（交还标准内核协议栈）**：BGP（TCP `179`）、SSH（TCP `22`）、ARP/NDP 与 ICMP 等控制面报文返回 `XDP_PASS`，照常分配 `sk_buff` 进入标准 Linux TCP/IP 栈，完整保留内核路由与运维工具 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。

部署 XDP 时须用 `bpftool net show` 核验三种挂载模式的性能差异：
1. **Native / Driver XDP（`drv` 模式，生产必选）**：网卡驱动原生实现 `ndo_bpf`（`mlx5`、`ice`、`i40e`、`ixgbe`、`virtio_net` 均支持），早于 `sk_buff` 执行，单核可达 `24.0 Mpps`；
2. **Offloaded XDP（`hw` 模式）**：将 eBPF 字节码卸载至可编程 SmartNIC（如 Netronome Agilio）硬件执行，不占宿主机 CPU；
3. **Generic XDP（`skb` 兼容回退模式，严禁用于高压生产）**：驱动不支持原生 XDP 且命令未显式指定 `xdpdrv` 时，内核会回退到分配完 `sk_buff` 后再调用 eBPF，失去免分配优势。CoNEXT 2018 中测得的单核 `4.5 Mpps` 实为原生 XDP 更新计数后执行 `XDP_PASS` 交回 `iptables raw` 丢弃的对照值，并非 Generic XDP 基准 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443)。

将上述六种路径在单核处理 `64 B`（`64B`）最小帧时的典型包率与 `100G` 线速 `148.8 Mpps` 放在同一标尺下对比：

![单核 64B 包率差出数十倍，DPDK 与原生 XDP 跨过千万级门槛](assets/09-microburst-kernel-bypass/fig-07.svg)

若瓶颈不是千万级 `64 B` 小包，而是存储或视频网关以标准 TCP/UDP 发送数 `GiB/s` 大块载荷时 `copy_from_user()` 消耗大量 CPU，无需改写 DPDK 或 XDP。Linux 6.0+ 可直接使用 `io_uring` 零拷贝发送原语 `IORING_OP_SEND_ZC`（底层演进自 `MSG_ZEROCOPY`）[[17]](https://docs.kernel.org/networking/msg_zerocopy.html)。内核将用户态物理页固定（Pin Pages）并挂入 `skb_shinfo(skb)->frags[]` 交网卡 DMA 发送；待发送完成且不再被重传引用后，通过 CQE 二次通知（`IORING_CQE_F_NOTIF`）告知用户态复用内存。按内核 `MSG_ZEROCOPY` 文档，此类零拷贝在单次写入超过约 `10 KB` 时即可抵消页固定与通知开销，带来明确的 CPU 节省 [[17]](https://docs.kernel.org/networking/msg_zerocopy.html)。

## 第 5 章 · 生产误区：盲目调大缓冲制造 Bufferbloat，盲目上 DPDK 丢掉可观测性

面对微突发丢包或高包率压力，常见两类误判：一是以采购深缓冲或拉大队列压制丢包，二是未做定量评估就将业务网关重写为 DPDK。两者往往引发更棘手的次生故障。

### 5.1 三类主机数据面与两类交换缓冲的选型对比

将主机侧三条路线置于统一运维标尺下对比：

![云原生与四层网关优先选 XDP/AF_XDP，专有转发网元再上 DPDK](assets/09-microburst-kernel-bypass/fig-08.svg)

- **默认基线选「标准内核栈 + GRO/TSO + `tc fq`（EDT）」**：覆盖 `95%` 以上微服务 Pod、RPC、数据库与分布式存储节点。虽 `64B` 小包转发停在 `1.2–2.0 Mpps`，但开启 GRO/TSO 后单核足以跑满 `25G/100G` 大包吞吐，配合 `IORING_OP_SEND_ZC` 还可省去发送端拷贝；空闲时 CPU 占用近 `0%`，且 `ss`、`tcpdump`、`perf`、`SKB_DROP_REASON` 全量可用。
- **云原生快路径与边缘入口首选「Native XDP / `AF_XDP`」**：适用于任播 DDoS 清洗、L4 LB（如 Katran / Cilium Maglev 模式）、行情接入或自定义 UDP/QUIC 网关。原生驱动单核 `XDP_DROP` 达 `24.0 Mpps`、Katran 单核实测 `5.2 Mpps`（Linux 5.18+ XDP Multi-Buffer 支持巨型帧），无需独占核空转，低谷期 CPU 自动还给混部容器，并靠 `XDP_PASS` 保留内核 BGP 与 `netdev` [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[15]](https://engineering.fb.com/2018/05/22/open-source/open-sourcing-katran-a-scalable-network-load-balancer/)。
- **专有硬件级转发网元再上「DPDK 全轮询旁路」**：仅适用于公有云 VPC 虚拟路由器、电信级 5G UPF / NFV 网元、硬件防火墙，或确需单核数十 Mpps 极限包率（CoNEXT 2018 同平台单核 `43.5 Mpps`）与亚微秒抖动控制的场景。团队须具备专职数据面能力维护用户态控制面同步（如 Linux CP 插件同步路由至 VPP）、`dpdk-pdump` 抓包与独占核巡检，才值得承担 `isolcpus` `100%` 空转成本 [[12]](https://dl.acm.org/doi/10.1145/3281411.3281443) [[13]](https://doc.dpdk.org/guides/prog_guide/)。

交换机缓冲选型同样遵循「东西向浅缓冲 + ECN，南北向跨地域边界深缓冲」的分工：
- **机架 ToR 与 Clos Leaf/Spine 用浅缓冲商用芯片**：机房内部物理 RTT 仅 `50`–`200 μs`，浅缓冲（`32`–`165 MB`）配合浅阈值 ECN（如 `10 Gbps` 口 `65 包`，更高速率按 $`(C \times \text{RTT})/7`$ 设定）将排队水位控制在百微秒以内；
- **跨地域 DCI / 互联网边界路由器用深缓冲芯片（如 Jericho2 `8 GB` HBM）**：跨洋或跨省专线 RTT 高达 `30`–`150 ms`（见 [NET-10](./10-dci-backbone-srv6.md)），且公网客户端不支持 DCTCP，需毫秒级深缓冲承接长肥管道（Long Fat Network）的慢启动突发与降速汇聚。

### 5.2 三起典型反模式与故障复盘

#### 【示意】误区一：拿深缓冲或盲调队列掩盖 Incast，引发毫秒级队头膨胀（Bufferbloat）

现象：某混合业务机架同时部署离线批量备份与在线低时延键值查询（P99 目标 `< 2 ms`）。因备份偶尔触发 ToR 端口 `tx_discards`，网络团队将该机架换为深缓冲板卡（单队列超 `30 MiB`）并调满宿主机 `txqueuelen` 与 `rx_ring`，同时沿用默认 CUBIC 未开 ECN。改动后端口丢包降为 `0`，但在线键值查询 P99 延迟从 `1.1 ms` 升至 `26 ms`。

根因剖析：这是 Gettys 与 Nichols 指出的典型 Bufferbloat（缓冲膨胀） [[18]](https://queue.acm.org/detail.cfm?id=2071893)。未开 ECN 的 CUBIC 是丢包驱动算法，只要缓冲未满，离线备份大流就会逐个 RTT 撑大 `cwnd` 直至填满 `30 MiB` 缓冲。在 `10 Gbps` 下联口上，排空 `30 MiB` 队列需 $`30 \times 1048576 \times 8 / 10^{10} \approx \mathbf{25.2\text{ ms}}`$。在线查询的 `128 B` 小请求排在队尾，被迫等待 `25.2 ms`（队头阻塞，Head-of-Line Blocking）。

正解：恢复浅缓冲动态阈值，将离线备份划入低优先级差分队列（DSCP `CS1` 独立低权重调度），并对东西向全量启用 `DCTCP + ECN` 与宿主机 `tc fq` 步调。低丢包依赖在 `100 KiB` 浅水位提前降速，而非堆出数十兆静态排队 [[6]](https://dl.acm.org/doi/10.1145/1851182.1851192) [[18]](https://queue.acm.org/detail.cfm?id=2071893)。

#### 【示意】误区二：单边切 DCTCP 却遇对端 `tcp_ecn=0` 禁用 ECN 或中间盒洗白 ECN 位

现象：某推荐系统客户端集群为治理 Incast，统一将客户端内核改为 `net.ipv4.tcp_congestion_control=dctcp`，上线后 `200 ms` 尾延迟毛刺未降，重传率反而较 CUBIC 高出 `40%`。

根因剖析：在客户端执行 `ss -ti dst <分片服务端IP>` 检查活跃连接，输出仅见 `dctcp wscale:7,7 rto:204 ...` 而无 `ecn` 字样，排查发现两处断点：
1. Linux 内核中 `tcp_dctcp` 带 `TCP_CONG_NEEDS_ECN` 标志，即便主动端维持默认 `net.ipv4.tcp_ecn=2`（被动模式）[[19]](https://docs.kernel.org/networking/ip-sysctl.html) [[9]](https://docs.kernel.org/networking/dctcp.html)，仍会自动发出带 ECN 协商标志的 `SYN`。但分片服务端跑在传统拥塞控制且显式设了 `net.ipv4.tcp_ecn=0`，握手拒绝 ECN，导致客户端 DCTCP 退化回丢包恢复。
2. 跨安全区另一组节点虽双端均设 `tcp_ecn=1` 且握手协商出 `ecn`，但中间一台老旧旁路审计设备在重算 IP 校验和时将 `ToS` 低 2 位清零（ECN Bleaching，洗白了 `CE=11`）。结果交换机 `ecn_marked_packets` 持续上升，接收端 `nstat -az | grep TcpExtTCPECNRecv` 恒为 `0`，发送端未降速直至触发尾丢包。

正解：启用 DCTCP 须作为端到端变更执行。客户端与服务端统一启用 `dctcp` 且确保 `net.ipv4.tcp_ecn` 不为 `0`（推荐双端设为 `1` 以覆盖非 DCTCP 连接，`tcp_ecn_fallback` 默认即为 `1`）。上线后用 `ss -ti` 核验活跃连接同时出现 `dctcp` 与 `ecn`，并在双端用 `tcpdump -ni eth0 -vvv 'tcp'` 抽检 IP 头显示 `[tos 0x2,ECT(0)]` 及拥塞时的 `[tos 0x3,CE]` [[8]](https://datatracker.ietf.org/doc/html/rfc8257) [[9]](https://docs.kernel.org/networking/dctcp.html)。

#### 【公开事故】误区三：Cloudflare `AF_XDP` 叠加多队列 `veth` 触发 `veth_poll()` NAPI 竞态致载荷损坏（`2023-01`）

现象：`2023` 年 `1` 月，Cloudflare 披露其运行在全球边缘的 DDoS 防护进程 `flowtrackd` 偶发崩溃，报错为 `panic: Invalid TCP packet: Truncated` [[20]](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)。反常之处在于，同一份 UMEM 报文缓冲在单条协程内首轮解析完全合法、中间没有任何写操作，次轮解析却呈现截断损坏。

根因剖析：`flowtrackd` 将 `AF_XDP` 套接字（XSK）绑定到跨网络命名空间的多队列 `veth` 接口，依赖单生产者/单消费者环形队列与内核 NAPI 互斥保证（同一 `napi_struct` 不会在双核并发运行） [[14]](https://docs.kernel.org/networking/af_xdp.html) [[20]](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)。工程师利用 `ftrace`、向已消费 RX 槽位写入 `0xdeadbeefdeadbeef` 投毒以及在 `xsk_flush()` 上挂 `kprobe`，实锤两个 CPU 核同时操作了同一条 AF_XDP RX 环。追溯内核源码发现，`veth_poll()` 在 `veth_xdp_rcv()` 收包之后先调用了 `napi_complete_done()` 解除 NAPI 独占并可能重新调度，之后才调用 `veth_xdp_flush()` 与 `xdp_do_flush()`；另一核因此抢在 flush 完成前重入 `veth_poll()`，将尚未写完或陈旧的描述符同步暴露给用户态 [[20]](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)。

正解：Cloudflare 向上游内核提交并合入补丁（`veth: Fix race with AF_XDP exposing old or uninitialized descriptors`），把所有 flush 操作前移至 `napi_complete_done()` 之前，守住 NAPI 单核顺序语义 [[20]](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)。生产环境在高速数据面将 `AF_XDP` 接在虚拟口或新型网卡驱动上时，必须对零拷贝环做高并发压测并跟踪上游内核修复。

## 第 6 章 · Runbook：微突发丢包、Incast 尾延迟与高速数据面排障清单

当线上出现「分钟级平均带宽偏低（`< 30%`），但业务偶发 `200 ms` 尾延迟毛刺、TCP 重传上升或百万级小包丢弃」时，按三路定界决策树（每次间隔 `5 s` 采差值，不看静态均值）逐项排查：

![尾延迟毛刺与丢包按交换机水位、ECN 闭环与主机包率三路定界](assets/09-microburst-kernel-bypass/fig-09.svg)

- [ ] **1. 排除分钟级均值假象，直接核查交换机出向丢包计数**：登录疑似瓶颈的 ToR/Leaf 交换机，间隔 `5 s` 对比目标服务器下联口出向丢包增量（SONiC `show queue counters <iface>`、EOS `show interfaces <iface> counters discards` 或 SNMP `ifOutDiscards` / `tx_discards`）。判据：若 `tx_discards` / `uc_drop_packets` 增量 `> 0` 且物理层 `FCS/CRC` 为 `0`，排除出向 ACL/QoS 限速、MTU 越限丢弃与单成员链路持续拥塞后，即可定界为出向队列微突发溢出。
- [ ] **2. 读取交换机片上 MMU 峰值水位（BST）与动态阈值档位**：在交换机执行 `show buffer-pool watermark` / Broadcom BST 峰值查询，对比出向队列峰值字节数与共享池动态阈值系数 $`\alpha`$。判据：若单口峰值频繁触及 `1`–`2 MiB` 上限触发尾丢包，核查是否被误配在低档位（如 $`\alpha = 1/8`$），按规范恢复至合理档位（如 $`\alpha = 1`$ 或 `2`）并转入第 3–6 步治本。
- [ ] **3. 开启硬件丢包镜像（MoD）或 INT 锁定同步扇入源**：对持续尾丢包的 ToR 端口临时挂载 Mirror-on-Drop（MoD）将丢弃包前 `128 B` 镜像至采集机抓包；支持 INT 的网络则直接查遥测队列高延迟跳点。判据：统计同毫秒内被丢弃报文的源 IP，若数十个存储/缓存/计算分片指向同一聚合 IP，即锁定 TCP Incast（可用 `python3 tools/arith.py burst <F> <in_G> <out_G> <us>` 复核）。
- [ ] **4. 核对主机侧 TCP `RTO_MIN` 放大现场与东西向路由兜底**：在慢请求发送端执行 `ss -ti dst <聚合端IP>` 与 `nstat -az | grep -E 'TcpRetransSegs|TCPLostRetransmit|TCPSynRetrans'`。判据：若观察到 `retrans` 伴随 `rto:204`（约 `200 ms`）且超时毛刺落在 `200 ms` 整数倍，除开启 ECN/DCTCP 外，可对机房内子网路由按需下调 `ip route change <机房CIDR> ... rto_min 5ms`。
- [ ] **5. 验收双端 ECN 与 DCTCP 握手生效状态**：在收发双端核查 `sysctl net.ipv4.tcp_congestion_control net.ipv4.tcp_ecn`，并用 `ss -ti` 检查长连接属性。判据：严禁任一端停在 `tcp_ecn=0`（纯 `dctcp` 在默认 `2` 下也会凭 `TCP_CONG_NEEDS_ECN` 协商，但统一设 `1` 可覆盖非 DCTCP 连接），且 `ss -ti` 必须同时输出 `dctcp` 与 `ecn`。
- [ ] **6. 对齐交换机 ECN 浅队列阈值 $`K`$ 与主机 CE 收包计数器**：对比交换机 `ecn_marked_packets`（`Cepkts`）增量与接收端 `nstat -az | grep -E 'TcpExtTCPECNRecv|IpExtInCEPkts'` 增量，必要时跑 `tcpdump -ni eth0 -vvv -c 50 'tcp'` 核验 IP 头低 2 位。判据：`10 Gbps` 口经验阈值约 `65 包`（`100 KB`），`100 Gbps` 口按 $`(C \times \text{RTT})/7`$ 上调（`100 μs` RTT 下理论下限约 `119 包` / `179 KB`）；若交换机标记增长而接收端 `IpExtInCEPkts == 0`，说明中间设备洗白了 `ToS` 低 2 位。
- [ ] **7. 启用宿主机 `tc fq` 与 EDT 步调拆散 `64 KiB` TSO 突发**：在微突发发送端执行 `tc -s qdisc show dev eth0` 与 `ss -ti` 查 `pacing_rate`。判据：高速物理网口须挂载 `fq`（支持 EDT 时间轮步调，`throttled` 正常递增），避免 `pfifo_fast` 下 `64 KiB` TSO 大包以线速背靠背发往浅缓冲 ToR。
- [ ] **8. 核查单机百万包率软中断瓶颈与 `sk_buff` 分配热点**：小包场景带宽未满却丢包时，跑 `sar -n DEV 1 3` 看 `rxpck/s`、`mpstat -P ALL 1 3` 看单核 `%soft`，再用 `perf top -C <高负载核>` 采热点。判据：若单核 pps 卡在 `1.2`–`2.0 Mpps`、`%soft` 达 `100%` 且热点集中在 `__alloc_skb`、`kmem_cache_alloc`、`nf_hook_slow`，说明已达内核栈包率上限，需评估 `NOTRACK` 或原生 XDP。
- [ ] **9. 审计 XDP 程序挂载模式（防误落入 `skb` 兼容慢路径）**：在 XDP 节点跑 `bpftool net show dev eth0`（或 `ip link show dev eth0`）与 `ethtool -S eth0 | grep xdp`。判据：生产环境必须为 `xdp` / `drv`（原生驱动模式，单核 `XDP_DROP` 可达 `24.0 Mpps`）或 `hw`；若见 `xdpgeneric` / `skb`，说明报文已分配 `sk_buff`，需升级驱动或显式指定 `xdpdrv` 重挂。
- [ ] **10. 排查 `AF_XDP` 零拷贝队列分流与 UMEM 环饥饿**：对 `AF_XDP` 网关执行 `ethtool -n eth0` 检查 `ntuple` 规则与 `ethtool -S eth0 | grep -E 'xsk|rx_xdp_redirect'`。判据：业务流须经 RSS 或 `ethtool -N` 隔离至专属硬件队列并开 `XDP_ZEROCOPY`；零拷贝收包丢弃时重点检查用户态是否及时补充 Fill Ring 空闲帧。
- [ ] **11. 巡检 DPDK 专有节点的物理核隔离与大页内存水位**：核查 `/proc/cmdline`、`/proc/meminfo | grep HugePages` 与 `ps -eLo psr,comm,pcpu | awk '$1 >= 4'`，确认无杂散线程混入轮询核。判据：所有 PMD 核须配齐 `isolcpus`、`nohz_full` 与 `rcu_nocbs`，核上无守护进程与硬中断，`HugePages_Free` 充足且无跨 NUMA 借用。
- [ ] **12. 大块传输 CPU 访存饱和时评估 `io_uring` 发送零拷贝**：单流高吞吐节点若 `perf top` 显示 `copy_user_enhanced_fast_string` / `_copy_from_iter` 占比高，查 `uname -r >= 6.0` 与 `ethtool -k eth0 | grep scatter-gather`。判据：`scatter-gather: on` 与硬件校验和开启后，优先在应用层接入 `IORING_OP_SEND_ZC`（或 `MSG_ZEROCOPY`）消除拷贝，不必改造整套 DPDK 用户态 TCP 栈。

## 延伸阅读

- [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：重传定时器 `RTO` 计算、快速重传/SACK/TLP 机制，以及丢包型 CUBIC 与模型驱动型 BBR 的窗口控制对比。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：标准内核路径中 `rx_ring`、NAPI `netdev_budget`、`struct sk_buff` 布局、GRO/TSO `44×MSS` 卸载与 `SKB_DROP_REASON` 排障流程。
- [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：如何用原生 `XDP_DROP` 与 eBPF SYN Cookie 在公网边缘节点单机抗住数千万 pps 攻击。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：Cilium 如何结合 XDP、`XDP_REDIRECT`、Maglev 一致性哈希与 EDT Bandwidth Manager 构建云原生服务转发面。
- [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：当 RDMA 网卡绕过操作系统内核在硬件终止传输层时，浅缓冲交换机上的 ECN（DCQCN）与优先级流控（PFC）水线如何协同防丢包与防死锁。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：Appenzeller 缓冲公式、Incast `burst` 队列积压公式、M/M/1 驻留公式的汇总与 `tools/arith.py` 复算手册。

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

[20] Bastien Dhiver & Shawn Bohrer. A debugging story: corrupt packets in AF_XDP; a kernel bug or user error? Cloudflare Blog (2023) [https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)

---

上一篇：[NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md) · [目录](./README.md) · 下一篇：[NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md)


