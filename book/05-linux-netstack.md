# NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列

> 物理网线与交换机端口零误码时，单机网络吞吐下降与尾延迟尖刺多源于宿主机内核的五道队列与状态环节：网卡 DMA 描述符环（`256`–`4096` 帧）、`NET_RX_SOFTIRQ` 软中断轮询预算（`300` 包 / `2 jiffies`，`HZ=1000` 时为 `2000 μs`）、`nf_conntrack` 全局连接跟踪哈希表（每条约 `320 B`）、监听套接字半连接与全连接双队列（`somaxconn=4096`），以及发包侧 Qdisc 与字节队列限制（BQL）。不核查分层丢包计数器就套用旧 `sysctl` 模板，往往只是把瓶颈转移到下一环节甚至引入新故障。
>
> 本篇沿 Linux 6.x 单机收发包路径，拆解硬中断与 DMA 环形队列、NAPI 软中断、GRO/TSO 分段卸载、`sk_buff` 内存结构、Netfilter 五钩子与 `conntrack`、Socket 双队列及 `SKB_DROP_REASON` 追踪，不展开 XDP/DPDK 内核旁路与容器多命名空间 CNI 转发细节。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **单机丢包要按五道队列逐层核对增量计数，不要凭直觉修改内核参数**。收包侧依次经过网卡 `rx_ring`（溢出计入 `ethtool -S` 的 `rx_missed_errors`）、软中断 backlog 与 NAPI 轮询（超限与预算耗尽分别计入 `/proc/net/softnet_stat` 第 2 列 `dropped` 与第 3 列 `time_squeeze` [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)）、`nf_conntrack` 状态表（满表计入 `conntrack -S` 的 `drop` 并输出 `table full, dropping packet` [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)），最后进入 Socket 全连接队列或接收缓冲（溢出计入 `TcpExtListenOverflows` [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/) 或 `TcpExtRcvPruned`）。发包侧则经 Qdisc 与 BQL 进入 `tx_ring`。
- **多核收包先做硬件 RSS 绑核，盲目调大 Ring Buffer 会破坏缓存局部性并增加排队时延**。25G/100G 网卡借助硬件 Toeplitz 五元组哈希与 MSI-X 独立中断把流量均摊到多个 `rx_ring` [[1]](https://docs.kernel.org/networking/scaling.html)。若未排查单流偏斜或中断集中，直接将 `rx_ring` 从 `512` 拉满到 `4096` 帧，会挤占 CPU L3 Cache（DDIO）并引入数毫秒主机侧缓冲膨胀。
- **在 25 Gbps / 100 Gbps 节点上，TSO 与 GRO 聚包是压低软中断 CPU 占用的关键**。标准 `1500 B` MTU 下，`100 Gbps` 线速对应的协议栈遍历包率高达 `8127.4 kpps`。开启 TSO/GSO 与 GRO 将 `44×MSS`（`64,240 B` 载荷）合并为单个超级 `sk_buff` 后，穿栈包率降至 `184.7 kpps`，开销下降 `97.7%` [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。除非有明确诊断依据，否则不应在万兆以上生产网卡关闭 GRO。
- **高并发无状态入口首选 `raw` 表 `NOTRACK` 旁路，有状态 `conntrack` 节点须将桶比控制在 `≤ 4`**。按利特尔法则，每秒 `50,000` 条新建短连接、默认驻留 `120 s` 会产生 `6,000,000` 条并发状态，每条约 `320 B`，共占约 `1,831.1 MiB` 不可交换 Slab 内存。默认 `262,144` 上限仅能撑 `5.24 秒`；若只扩 `nf_conntrack_max` 不扩 `buckets`，哈希桶会退化为长链表，拉高软中断遍历耗时与哈希重查，并在 Linux 5.15+ 因链长超限拒插丢包 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。
- **Accept 全连接队列上限取 `min(listen backlog, somaxconn)`，Linux 5.17+ 可用 `SKB_DROP_REASON` 直接定位内核丢包位置**。Linux 5.4 将默认 `net.core.somaxconn` 从 `128` 提升至 `4096` [[12]](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)，但应用层 `listen()` 传参偏小或 JVM GC 停顿数百毫秒仍会写满队列。面对无明显计数器的隐蔽丢包，挂载 `skb:kfree_skb` 追踪点读取 `SKB_DROP_REASON` 枚举即可定位丢包函数与原因码 [[15]](https://github.com/torvalds/linux/commit/c504e5c2f964)。

本文按四个网络运维维度剖析 Linux 单机收发路径。连通与寻址覆盖 Netfilter 五钩子、反向路径过滤（`rp_filter`）与临时端口池选配；容量与排队核算 DMA 描述符环、NAPI 轮询配额、`nf_conntrack` 内存水位、Socket 双队列与 BQL 在途字节上限；故障域与收敛评估单核软中断满载、状态表溢出或错误 `sysctl` 对同机业务容器的影响；可观测与防护建立从 `ethtool -S`、`softnet_stat`、`conntrack -S`、`ss -lnt` 到 `perf trace -e skb:kfree_skb` 的逐层定界方法。

![单机收发包经过五道队列关卡，任一满溢都会静默丢包](assets/05-linux-netstack/fig-01.svg)

| 章节 | 回答的线上问题 | 核心内核机制与参数 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · DMA、多队列与 NAPI | 网卡 `rx_missed_errors` 与单核 `%si` 升到 100% 怎么拆解？ | `rx_ring`、RSS/RPS/RFS、NAPI `netdev_budget` | `ethtool -g/-S`、`/proc/net/softnet_stat` |
| 第 2 章 · `sk_buff` 与分段卸载 | 为什么小包占满 `tcp_rmem`？误关 GRO 为何直接拖垮 100G 节点？ | `sk_buff`、`truesize`、TSO / GSO / GRO | `ethtool -k`、`ss -tm`、`sar -n DEV` |
| 第 3 章 · Netfilter 与 `conntrack` | `nf_conntrack: table full` 怎么算容量、扩哈希桶或无损旁路？ | 五钩子优先级、利特尔法则、桶比、`NOTRACK` | `conntrack -S`、`nft list ruleset` |
| 第 4 章 · Socket 双队列与发包栈 | 应用偶发建连超时 1 s、发包排队抖动如何定位？ | SYN/Accept 队列、`somaxconn`、`fq_codel`、BQL | `ss -lnt`、`nstat -az`、`tc -s qdisc` |
| 第 5–6 章 · 丢包追踪与 Runbook | 计数器不涨但包没了怎么抓？哪些网传 `sysctl` 绝对不能抄？ | `SKB_DROP_REASON`、端口池、13 项排障清单 | `perf trace -e skb:kfree_skb`、`dropwatch` |

## 第 1 章 · 网卡 DMA、多队列分流与 NAPI 轮询决定了单机收包上限

数据包抵达服务器物理网口（见 [NET-01](./01-l2-l3-mtu.md)）后，如果每收一帧都触发 CPU 硬中断并做上下文切换，在 `10 Gbps` 最小帧线速（`14.88 Mpps`）下每 `67.2 ns` 就会来一次中断，单核连保存寄存器现场的时间都不够。现代 Linux 内核依靠环形 DMA 队列、硬件多队列 RSS 与 NAPI 中断转轮询三层协同，才能在通用多核 CPU 上跑通 25G/100G 数据面 [[1]](https://docs.kernel.org/networking/scaling.html) [[2]](https://docs.kernel.org/networking/napi.html)。

### 1.1 DMA 描述符环（Ring Buffer）、中断合并与 `rx_missed_errors`

网卡驱动初始化（`ndo_open`）时，会在主机物理内存中为每个收发队列分配连续的环形描述符数组，即接收环（`rx_ring`）与发送环（`tx_ring`）。常见容量为 `256` 到 `4096` 帧，部分 100G 网卡支持 `8192` 帧 [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。驱动预先分配一批空 `sk_buff` 或页片段（Page Pool），将其物理总线地址写入 `rx_ring` 描述符并经 PCIe 告知网卡硬件：

1. **无 CPU 介入的 DMA 落盘**：网口 PHY/MAC 收到合法以太网帧并通过 FCS 校验后，网卡 DMA 引擎沿 `rx_ring` 下一个空闲描述符将报文写入主存。在现代 Xeon / EPYC 处理器上，DDIO（Direct Cache Access）可直接将报文写入对应 NUMA 节点的 L3 Cache，免去主存访问延迟。
2. **中断合并（Interrupt Coalescing）**：为避免每帧都触发中断，网卡支持按时间窗口（`rx-usecs`，如 `15–50 μs`）或攒够帧数（`rx-frames`，如 `32–64` 帧）再发一次 MSI-X 硬中断。不少驱动还提供自适应调节（`adaptive-rx`），低吞吐时压低延迟、高吞吐时降低中断率 [[6]](https://blog.cloudflare.com/how-to-achieve-low-latency) [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。
3. **满环漏包现场**：当内核软中断消费 `rx_ring` 慢于网卡写入速度时（如某核被关中断临界区阻塞，或单流突发占满单核），`rx_ring` 空闲槽位耗尽，后续帧在网卡板载片上 FIFO 溢出丢弃。该类丢包计入硬件寄存器 `rx_missed_errors`；在 Mellanox `mlx5` 中对应 `rx_out_of_buffer`，在 Intel `ixgbe`/`i40e` 中对应 `rx_missed_errors` 或 `rx_no_dma_resources` [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。

线上核查环深度与网卡板载漏包只需两条 `ethtool` 命令：

```bash
$ ethtool -g eth0
Ring parameters for eth0:
Pre-set maximums:
RX:             4096
TX:             4096
Current hardware settings:
RX:             1024
TX:             1024

$ ethtool -S eth0 | grep -E 'missed|over|drop|out_of_buffer|no_dma'
     rx_missed_errors: 14829
     rx_out_of_buffer: 14829
     rx_crc_errors: 0
```

看到 `rx_missed_errors > 0` 而 `rx_crc_errors == 0` 时，通常不是光纤或交换机误码，而是主机侧消费不及或 PCIe 背压导致板载 FIFO 溢出。不要直接执行 `ethtool -G eth0 rx 4096`。按 `1500 B` 帧计算，`4096` 槽位在 `10 Gbps` 线速下可缓存约 `4.9 ms` 数据，但每槽预分配的 `2 KiB`–`4 KiB` 页块会让单队列工作集膨胀至 `8–16 MiB`。16 个队列叠加即达 `128–256 MiB`，会挤占 CPU L3 Cache（DDIO）迫使 DMA 退回 DRAM 并抬高尾延迟。遇到 `rx_missed_errors` 应先查多队列分流是否偏斜，确属微突发吸收不足再按 `1024 → 2048 → 4096` 阶梯上调。

### 1.2 硬件 RSS 多队列绑核与软件 RPS / RFS / XPS 补位

单核处理协议栈的能力存在上限，视规则复杂度约为 `0.5–1.5 Mpps`。要把 25G/100G 流量摊平到多颗 CPU 核心，内核提供了硬件分流（RSS）与软件分流（RPS/RFS）两套机制 [[1]](https://docs.kernel.org/networking/scaling.html)：

- **RSS（Receive Side Scaling，硬件接收端扩展）**：25G / 100G 多队列网卡内置 Toeplitz 哈希引擎，对 IPv4/IPv6 包提取四元组 `{SrcIP, DstIP, SrcPort, DstPort}`（或五元组）计算 32 位哈希，查间接映射表（Indirection Table）决定送入 `#0` 到 `#1..N` 中的某条 `rx_ring`。每条 `rx_ring` 拥有独立 MSI-X 中断号，通过 `/proc/irq/<IRQ>/smp_affinity_list` 静态绑定到网卡所属 PCIe NUMA 节点的独立物理核，同时关闭默认乱跳的 `irqbalance` 或切为队列感知模式。同一 TCP 流始终落入同一队列与同一核，既无锁竞争又不乱序 [[1]](https://docs.kernel.org/networking/scaling.html)。
- **RPS（Receive Packet Steering，软件接收包引导）**：当老旧虚拟网卡硬件队列数少于核数，或 GRE / IP-in-IP 隧道导致网卡只能按外层固定 IP 哈希把全部流量灌入 `rx_ring #0` 时，可配置 `/sys/class/net/eth0/queues/rx-0/rps_cpus`。处理 `rx_ring #0` 的 CPU 在软中断早期剥离隧道计算内层五元组哈希，将 `sk_buff` 挂入目标 CPU 的接收积压队列 `input_pkt_queue`（上限由 `net.core.netdev_max_backlog` 控制，默认 `1000`），再发核间中断（IPI）唤醒目标核消费 [[1]](https://docs.kernel.org/networking/scaling.html)。
- **RFS（Receive Flow Steering）与 aRFS**：普通 RSS/RPS 只保证同一条流固定落在例如 `CPU2`；若消费该 Socket 的用户态线程被调度到 `CPU9`，就会产生跨核读写缓存行损耗。RFS 记录每条流最近调用 `recvmsg()` 的应用核，动态将后续软中断导向该核；支持 `ntuple` 流表的网卡还可开启硬件加速版 aRFS，直接改写网卡流导向规则把包 DMA 到应用核对应的 `rx_ring` [[1]](https://docs.kernel.org/networking/scaling.html)。
- **XPS（Transmit Packet Steering，发送端队列绑定）**：与收包对称，发包路径通过 `/sys/class/net/eth0/queues/tx-<i>/xps_cpus` 将每颗 CPU 映射到专属 `tx_ring`，消除多核争抢同一发送队列锁与缓存行失效 [[1]](https://docs.kernel.org/networking/scaling.html)。

![RSS 用硬件哈希分流多队列，NAPI 轮询压低硬中断风暴](assets/05-linux-netstack/fig-02.svg)

在硬件队列充足（如 16 队列配 16 核）且网卡已支持 VXLAN/GENEVE 内层哈希的物理节点上，不要再开启全核 RPS。多余的 RPS 会平白增加一次跨核入队与 IPI 延迟，突发超过默认 `1000` 的 `netdev_max_backlog` 还会引发额外的软件丢包 [[1]](https://docs.kernel.org/networking/scaling.html)。

### 1.3 NAPI 轮询预算与 `/proc/net/softnet_stat` 逐列排障

Linux 自 2.6 内核引入 NAPI（New API）抑制高包率硬中断风暴。其核心流程是：有包到达时触发一次硬中断唤醒，随即关闭该队列硬中断改为软中断批量轮询，收完后再重开硬中断 [[2]](https://docs.kernel.org/networking/napi.html)：

1. 网卡 `rx_ring #0` 收到首批包触发 MSI-X 硬中断。CPU0 执行精简硬中断处理函数：调用 `napi_schedule()` 将队列的 `napi_struct` 挂入本核 `softnet_data->poll_list`，置位 `NET_RX_SOFTIRQ` 并屏蔽该队列硬件中断，全程耗时不足 `1 μs`。
2. 硬中断退出时（或由内核线程 `ksoftirqd/0` 接手），CPU0 执行 `net_rx_action()` 软中断循环，依次调用链表上各队列注册的驱动 `poll()` 方法，批量从 `rx_ring` 摘取报文送上协议栈 [[2]](https://docs.kernel.org/networking/napi.html)。
3. 为防止网络洪峰饿死同核的用户态进程，内核给 NAPI 设了双重配额 [[2]](https://docs.kernel.org/networking/napi.html)：
   - **单队列单次 `poll` 权重（`weight`）**：驱动硬编码上限通常为 `64` 包（`NAPI_POLL_WEIGHT = 64`），防止单张高速网卡饿死同核其他队列。若某次 `poll()` 实收包数少于 `64`，说明 `rx_ring` 已清空，驱动调用 `napi_complete_done()` 移出轮询链表并重开硬中断。
   - **单轮 `NET_RX_SOFTIRQ` 总预算**：受 `net.core.netdev_budget`（默认 `300` 包）与 `net.core.netdev_budget_usecs` 共同约束（默认 `2 * USEC_PER_SEC / HZ`，`HZ=1000` 时为 `2000 μs`，`HZ=250` 时为 `8000 μs`）。单轮循环一旦收满 `300` 包或耗时触达上限，`net_rx_action()` 立即退出并将剩余队列留给下一轮调度，同时将本核 `time_squeeze` 加 1；累计超时过多则唤醒 `ksoftirqd/<cpu>` 与普通进程公平竞争时间片 [[2]](https://docs.kernel.org/networking/napi.html) [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。

排查软中断瓶颈的常用数据源是 `/proc/net/softnet_stat`（对应内核 `net/core/net-procfs.c` 的 `softnet_seq_show()`），每行按序对应 `CPU0`、`CPU1`……的 32 位十六进制无符号累计值 [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)：

```bash
$ awk '{printf "CPU%-2d processed=%-12d dropped=%-8d squeeze=%-8d rps=%-10d\n", NR-1, strtonum("0x"$1), strtonum("0x"$2), strtonum("0x"$3), strtonum("0x"$10)}' /proc/net/softnet_stat
CPU0  processed=2849102341   dropped=0        squeeze=418920   rps=0
CPU1  processed=39102488     dropped=12054    squeeze=18       rps=38910220
CPU2  processed=41209331     dropped=0        squeeze=12       rps=0
```

对照内核列定义可快速定界 [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。第 1 列 `processed` 为该核累计处理帧数，对比各核差值能识别单流热点或绑核错配。第 2 列 `dropped` 统计因超过 `net.core.netdev_max_backlog`（默认 `1000`）而在入队阶段被丢弃的包，开启 RPS 或本机 Loopback 高并发通信时最易上涨，可将 `netdev_max_backlog` 调至 `16384`。第 3 列 `time_squeeze` 持续快涨说明默认 `300` 包或 `netdev_budget_usecs` 预算频繁截断轮询；若同时引发网卡 `rx_missed_errors`，可按当前 `HZ` 基准（`HZ=1000` 默认 `2000 μs`，`HZ=250` 默认 `8000 μs`）将 `net.core.netdev_budget` 上调至 `600` 并适度放宽 `netdev_budget_usecs`。第 10 列 `received_rps` 记录该核被跨核 IPI 唤醒的次数。

![三组内核计数器精准区分网卡漏包与软中断饥饿](assets/05-linux-netstack/fig-03.svg)

## 第 2 章 · `sk_buff` 内存布局与分段聚包卸载把高速包率压低 97.7%

数据包脱离网卡驱动进入通用协议栈后，全程封装在核心元数据容器 `struct sk_buff`（Socket Buffer，简称 SKB）中 [[3]](https://docs.kernel.org/networking/skbuff.html)。理解 `sk_buff` 的四指针游标、`truesize` 缓冲区折算口径与 TSO/GSO/GRO 分段卸载算术，才能解释为何小包会迅速占满数 MiB 接收窗口，以及为何关闭网卡卸载会让 100G 节点软中断满载。

### 2.1 `struct sk_buff` 零拷贝游标、分页片段与 `truesize` 内存放大

如果协议栈每跨一层（TCP、IP、Ethernet）都要 `kmalloc()` 新内存并 `memcpy()` 整包载荷，CPU 内存带宽很快会被拷贝占满。Linux `sk_buff` 将控制结构头（约 `232–256 B`，分配自 `skbuff_head_cache` Slab）与线性数据区、非线性分页区解耦，用四个游标指针实现协议头零拷贝推拉 [[3]](https://docs.kernel.org/networking/skbuff.html)：

- **四指针游标（`head` / `data` / `tail` / `end`）**：`head` 与 `end` 标定整块线性数据区的物理边界，`data` 与 `tail` 标定当前有效报文范围。发包时内核在头部预留 `headroom`（如 `MAX_TCP_HEADER`，覆盖 TCP、IP、VXLAN 与二层头），向下逐层封装只需调用 `skb_push()` 将 `data` 前移填入外层头；收包向上剥离只需调用 `skb_pull()` 将 `data` 后移，全程无载荷拷贝 [[3]](https://docs.kernel.org/networking/skbuff.html)。
- **`skb_shared_info` 与非线性分页片段（Scatter-Gather I/O）**：线性区 `end` 末尾紧邻 `struct skb_shared_info`，包含 `nr_frags` 个物理页片段描述符 `skb_frag_t`（上限 `MAX_SKB_FRAGS = 17`）与 `frag_list` 链表指针 [[3]](https://docs.kernel.org/networking/skbuff.html)。应用调用 `sendfile()` 或大块 `write()` 时，内核无需把文件页拼进连续内存，直接将 Page Cache 物理页引用挂入 `frags[]`，由支持分散-聚集 DMA（`NETIF_F_SG`）的网卡按顺序读取发包。
- **`skb->truesize` 内存放大陷阱**：Socket 接收缓冲区（`sk_rmem_alloc` 对照 `tcp_rmem` 上限）扣减配额时不按有效载荷 `skb->len`，而按该包实际占用的内核总内存 `skb->truesize` 计费（含 `struct sk_buff` 控制头、`skb_shared_info` 与预分配页块对齐体积）。若对端高频发送仅含 `64 B` 载荷的微小 TCP 段，而网卡驱动为每帧分配 `2,048 B` 或 `4,096 B` 页片段，`len / truesize` 会降至 `1.5%–3%`。此时 `6 MiB` 的 `tcp_rmem` 上限按页片计仅装入约 `96 KiB` 或 `192 KiB` 真实业务数据即判满，进而触发高开销的内存合并（`tcp_collapse`）甚至丢弃新包（`TcpExtRcvPruned` / `TcpExtPruneCalled` 上涨，见 [NET-03](./03-tcp-congestion.md)）。

### 2.2 TSO / GSO / GRO 分段聚包卸载：跨越 100 Gbps 的包率算术

在协议栈软件路径中，CPU 开销主要与每秒穿栈的 `sk_buff` 个数（pps）成正比，因为查路由 FIB、过 Netfilter 规则与加 Socket 锁均按包执行 [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。标准 `1500 B` 以太网 MTU 下，关闭与开启卸载的包率差距如下：

- **关闭卸载（逐帧穿栈）**：单个满载帧在线路上的物理占用为 `1538 B`（含 `1500 B` IP 包、`14 B` 以太网头、`4 B` FCS、`8 B` 前导码/帧起始符与 `12 B` IFG，见 [NET-01](./01-l2-l3-mtu.md)），即每帧占 $`1538 \times 8 = 12,304\text{ bits}`$，承载 `1460 B` TCP 载荷（`1×MSS`）。
  - `10 Gbps` 线速下：每秒处理 $`10 \times 10^9 / 12,304 \approx \mathbf{812.7\text{ kpps}}`$；
  - `25 Gbps` 线速下：升至 `2031.9 kpps`；
  - `100 Gbps` 线速下：达 `8127.4 kpps`，每 `123 ns` 就需完整穿越一遍 TCP/IP 与 Netfilter 栈。
- **开启 TSO / GSO / GRO（`44×MSS` 超级包穿栈）**：Linux TCP 栈构造或合并单个约 `64 KiB` 的超级报文，扣除 `40 B`（或含时间戳 `52 B`）TCP/IP 头后装入 `44×MSS`（`44 × 1460 B = 64,240 B` 载荷）[[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。原本 44 趟协议栈遍历合并为 1 个 `sk_buff`，穿栈包率除以 `44`，降幅达 $`1 - 1/44 = \mathbf{97.7\%}`$：
  - **`10 Gbps`** 线速下仅需 `18.5 kpps`；
  - **`25 Gbps`** 线速下仅需 `46.2 kpps`；
  - **`100 Gbps`** 线速下仅需 `184.7 kpps`，单颗现代 CPU 核心即可跑满单流 100G。

![TSO 与 GRO 聚包把协议栈遍历包率压低 97.7%](assets/05-linux-netstack/fig-04.svg)

这组卸载特性在收发两侧分工明确（通过 `ethtool -k eth0` 查看）[[4]](https://docs.kernel.org/networking/segmentation-offloads.html)：

1. **TSO（TCP Segmentation Offload，`tx-tcp-segmentation`）**：发包时 TCP 层下发 `64,240 B` 载荷的超级 `sk_buff`，原样穿过 IP、Netfilter 与 Qdisc 直达网卡 DMA。随后网卡硬件按 `1460 B` MSS 自动切分为 44 个以太网帧，逐帧递增 IP ID、TCP 序列号并重算硬件校验和（需开启 `tx-checksumming`）。
2. **GSO（Generic Segmentation Offload，`generic-segmentation-offload`）**：纯软件推迟切包兜底。若底层虚拟设备（如容器 `veth` 或特定 UDP/隧道协议）不支持硬件 TSO，超级包仍免切分穿过上层协议栈，推迟到进入网卡驱动 `ndo_start_xmit` 前再由软件切分，同样省去 43 次路由与防火墙遍历。Linux 4.18+ 引入 `UDP_SEGMENT`（UDP GSO），让用户态 QUIC（见 [NET-04](./04-udp-quic-dns-tls.md)）也具备同等批处理能力 [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。
3. **GRO（Generic Receive Offload，`generic-receive-offload`）vs LRO（Large Receive Offload）**：早期硬件 LRO 合并条件过于宽松，会丢失不同 ECN 标志或 IP 选项等包头差异，宿主机开启转发或网桥时易引发校验失败。Linux 采用纯软件且严格无损的 GRO：在 NAPI `napi_gro_receive()` 阶段，仅当五元组、序列号连续性、TCP 标志位、TTL 与时间戳完全一致且可逆时才合并为超级 `sk_buff`，即便后续转发也可由 GSO 原样切回 [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。

排障时有两条边界需要注意。第一，开启 GRO/TSO 的机器上执行 `tcpdump -ni eth0` 时，`AF_PACKET` 抓包点位于硬件分段之前、GRO 合并之后，因此出现 `length 64294` 等超 MTU 巨包属正常现象，并非对端发出违规 Jumbo Frame。第二，只有怀疑某网卡固件在隧道封装下存在 TSO 校验和缺陷（如对端 `TcpInCsumErrors` 增长）时，才可临时用 `ethtool -K eth0 tso off` 验证；不要在 25G/100G 生产节点执行 `gro off`，否则暴涨 44 倍的包率会迅速打满软中断 CPU。

## 第 3 章 · Netfilter 五钩子与 `nf_conntrack` 状态表决定了有状态转发上限

穿过二层与 GRO 聚包的 `sk_buff` 进入三层 `ip_rcv()` 后，紧接着进入 Netfilter 框架与 `nf_conntrack` 连接跟踪状态表 [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html) [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。无论规则采用 `iptables` 还是 `nftables`，只要宿主机加载了有状态匹配规则（如 `-m conntrack --ctstate`、Docker/K8s `kube-proxy` NAT 规则或主机安全组），每个经过的包都需要查询和更新全局连接跟踪表。

### 3.1 Netfilter 五钩子拓扑与钩子优先级流水线

Linux 内核在 IPv4/IPv6 协议栈的关键分岔口埋设了 5 个标准 Netfilter 钩子点（Hooks） [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html)：

1. **`NF_INET_PRE_ROUTING`（`PREROUTING`）**：数据包刚通过 IP 头基本校验、尚未查询路由 FIB 表之前触发，用于目标地址转换（DNAT）或早期免跟踪打标；
2. **`NF_INET_LOCAL_IN`（`INPUT`）**：查询 FIB 后判定目标 IP 属于本机，送往传输层 TCP/UDP 之前触发，是主机入向安全策略的主阵地；
3. **`NF_INET_FORWARD`（`FORWARD`）**：查询 FIB 后判定目标 IP 非本机且开启了 `ip_forward=1`，跨网卡路由转发途中触发；
4. **`NF_INET_LOCAL_OUT`（`OUTPUT`）**：本机进程发出的报文刚离开传输层、完成初步选路后触发；
5. **`NF_INET_POST_ROUTING`（`POSTROUTING`）**：无论本机发出还是跨网转发，在最终离开三层交由邻居子系统（ARP/NDP）与网卡驱动前触发，用于源地址转换（SNAT / `MASQUERADE`）。

在同一个钩子点内部，不同功能模块按内核预定义的整数优先级（Priority，数值越小越先执行，见内核头文件 `include/uapi/linux/netfilter_ipv4.h`）串行调用：

| 优先级数值 | 传统表名 / 内核模块 | 挂载钩子点 | 核心职责与线上影响 |
|---|---|---|---|
| `-300` | `raw` | `PREROUTING`、`OUTPUT` | 唯一赶在 `conntrack` 之前执行的钩子，用于打 `NOTRACK` 标记旁路连接跟踪 |
| `-200` | `nf_conntrack_in` | `PREROUTING`、`OUTPUT` | 提取五元组查找全局连接哈希表；未命中则分配新未确认 `nf_conn` 实例 |
| `-150` | `mangle` | 全部 5 个钩子 | 修改 DSCP / TOS、TTL 或打内核路由标记 `fwmark`（配合策略路由，见 [NET-02](./02-ip-routing-ecmp.md)） |
| `-100` | `nat`（DNAT） | `PREROUTING`、`OUTPUT` | 首包匹配时改写目的 IP/端口，结果缓存在 `nf_conn` 中供后续包直接复用 |
| `0` | `filter` | `INPUT`、`FORWARD`、`OUTPUT` | 执行 `ACCEPT` / `DROP` / `REJECT` 访问控制过滤 |
| `+100` | `nat`（SNAT） | `POSTROUTING`、`INPUT` | 首包匹配时改写源 IP/端口（如容器出公网 `MASQUERADE`） |
| `INT_MAX` | `nf_conntrack_confirm` | `INPUT`、`POSTROUTING` | 仅当报文未被前面任何 `filter` 规则丢弃时，才正式将新建 `nf_conn` 插入全局哈希表提交 |

![Netfilter 五钩子串联转发，NOTRACK 可旁路连接跟踪](assets/05-linux-netstack/fig-05.svg)

这张优先级表揭示了两个关键机制。第一，`nat` 表只匹配每条连接的首包，依赖 `-200` 优先级的 `conntrack` 将首包转换映射记入状态项并自动复用到后续双向报文。第二，新建连接在 `PREROUTING(-200)` 仅从 Slab 池分配临时结构，直到走完规则过滤抵达 `INPUT` 或 `POSTROUTING` 末尾（`INT_MAX = 2147483647`）才执行 `nf_conntrack_confirm()` 加锁插入全局哈希表。高并发 UDP（如 DNS 并发双栈查询）的并发插入冲突丢包（`insert_failed`）正是发生在这里。

### 3.2 `nf_conntrack` 利特尔法则算术、哈希桶比红线与 `NOTRACK` 旁路

`nf_conntrack` 在内核内存中维护一张全局哈希表：表头是由 `nf_conntrack_buckets` 个双向链表头组成的数组，表内最多容纳 `nf_conntrack_max` 条 `struct nf_conn` 状态项，含扩展区每条占约 `320 B` 不可交换 Slab 内存 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。当活跃条目触顶 `nf_conntrack_max` 且无法驱逐旧项（`early_drop`）时，新到达的首包将被直接静默丢弃，内核日志输出：

```text
nf_conntrack: nf_conntrack: table full, dropping packet
```

容量规划应基于排队论的利特尔法则（Little's Law）核定稳态水位。设节点每秒新建连接速率为 $`\lambda`$（条/秒），每条连接平均驻留时间为 $`W`$（秒），则稳态并发条目数 $`N`$ 与所需 Slab 内存 $`M`$ 为：

$$N = \lambda \times W, \qquad M = N \times 320\text{ B}$$

注意 Linux 默认的 TCP 状态表超时远长于业务直觉 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。`net.netfilter.nf_conntrack_tcp_timeout_established` 默认高达 `432000` 秒（5 天）：若大量移动客户端直接断网失联而未发 `FIN`/`RST`，死连接会在表内占用 5 天槽位；`nf_conntrack_tcp_timeout_time_wait` 默认则为 `120` 秒。

以一台每秒新建 `50,000` 条短连接（$`\lambda = 50,000\text{ flows/s}`$）、平均驻留 `120` 秒（$`W = 120\text{ s}`$）的高并发网关或 NAT 宿主机为例，用 `tools/arith.py` 复算（见 [NET-22](./22-network-arithmetic.md)）：

```bash
$ python3 tools/arith.py conntrack 50000 120 320
entries 6,000,000, slab memory 1,831.1 MiB
```

稳态下该节点始终驻留 `6,000,000` 条活跃流，占用约 `1,831.1 MiB` 内核内存。对比三种工程配置：

1. **方案 ① 沿用默认小表**：64 GiB 宿主机上，Linux 5.15+ 按内存推算的默认 `nf_conntrack_buckets` 与 `nf_conntrack_max` 均为 `262,144`（默认桶比 `1:1`；5.14 及更早内核默认 `buckets` 为 `65,536`、桶比 `4:1`，满表约占 `80.0 MiB`）[[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。面对每秒 `50,000` 条新建洪峰，仅需 $`262,144 / 50,000 \approx \mathbf{5.24\text{ 秒}}`$ 状态表即被填满，后续新建连接无差别超时。
2. **方案 ② 等比扩表与哈希桶（有状态 NAT / K8s 节点标准做法）**：若节点确需承担有状态 SNAT/DNAT（如 Kubernetes `kube-proxy` 节点或 VPC NAT 网关，见 [NET-15](./15-k8s-service-ebpf.md)），为承载 `6,000,000` 条稳态流并预留突发余量，需将 `net.netfilter.nf_conntrack_max` 调至 `8,388,608`（$`2^{23}`$），同时收紧空闲超时（如 `tcp_timeout_established` 降至 `1200–3600 s`、`tcp_timeout_time_wait` 降至 `30–60 s`）。最关键的红线是哈希桶比 $`\text{nf\_conntrack\_max} / \text{nf\_conntrack\_buckets} \le 4`$：上调 `max` 至 `8,388,608` 时，必须同步将 `nf_conntrack_buckets`（Linux 4.8+ 可写，旧内核改模块参数 `hashsize`）调至 `2,097,152` [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。由于每条连接要按正向和反向两次插入哈希表，若只扩 `max` 不扩 `buckets`，`8,388,608` 条连接挤在默认的 `262,144` 个桶（旧内核 `65,536` 个桶）里，平均每桶节点数将升至 `64`（或 `256`）个，软中断链表遍历开销与 `search_restart` 迅速上涨，Linux 5.15+ 还会因单桶链长超限触发 `chaintoolong` 拒插丢包。
3. **方案 ③ `raw` 表 `NOTRACK` 旁路（无状态前端首选）**：对于四层/七层反向代理（Nginx / Envoy）、静态 CDN 边缘节点、权威 DNS 服务器或 BGP 路由器，服务不需要内核代做 NAT 或状态防火墙。最直接的做法是在优先级 `-300` 的 `raw` 表对业务端口双向打 `NOTRACK` 标记 [[10]](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)。数据包到达 `-200` 的 `conntrack` 钩子时直接跳过跟踪，状态条目数与新增 Slab 内存均为 `0`，也无桶锁竞争。

![无状态前端用 NOTRACK 旁路，有状态节点桶比不超 4](assets/05-linux-netstack/fig-06.svg)

配置 `NOTRACK` 时需成对放行入向目的端口与出向源端口，并在 `filter` 表显式放行 `UNTRACKED` 状态报文，避免依赖 `ESTABLISHED` 的防火墙误拦旁路包：

```bash
# 现代 nftables 写法：在 -300 优先级 raw 钩子跳过 80/443 连接跟踪
$ nft add table inet raw_bypass
$ nft 'add chain inet raw_bypass prerouting { type filter hook prerouting priority raw; policy accept; }'
$ nft 'add chain inet raw_bypass output     { type filter hook output     priority raw; policy accept; }'
$ nft add rule inet raw_bypass prerouting tcp dport { 80, 443 } notrack
$ nft add rule inet raw_bypass output     tcp sport { 80, 443 } notrack

# 核查有状态节点的实时丢包与竞态统计（严禁高负载时敲不带 -S/-C 的 conntrack -L 遍历全表！）
$ conntrack -S
cpu=0   found=94810220 invalid=412 ignore=81920112 insert=0 insert_failed=0 drop=0 early_drop=0 error=0 search_restart=19
cpu=1   found=91029384 invalid=389 ignore=79812004 insert=0 insert_failed=14 drop=2810 early_drop=402 error=0 search_restart=84210
```

运维排障须遵循两条准则。第一，核查状态表水位只运行 `conntrack -C`（读原子计数）与 `conntrack -S`（按核读统计），不要在数百万连接节点上运行 `conntrack -L` 导出全表，持锁序列化全表会导致软中断卡顿数百毫秒并引发断流。第二，`conntrack -S` 中 `drop > 0` 代表表满，`search_restart` 快涨代表桶比过大或锁冲突，`insert_failed` 增长则代表并发 UDP（如容器同源端口并发发 A 与 AAAA DNS 请求）在 `confirm` 阶段触发 SNAT 竞态丢包（根治见 [NET-17](./17-netpol-ebpf-observability.md)）。

## 第 4 章 · Socket 握手双队列与发包 Qdisc/BQL 控制应用边界排队

报文通过网卡 DMA、NAPI 与 Netfilter 进入传输层与用户态交界后，收包侧主要风险转向监听套接字握手双队列与应用消费速度失配。反向发包侧中，数据包在落入网卡 `tx_ring` 前还需经过 Qdisc 流量控制层与字节队列限制（BQL）调度。

### 4.1 监听套接字 SYN 半连接队列与 Accept 全连接队列溢出机制

如 [NET-03](./03-tcp-congestion.md) 所述，服务端进程调用 `listen(fd, backlog)` 后，内核为 `LISTEN` 套接字维护两类职责不同的队列 [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)：

![握手分驻半连接与全连接队列，应用卡顿直接触发溢出](assets/05-linux-netstack/fig-07.svg)

沿着上图 6 步握手入队时序拆解内核路径：

1. **客户端发 `SYN` 入半连接队列（第 1–2 步）**：服务端 `tcp_conn_request()` 收到 `SYN` 后分配轻量级 `struct request_sock`，插入全局 TCP 哈希表 `ehash` 并计入监听套接字 `icsk_accept_queue.qlen`（Linux 4.4 起已移除每套接字 `syn_table`），同时回传 `SYN+ACK`。半连接队列深度受 `net.ipv4.tcp_max_syn_backlog`、`net.core.somaxconn` 与应用 `backlog` 共同制约 [[5]](https://docs.kernel.org/networking/ip-sysctl.html) [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。队列满后若已开 `net.ipv4.tcp_syncookies = 1`（生产默认必开），内核免内存入队直接用哈希把 MSS 等参数编码进序列号并返回 Cookie（累加 `TcpExtSyncookiesSent`）；若关闭 `tcp_syncookies`，内核则直接丢弃 `SYN` 并累加 `TcpExtListenDrops` [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。
2. **客户端回 `ACK` 晋升全连接队列（第 3–4 步）**：第三步 `ACK` 到达后，`tcp_v4_syn_recv_sock()` 校验通过并摘除 `request_sock`，分配完整 `struct sock` 控制块挂入 Accept 全连接队列尾部，随后唤醒 `epoll_wait()` 或 `accept()` 工作线程。
3. **全连接队列满溢静默丢 `ACK`（第 5–6 步）**：Accept 全连接队列上限遵循短板公式：

$$\text{AcceptQueue}_{\max} = \min\big(\text{listen}(\text{backlog}),\ \text{net.core.somaxconn}\big)$$

Linux 5.4 之前 `net.core.somaxconn` 默认仅为 `128`，2019 年 Eric Dumazet 在 Commit `19f92a030ca6` 中将其默认提升至 `4096` [[12]](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)。线上常见两类疏漏：第一，只改内核未改应用。例如 Python Gunicorn 默认 `backlog` 曾为 `2048`，Java Tomcat / Spring Boot 默认 `acceptCount` 常为 `100`，自研 C/C++ 服务常写 `listen(fd, 128)`；只要代码传入 `128`，即使宿主机 `somaxconn = 65535`，实际队列上限仍被截断在 `128`。第二，`net.core.somaxconn` 属 Network Namespace 隔离参数（见 [NET-14](./14-container-cni.md)），修改宿主机 `/etc/sysctl.conf` 对已启动的业务 Pod 不生效。

一旦用户态进程出现 `200 ms` JVM Full GC 停顿、Go 协程饥饿或 CFS CPU 限流，未能及时执行 `accept()`，每秒 `1,000` 次新建请求在 `0.2 s` 内就会灌入 `200` 条就绪连接，写满 `128` 槽位 Accept 队列。在默认 `net.ipv4.tcp_abort_on_overflow = 0` 下，内核静默丢弃第三步 `ACK` 并累加 `TcpExtListenOverflows` 与 `TcpExtListenDrops` [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。不应将 `tcp_abort_on_overflow` 设为 `1`，因为设为 `1` 会在瞬时毛刺时直接回发 `RST` 导致客户端立即报错 `Connection reset by peer`，而保持 `0` 允许服务端 `1 s` 后重传 `SYN+ACK` 并在 GC 结束后平滑恢复。

排查队列积压时，要注意 `ss -nt` 与 `ss -lnt` 的两列含义随套接字状态反转：

| 套接字状态 | `ss` 命令 | `Recv-Q` 真实内核含义 | `Send-Q` 真实内核含义 | 异常告警判据 |
|---|---|---|---|---|
| `LISTEN` | `ss -lnt` | 当前 Accept 全连接队列积压未 `accept()` 的连接数 | 该监听套接字生效的 Accept 队列最大上限 `min(backlog, somaxconn)` | `Recv-Q >= Send-Q`（正在溢出）或 `Send-Q` 仍显示 `128` |
| `ESTABLISHED` | `ss -nt` | 内核已收妥并回 `ACK`、但用户态进程尚未 `read()` 取走的字节数 | 用户态已 `write()` 提交内核、但尚未收到对端 `ACK` 确认的字节数 | 本端 `Recv-Q` 长期高企说明本机应用消费卡死 |

### 4.2 发包栈 Qdisc（`fq_codel` / `fq`）与字节队列限制（BQL）防队头膨胀

反向发包路径中，应用调用 `send()` 或 `write()` 后，TCP 层构造分段或 `64,240 B` TSO 超级包，经 `ip_local_out()` 路由查找与 `POSTROUTING` 钩子，最后经 `dev_queue_xmit()` 进入网卡驱动前的软件调度层，即 Linux 流量控制层 Qdisc [[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

若发包全部进入单一先进先出队列（早期默认的 `pfifo_fast`，深度受 `txqueuelen` 默认 `1000` 包限制），就会产生本机队头阻塞与缓冲膨胀（Bufferbloat）。后台备份进程发起单流大文件传输时，很快会把 `1000` 个满载包（含 TSO 可达数十 MiB）塞满发送队列，同机在线服务发出的 `200 B` RPC 响应或 SSH 报文只能排在队尾等待十几毫秒。现代生产环境按场景选用三类 Qdisc [[14]](https://datatracker.ietf.org/doc/html/rfc8290)：

- **`fq_codel`（Flow Queue CoDel，RFC 8290，主流发行版物理网卡默认）**：按报文哈希分流到 `1024` 个子队列，通过改进版赤字轮询（modified DRR）配合新流优先调度，让稀疏小包流（RPC、DNS、心跳、SSH）优先发出。每个子队列独立运行 CoDel 主动队列管理算法，跟踪包驻留时长（默认 `target = 5 ms`，`interval = 100 ms`），大象流持续超时时即标记 ECN 或早丢包促其降窗 [[14]](https://datatracker.ietf.org/doc/html/rfc8290)。
- **`fq`（Fair Queue with Pacing，启用 BBR 节点必配）**：面向 TCP 步调发包（Earliest Departure Time，`EDT` 时间戳模型），为每条流维护红黑树定时器，把原本集中发出的突发窗口均匀摊平到整个 RTT 内送出，避免下游浅缓冲交换机微突发丢包（详见 [NET-03](./03-tcp-congestion.md) 与 [NET-09](./09-microburst-kernel-bypass.md)）。
- **`noqueue`（纯软件虚拟接口默认）**：`lo` 回环口、容器 `veth pair`、VLAN 子接口与 Bond/Bridge 逻辑口本身无物理波特率瓶颈，采用 `noqueue` 直通底层物理网卡 Qdisc，免去二次入队锁开销 [[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

仅有 Qdisc 还不够：如果网卡驱动把 Qdisc 中的包一次性全部灌入底层 `tx_ring`（例如 `4096` 深度硬件环），由于硬件 `tx_ring` 是简单 FIFO 队列，包一旦入环，上层 `fq_codel` 就失去了重新排序让小包插队的能力。Linux 3.3 引入了 BQL（Byte Queue Limits，字节队列限制）算法来控制硬件在途深度 [[13]](https://lwn.net/Articles/454390/)：

1. 驱动每向 `tx_ring` 写包时调用 `netdev_tx_sent_queue(pkts, bytes)` 累加在途字节数；网卡发完一批包触发 `NET_TX_SOFTIRQ` 清理时，调用 `netdev_tx_completed_queue()` 扣减字节数。
2. BQL 动态反馈调节阈值 `limit`，在 `10 Gbps` 网卡上通常收敛在 `64 KiB`–`512 KiB`，刚好维持 PCIe 与 MAC 流水线不断流。硬件在途字节数触达 `limit` 时，BQL 调用 `netif_tx_stop_queue()` 暂停向 `tx_ring` 灌包，让待发包留在上层 `fq_codel` 或 `fq` 队列中接受公平调度与 CoDel 控时 [[13]](https://lwn.net/Articles/454390/)。

线上观测发包侧排队丢包与 BQL 实时水位只需两条命令：

```bash
$ tc -s qdisc show dev eth0
qdisc fq_codel 0: root refcnt 2 limit 10240p flows 1024 quantum 1514 target 5ms interval 100ms memory_limit 32Mb ecn drop_batch 64
 Sent 948210492810 bytes 649182019 pkt (dropped 0, overlimits 0 requeues 4812)
 backlog 0b 0p requeues 4812
  maxpacket 65160 drop_overlimit 0 new_flow_count 184920 ecn_mark 0
  new_flows_len 0 old_flows_len 2

$ head -n 1 /sys/class/net/eth0/queues/tx-0/byte_queue_limits/{inflight,limit,limit_max}
==> /sys/class/net/eth0/queues/tx-0/byte_queue_limits/inflight <==
130280
==> /sys/class/net/eth0/queues/tx-0/byte_queue_limits/limit <==
298412
==> /sys/class/net/eth0/queues/tx-0/byte_queue_limits/limit_max <==
1879048192
```

判读指标时，少量 `requeues`（出队后因硬件发送锁忙或 BQL 满而退回队首）属高并发正常现象。若 `dropped` 或 `drop_overlimit` 持续增长，说明出口带宽已被占满或突发冲破 Qdisc 队列上限；在默认 `pfifo_fast` 下 `txqueuelen=1000` 偏小时，可调至 `10000` 或切换为 `fq_codel` / `fq` [[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

## 第 5 章 · `SKB_DROP_REASON` 精准追踪、`sysctl` 盲抄陷阱与典型故障复盘

将前四章收发路径组合为五层协议栈切面后，排障思路非常清晰：每层队列或过滤器的静默丢包都有对应统计探针；静态计数器难以细分协议分支时，可用内核追踪点直接定位丢包源码位置。

### 5.1 五层可观测性总览与 Linux 5.17+ `SKB_DROP_REASON`

下图自底向上串联了网卡驱动与 DMA、流量控制与软中断、Netfilter 状态、传输与路由转发、应用与 Socket 缓冲五层边界，并列出每层的首选观测工具：

![收发栈五层一一对应观测探针与丢包计数器](assets/05-linux-netstack/fig-08.svg)

在 Linux 5.17 之前，定位「网卡与 `softnet_stat` 无丢包，`tcpdump` 抓到入包但未进 Socket」很耗精力。内核网络栈有上千个异常检查分支（校验和错误、`rp_filter`、头长非法、无路由、Netfilter `DROP`、时间戳 PAWS 拒绝、Socket 缓冲满），最终却统一调用 `kfree_skb(skb)` [[15]](https://github.com/torvalds/linux/commit/c504e5c2f964)。即使借助 `dropwatch -l kas` 或 `kprobe:kfree_skb` 拿到指令偏移（如 `tcp_v4_rcv+0x21c`），往往还需对照同版本 `vmlinux` 符号反汇编才能确认命中哪个分支。

2022 年随 Linux 5.17 合入主线的 `SKB_DROP_REASON` 机制（Commit `c504e5c2f964`）改变了这一局面 [[15]](https://github.com/torvalds/linux/commit/c504e5c2f964)。内核将 `kfree_skb(skb)` 重构为 `kfree_skb_reason(skb, reason)`，提供语义明确的枚举 `enum skb_drop_reason`（Linux 6.x 已细分超 80 种原因，正常释放标为 `SKB_CONSUMED` 不告警）。在 Linux 5.17+（Ubuntu 22.04 HWE / 24.04、Debian 12、RHEL 9）节点上，无需安装第三方模块，直接运行 `perf`、`dropwatch` 或 `bpftrace` 即可定位丢包原因：

```bash
# 方法 1：用 perf trace 实时打印内核丢包函数与原因枚举名（过滤掉正常释放）
$ perf trace -e skb:kfree_skb --filter 'reason > 1' --max-events 10
     0.000 ksoftirqd/2/28 skb:kfree_skb(skbaddr: 0xffff8d91c4a21e00, location: ip_rcv_finish_core+0x1a8, protocol: 2048, reason: IP_RPFILTER)
    12.418 nginx/14820    skb:kfree_skb(skbaddr: 0xffff8d92081b4200, location: __nf_conntrack_confirm+0x294, protocol: 2048, reason: NETFILTER_DROP)
    41.902 swapper/0/0    skb:kfree_skb(skbaddr: 0xffff8d91f9201700, location: tcp_v4_do_rcv+0x132, protocol: 2048, reason: TCP_INVALID_SEQUENCE)

# 方法 2：每隔 5 秒跑 nstat -z 观察协议栈 SNMP 异常计数器差值（零开销）
$ nstat > /dev/null && sleep 5 && nstat -z | grep -E 'Drop|Over|Err|Fail|Prune|Filter'
 IpExtInNoRoutes                 0                  0.0
 IpExtInTruncatedPkts            0                  0.0
 TcpExtListenOverflows           64                 0.0
 TcpExtListenDrops               64                 0.0
 TcpExtIPReversePathFilter       312                0.0
 TcpExtRcvPruned                 0                  0.0
```

常见高频枚举码含义直观：`IP_RPFILTER` 代表被 `rp_filter` 反向路径校验丢弃，`NETFILTER_DROP` 代表被 `iptables`/`nftables` 规则或 `conntrack` 拦截，`SOCKET_RCVBUFF` 代表套接字接收缓冲区超限，`TCP_CSUM` / `UDP_CSUM` 代表四层校验和损坏，`PKT_TOO_SMALL` 或 `IP_INHDR` 代表二三层畸形包 [[15]](https://github.com/torvalds/linux/commit/c504e5c2f964)。在容器多命名空间与 CNI 复杂转发场景下，还可配合 eBPF 工具 `pwru` 追踪跨网桥与 veth 轨迹（见 [NET-17](./17-netpol-ebpf-observability.md)）。

### 5.2 五大网传 `sysctl` 盲抄反模式（Cargo-Cult Tuning Traps）

线上不少难以定位的单机网络故障，源于未经核算直接复制陈旧博客里的「Linux 高并发内核调优模板」。以下五条反模式应从生产基线中移除：

1. **盲抄已废弃的 `tcp_tw_recycle = 1` 或关闭 `tcp_timestamps = 0`**：早期模板常同时开启 `tcp_tw_recycle = 1` 与 `tcp_timestamps = 1` 以快速回收 `TIME_WAIT`。但开启后内核会按源 IP 缓存最近一次 TCP 时间戳并执行严格 PAWS 校验：当大批办公网或 4G/5G 手机用户经同一运营商 CGNAT 出口访问时，不同设备启动时钟各异，时间戳偏小的用户 `SYN` 包会被服务端静默丢弃（计入 `PAWSPassive`），造成大面积建连失败；Linux 4.12 已删除 `tcp_tw_recycle` [[17]](https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux)。反之若粗暴设为 `net.ipv4.tcp_timestamps = 0`，又会连带失效出向端口复用 `tcp_tw_reuse = 1`、高速防序列号回绕与精确 RTT 采样 [[5]](https://docs.kernel.org/networking/ip-sysctl.html)。正确基线是保持 `tcp_timestamps = 1`，并在高并发出向节点配对开启 `tcp_tw_reuse = 1`。
2. **多网卡或非对称路由节点开启严格反向路径校验 `rp_filter = 1`**：`net.ipv4.conf.*.rp_filter` 校验给入向包源 IP 回包时选出的出口网卡是否等于入包网卡 [[5]](https://docs.kernel.org/networking/ip-sysctl.html)。许多加固脚本默认刷入 `rp_filter = 1`（严格模式），而内核实际生效值取 `max(conf.all.rp_filter, conf.<iface>.rp_filter)`。在双网卡管理/业务分离、BGP ECMP 非对称选路（见 [NET-02](./02-ip-routing-ecmp.md)）或容器直接路由节点上，入包走 `eth1` 而默认路由指 `eth0` 会导致合法入包被静默丢弃。正确基线是将 `all` 与对应接口统一设为 `2`（松散模式）。
3. **混淆 `tcp_mem`（页单位）与 `tcp_rmem`（字节单位），或盲调 `rmem_default`**：`net.ipv4.tcp_rmem` 单位为字节，作用于单连接自调优；全局协议栈水线 `net.ipv4.tcp_mem` 单位为内存页（`PAGE_SIZE = 4 KiB`）[[5]](https://docs.kernel.org/networking/ip-sysctl.html)。将字节数填进 `tcp_mem` 要么过大 4096 倍失去保护，要么偏小 4096 倍导致几百兆流量即触发 `TCPMemoryPressures` 丢包。同样不要把 `net.core.rmem_default` 调至 `16 MiB`，它会垫高空闲连接的初始占用，使 50 万长连接的推送网关额外消耗数十 GiB 物理内存。
4. **只调大 `nf_conntrack_max` 却漏扩哈希桶 `buckets`**：单改 `nf_conntrack_max = 8388608` 而不通过 `net.netfilter.nf_conntrack_buckets`（旧内核用 `/sys/module/nf_conntrack/parameters/hashsize`）将 `buckets` 同步扩至 `2097152`，会使平均桶链长成倍膨胀，推高软中断遍历耗时并在 Linux 5.15+ 触发 `chaintoolong` 拒插丢包 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。
5. **短连接反向代理耗尽 `ip_local_port_range` 临时端口池**：Linux 默认 `32768 60999` 仅提供 `28,232` 个临时源端口。若反向代理未开后端 Keep-Alive 或 gRPC 连接池，向同一后端 `IP:8080` 发短连接在 `60 s` `TIME_WAIT` 周期内（约 `470 QPS`）即耗尽五元组，新 `connect()` 报错 `EADDRNOTAVAIL` [[16]](https://blog.cloudflare.com/how-to-stop-running-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/)。优先应改用后端长连接复用，同时将 `ip_local_port_range` 扩至 `10240 65535` 并开启 `tcp_tw_reuse = 1`；若代理先 `bind()` 源 IP 再 `connect()`，须启用 `IP_BIND_ADDRESS_NO_PORT` 允许不同目标 IP 共享源端口。

### 5.3 三起典型单机网络栈故障复盘

#### 【示意】案例一：促销零点无状态接入层 `5.24 秒` 打满默认 `conntrack`

现象：电商大促零点峰值起量 6 秒后，边缘 LVS/Nginx 接入集群出现背离：25G 网卡带宽不到 `4 Gbps`，CPU 利用率不到 `25%`，交换机零丢包，但公网拨测建连失败率升至 `45%`。

定位：在故障宿主机执行 `dmesg -T | tail -n 20`，日志持续输出 `nf_conntrack: nf_conntrack: table full, dropping packet`；`conntrack -C` 与 `sysctl net.netfilter.nf_conntrack_max` 均停在默认值 `262,144`。原因在于上月主机安全策略下发了一条带 `-m state --state ESTABLISHED` 的审计规则，触发内核自动加载 `nf_conntrack`。零点每秒超 `50,000` 条新建连接涌入，仅 `5.24 秒` 即填满 `262,144` 上限，后续新连接 `SYN` 被直接丢弃。

处置：接入层 Nginx 属无状态代理无需宿主机 NAT，立即用 `nftables` 在 `-300` 优先级 `raw` 钩子对 `80/443` 双向流量下发 `notrack`，并在 `filter` 链放行 `ct state untracked`。10 秒内活跃跟踪条目回落至不足 `200` 条（仅剩运维管理流），建连成功率恢复 `100%`。

#### 【示意】案例二：应用层硬编码 `backlog=128` 叠加 GC 停顿导致 `1 s` 重传毛刺

现象：核心支付查询服务升级容器宿主机至 Linux 6.1 后，宿主机与容器 `net.core.somaxconn` 均为 `4096`，但高峰期上游网关仍周期性出现 `1,002 ms` 耗时毛刺，每分钟数十笔。

定位：在容器内执行 `nstat -az | grep ListenOverflows`，每次毛刺期间 `TcpExtListenOverflows` 增长 `30–90`；再跑 `ss -lnt 'sport = :8080'`，发现 `Send-Q` 仅为 `128` 而非 `4096`。核查配置发现嵌入式 Tomcat 未显式设置 `server.tomcat.accept-count`，沿用了旧默认值 `100`（传给 `listen()` 为 `128`），按 `min(backlog, somaxconn)` 被截断在 `128`。高峰期每秒 `800` 新建连接下，每当 JVM 发生 `220 ms` Young GC 暂停 `accept()` 线程，期间涌入约 `176` 条就绪连接，超出的 `48` 条被静默丢弃第三步 `ACK`，迫使客户端等待 `1 s` 超时重传。

处置：将框架 `accept-count` 上调至 `4096` 与容器 `somaxconn` 对齐（复核 `ss -lnt` 的 `Send-Q` 为 `4096`），并推动上游网关开启连接池复用，发布后 `ListenOverflows` 归零。

#### 【公开事故】案例三：GitHub Kubernetes 宿主机 `cAdvisor` 慢系统调用阻塞软中断引发 `100 ms+` 收包停顿（`2019-11`）

现象：`2019` 年，GitHub 在 Kubernetes 集群中观测到看似随机的 `100 ms` 以上网络延迟毛刺，触发下游超时与重试；即便 MySQL 服务端仅耗时数毫秒的快查询，应用侧也会偶发观测到 `100 ms` 以上延迟 [[19]](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)。

定位：团队先用 Vegeta 压测 NodePort 服务复现，再用 `hping3 -S -p 30927 -i u10000` 每 `10 ms` 仅发 TCP `SYN` 探针，抓取到成组出现的 `104.1–127.1 ms` 握手延迟（相邻序号逐包递减约 `10 ms`，说明队列被整体卡住后才集中放行） [[19]](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)。通过对比 ICMP 与 TCP 网卡 RSS 队列哈希，将停顿锁定在 `kube-node` 宿主机收包（RX）路径。随后在目标 CPU 核执行 `perf record -C 11 -g -F 999` 采样，并回溯 `ksoftirqd/11` 接管 `net_rx_action` / `ixgbe_poll` 之前的 `100 ms` 栈轨迹，发现该核持续被 `cAdvisor` 的读操作占用：`sys_read -> seq_read -> memcg_stat_show -> mem_cgroup_nr_lru_pages` [[19]](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)。这个缓慢的内核内存 cgroup 统计读取阻塞了软中断处理与 `ksoftirqd` 调度，令落在该核对应 NIC RX 队列上的所有入站包积压逾百毫秒。

处置：排障不能只盯着 `iptables` 或业务代码，对网卡 RX 队列绑核与软中断敏感的高并发宿主机，必须用 `perf` 关联 `ksoftirqd` 与同核高开销内核系统调用，排查采集进程（如 `cAdvisor` 遍历内存 cgroup 统计）引发的核级抢占停顿 [[19]](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)。

## 第 6 章 · Runbook：Linux 单机网络栈静默丢包与软中断瓶颈排障清单

当线上出现单机重传率攀升、偶发建连超时或尾延迟跳刺，且已排除物理光纤误码与交换机拥塞时，按以下自底向上四分支决策树（网卡与 DMA、软中断轮询、连接跟踪表、套接字与原因码，每次间隔 5 秒采样差值）逐项排查：

![单机丢包排障按自底向上四分支逐层收敛](assets/05-linux-netstack/fig-09.svg)

- [ ] **1. 核查网卡硬件漏包与物理层 FCS 错包**：间隔 5 秒执行两次 `ethtool -S eth0 | grep -E 'missed|over|drop|out_of_buffer|no_dma|crc|fcs'`。判据：`rx_crc_errors > 0` 查光模块与跳线物理层（见 [NET-01](./01-l2-l3-mtu.md)）；`rx_missed_errors`（或 `rx_out_of_buffer`）增量 `> 0` 说明主机内核来不及从 `rx_ring` 取包导致板载 FIFO 溢出。
- [ ] **2. 审计多队列 RSS 分流与 MSI-X 硬中断绑核均衡度**：执行 `ethtool -l eth0` 看生效队列数，对比 `/proc/interrupts | grep eth0` 各队列中断增量与 `mpstat -P ALL 1 3` 的 `%soft` 列。判据：避免所有队列硬中断挤在 `CPU0`，应将各队列 IRQ 均匀绑定在网卡所属 PCIe NUMA 节点的独立物理核上。
- [ ] **3. 按需阶梯式调整网卡 Ring Buffer 深度**：执行 `ethtool -g eth0` 对比 `Current hardware settings` 与 `Pre-set maximums`。判据：若多核负载均衡后微突发仍引发 `rx_missed_errors`，按 `1024 → 2048 → 4096` 阶梯执行 `ethtool -G eth0 rx <N>`，避免无故拉满冲刷 CPU L3 Cache（DDIO）。
- [ ] **4. 核对 `/proc/net/softnet_stat` 软中断丢包与预算耗尽**：间隔 5 秒采集 `/proc/net/softnet_stat` 各核十六进制列差值。判据：第 2 列 `dropped` 增长代表入队超过 `netdev_max_backlog`（默认 `1000`），调大 `net.core.netdev_max_backlog=16384`。第 3 列 `time_squeeze` 激增且伴随网卡漏包时，将 `net.core.netdev_budget` 从 `300` 调至 `600`，并结合当前 `HZ` 适度放宽 `netdev_budget_usecs`（`HZ=1000` 默认 `2000`，`HZ=250` 默认 `8000`）。物理网卡已具备硬件 RSS 时，查第 10 列 `received_rps` 避免多余的全核软件 RPS。
- [ ] **5. 保护 25G/100G 节点分段与聚包卸载开关**：执行 `ethtool -k eth0 | grep -E 'tcp-segmentation|generic-segmentation|generic-receive'`。判据：生产环境 `generic-receive-offload`（GRO）与 `generic-segmentation-offload`（GSO）必须为 `on`（将穿栈包率压低 `97.7%`），不要在高速节点关闭 GRO。
- [ ] **6. 检查 `nf_conntrack` 水位与实时丢包竞态计数**：执行 `conntrack -C`、`sysctl net.netfilter.nf_conntrack_max` 与 `conntrack -S`（高负载禁止执行 `conntrack -L`）。判据：`conntrack -S` 中 `drop` 增量必须为 `0`；使用率超 `70%` 时立即扩容或旁路，`insert_failed > 0` 排查并发 UDP SNAT 端口竞态。
- [ ] **7. 利特尔法则容量复算与哈希桶比（`≤ 4`）校验**：执行 `python3 tools/arith.py conntrack <new_fps> <timeout_s> 320` 核定并发条目与 Slab 内存，对比 `nf_conntrack_max / nf_conntrack_buckets`。判据：无状态反向代理与 Web 入口优先在 `-300` 优先级 `raw` 表配双向 `NOTRACK`；有状态节点扩容 `nf_conntrack_max` 时同步调大 `hashsize`（`buckets`），确保桶比 `≤ 4` 且 `search_restart` 平稳。
- [ ] **8. 核查监听套接字 Accept 全连接队列与双端 `backlog` 对齐**：执行 `ss -lnt` 检查各监听端口 `Recv-Q / Send-Q` 与 `nstat -az | grep -E 'ListenOverflows|ListenDrops'`。判据：`TcpExtListenOverflows` 增量必须为 `0`，且 `Send-Q` 等于预期上限（如 `4096`）。若 `Send-Q` 停在 `128`，同步调大容器 Namespace 内 `net.core.somaxconn` 与应用框架 `listen backlog`，并排查进程 GC 或线程阻塞。
- [ ] **9. 排查 Socket 接收缓冲区 `truesize` 放大与全局内存压力**：执行 `nstat -az | grep -E 'RcvPruned|TCPMemoryPressures|PruneCalled'` 与 `ss -tm`。判据：增量必须为 `0`；校验 `net.ipv4.tcp_mem` 确按 `4 KiB` 页为单位配置，且未因大量小包放大 `truesize` 触顶 `tcp_rmem` 上限。
- [ ] **10. 检查发包侧 Qdisc 队列丢弃与 BQL 水位**：执行 `tc -s qdisc show dev eth0` 与检查 `/sys/class/net/eth0/queues/tx-0/byte_queue_limits/`。判据：物理网卡应采用 `fq_codel`（或配对 BBR 采用 `fq`）防大象流队头阻塞；`dropped` 与 `drop_overlimit` 持续增长时排查出口带宽打满或 `txqueuelen` 过小。
- [ ] **11. 审计本地临时端口池与出向连接复用**：在反向代理或高频客户端节点执行 `ss -tan | awk 'NR>1 {print $1}' | sort | uniq -c` 与 `sysctl net.ipv4.ip_local_port_range net.ipv4.tcp_tw_reuse net.ipv4.tcp_timestamps`。判据：首选启用后端长连接池；端口范围设为 `10240 65535`，保持 `tcp_timestamps=1` 并开启 `tcp_tw_reuse=1`。
- [ ] **12. 校验多网卡与非对称路由节点的 `rp_filter` 模式**：执行 `sysctl -a 2>/dev/null | grep '\.rp_filter'` 与 `nstat -az | grep IPReversePathFilter`。判据：凡存在双上联 ECMP、多业务子接口或容器路由的节点，确保 `conf.all.rp_filter` 与对应接口均设为 `2`（松散模式），防止非对称回包被静默丢弃。
- [ ] **13. 用 `SKB_DROP_REASON` 定位隐蔽协议栈丢包**：前 12 步计数器均未定位时，在 Linux 5.17+ 节点执行 `perf trace -e skb:kfree_skb --filter 'reason > 1' --max-events 20`（旧内核用 `dropwatch -l kas`）。判据：根据捕获的内核函数位置与原因码（如 `NETFILTER_DROP`、`TCP_CSUM`、`IP_INHDR`）直接定位丢包源。

## 延伸阅读

- [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：FIB 路由查找、策略路由 `fwmark` 联动与非对称路径撞上 `rp_filter=1` 的路由层成因。
- [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：进入传输层后的 TCP 状态机、`tcp_rmem`/`tcp_wmem` 窗口缩放、`TIME_WAIT`/`CLOSE_WAIT` 处置与 `BBR + fq` 步调发包。
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：当通用 Linux 内核 `sk_buff` 分配与软中断在千万级 pps 下触及上限时，XDP（在驱动层早于 `sk_buff` 分配拦截处理）与 DPDK 轮询旁路如何接棒。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：数万规模 Kubernetes Service 规则在 Netfilter 链式遍历下的性能退化，以及 Cilium eBPF 如何在 Socket 层直接旁路 `conntrack` 转发。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：`nf_conntrack` UDP 并发插入竞态引发的容器 DNS 5 秒超时源码拆解，以及跨虚拟网卡 eBPF `pwru` 追踪实战。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：`conntrack` 利特尔法则容量与内存换算公式汇总及 `tools/arith.py` 复算指南。

## 参考文献

[1] Linux Kernel Organization. Scaling in the Linux Networking Stack (RSS, RPS, RFS, Accelerated RFS, XPS) (2024) [https://docs.kernel.org/networking/scaling.html](https://docs.kernel.org/networking/scaling.html)

[2] Linux Kernel Organization. NAPI — Driver API and Polling Architecture (Documentation/networking/napi.rst) (2024) [https://docs.kernel.org/networking/napi.html](https://docs.kernel.org/networking/napi.html)

[3] Linux Kernel Organization. Socket Buffer (struct sk_buff) Documentation (Documentation/networking/skbuff.rst) (2024) [https://docs.kernel.org/networking/skbuff.html](https://docs.kernel.org/networking/skbuff.html)

[4] Linux Kernel Organization. Segmentation Offloads in the Linux Networking Stack (TSO, UFO, GSO, GRO) (2024) [https://docs.kernel.org/networking/segmentation-offloads.html](https://docs.kernel.org/networking/segmentation-offloads.html)

[5] Linux Kernel Organization. IP Sysctl Documentation (Documentation/networking/ip-sysctl.rst) (2024) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[6] Marek Majkowski. How to Achieve Low Latency with 10Gbps Ethernet (Cloudflare Blog, 2015) [https://blog.cloudflare.com/how-to-achieve-low-latency](https://blog.cloudflare.com/how-to-achieve-low-latency)

[7] Joe Damato. Monitoring and Tuning the Linux Networking Stack: Receiving Data (Packagecloud Blog, 2016) [https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)

[8] Rusty Russell & Harald Welte. Linux Netfilter Hacking HOWTO (Netfilter Project, 2002) [https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html)

[9] Linux Kernel Organization. Netfilter Conntrack Sysfs Variables (nf_conntrack-sysctl.rst) (2024) [https://docs.kernel.org/networking/nf_conntrack-sysctl.html](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)

[10] Marek Majkowski. Conntrack Tales — One Thousand and One Flows (Cloudflare Blog, 2020) [https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)

[11] Marek Majkowski. SYN Packet Handling in the Wild (Cloudflare Blog, 2018) [https://blog.cloudflare.com/syn-packet-handling-in-the-wild/](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)

[12] Eric Dumazet. net: increase SOMAXCONN to 4096 (Linux 5.4 Commit 19f92a030ca6, 2019) [https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)

[13] Jonathan Corbet. Network transmit queue limits (LWN.net, 2011) [https://lwn.net/Articles/454390/](https://lwn.net/Articles/454390/)

[14] Toke Høiland-Jørgensen, Paul McKenney, Dave Taht, Jim Gettys & Eric Dumazet. The Flow Queue CoDel Packet Scheduler and Active Queue Management Algorithm. RFC 8290 (2018) [https://datatracker.ietf.org/doc/html/rfc8290](https://datatracker.ietf.org/doc/html/rfc8290)

[15] Menglong Dong. net: skb: introduce kfree_skb_reason() (Linux 5.17 Commit c504e5c2f964, 2022) [https://github.com/torvalds/linux/commit/c504e5c2f964](https://github.com/torvalds/linux/commit/c504e5c2f964)

[16] Marek Majkowski. How to Stop Running Out of Ephemeral Ports and Start to Love Long-Lived Connections (Cloudflare Blog, 2022) [https://blog.cloudflare.com/how-to-stop-running-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/](https://blog.cloudflare.com/how-to-stop-running-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/)

[17] Vincent Bernat. Coping with the TCP TIME-WAIT State on Busy Linux Servers (2014) [https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux](https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux)

[18] Joe Damato. Monitoring and Tuning the Linux Networking Stack: Sending Data (Packagecloud Blog, 2017) [https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)

[19] Theo Julienne. Debugging network stalls on Kubernetes. The GitHub Blog (2019) [https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)

---

上一篇：[NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md) · [目录](./README.md) · 下一篇：[NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)


