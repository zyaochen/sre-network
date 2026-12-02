# NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列

> **一句话**：物理网线与交换机端口零误码时，单机网络吞吐掉底与尾延迟尖刺几乎全出在宿主机内核的五道队列与状态关卡——网卡 DMA 描述符环（`256`–`4096` 帧）、`NET_RX_SOFTIRQ` 软中断轮询预算（`300` 包 / `2000 μs`）、`nf_conntrack` 全局连接跟踪哈希表（每条约 `320 B`）、监听套接字半连接/全连接双队列（`somaxconn=4096`），以及发包侧 Qdisc 与字节队列限制（BQL）；不查分层丢包计数器就盲抄旧博客改 `sysctl`，只会把瓶颈推向下一站甚至引发生产雪崩。
>
> 🎯 **这篇文档解决什么问题**：线上排障最令人困惑的场景莫过于「交换机端口计数干净、带宽利用率不足 30%，业务却持续报连接超时、重传飙升或 P99 毛刺」。数据包从光电信号变成用户态 `read()` 缓冲区里的字节，在 Linux 内核（6.x）中要跨越硬中断、DMA 环形队列、NAPI 软中断、GRO/TSO 卸载、`sk_buff` 内存管理、Netfilter 五道钩子与 Socket 缓冲区；任何一环容量失配或锁竞争都会触发静默丢包。本篇逐站拆解单机收发包全路径的数据结构、容量算术、丢包计数器与参数陷阱。
>
> 使用方式：第 1 章拆解网卡 DMA Ring Buffer、RSS/RPS 多队列分流与 NAPI 软中断预算及 `softnet_stat` 判读；第 2 章剖析 `sk_buff` 零拷贝游标、`truesize` 内存放大与 TSO/GSO/GRO 卸载算术；第 3 章推导 Netfilter 五钩子优先级、`nf_conntrack` 利特尔法则容量规划与 `raw` 表 `NOTRACK` 旁路；第 4 章拆解 SYN/Accept 双队列溢出、发包 Qdisc（`fq_codel` / `fq`）与 BQL 防队头膨胀；第 5 章梳理 `SKB_DROP_REASON` 精准追踪、`sysctl` 盲抄反模式与三起真实故障复盘。正在主机上定位丢包，直接翻第 6 章的 13 条自底向上排障 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **单机丢包必须按五道关卡逐层核对增量计数，切忌凭感觉盲调内核参数**。收包侧依次经过网卡 `rx_ring`（满溢计入 `ethtool -S` 的 `rx_missed_errors`）、软中断 backlog 与 NAPI 轮询（超限与预算耗尽分别计入 `/proc/net/softnet_stat` 第 2 列 `dropped` 与第 3 列 `time_squeeze`）[[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)、`nf_conntrack` 状态表（满表计入 `conntrack -S` 的 `drop` 并打印 `table full, dropping packet`）[[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)，最后进入 Socket 全连接队列或接收缓冲（溢出计入 `TcpExtListenOverflows` 或 `TCPRcvPruned`）[[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)；发包侧则经 Qdisc 与 BQL 送入 `tx_ring`。
- **多核收包靠硬件 RSS 绑核先行，盲目扩大 Ring Buffer 会恶化缓存局部性与排队时延**。25G/100G 网卡依靠硬件 Toeplitz 五元组哈希与 MSI-X 独立中断把流量均摊到多个 `rx_ring` [[1]](https://docs.kernel.org/networking/scaling.html)；若未排查单流大象流偏斜或硬中断绑核集中，直接把 `rx_ring` 从 `512` 拉满到 `4096` 帧，不仅挤爆 CPU L3 Cache（DDIO），还会引入数毫秒的主机侧缓冲膨胀。
- **在 25 Gbps / 100 Gbps 节点上，TSO 与 GRO 聚包是保住软中断 CPU 的生命线**。标准 `1500 B` MTU 下，`100 Gbps` 线速意味着每秒 `8127.4 kpps` 的协议栈遍历开销；开启 TSO/GSO 与 GRO 将 `44×MSS`（`64,240 B` 载荷）合并为单个超级 `sk_buff` 后，穿越 IP/TCP 栈的包率骤降至 `184.7 kpps`，开销压低 `97.7%` [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。生产排障严禁在万兆以上节点随手执行 `ethtool -K eth0 gro off`。
- **高并发无状态入口首选 `raw` 表 `NOTRACK` 旁路，必须开 `conntrack` 时严守桶比 `≤ 4`**。按利特尔法则，每秒 `50,000` 条新建短连接、默认驻留 `120 s` 即产生 `6,000,000` 条并发状态（每条约 `320 B`，耗用约 `1,831.1 MiB` 内核不可交换 Slab 内存）；默认 `262,144` 上限仅撑 `5.24 秒` 就会满表丢包，而只扩 `nf_conntrack_max` 不扩 `buckets` 会把哈希桶变成超长链表，引发软中断自旋锁死锁 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html) [[10]](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)。
- **Accept 全连接队列上限由 `min(listen backlog, somaxconn)` 共同卡定，Linux 5.17+ 可用 `SKB_DROP_REASON` 一键抓出内核丢包源码行**。Linux 5.4 将默认 `net.core.somaxconn` 从 `128` 提升至 `4096` [[12]](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)，但应用层 `listen()` 传参过小或 JVM GC 停顿数百毫秒仍会瞬间打爆全连接队列；面对协议栈深处无明显计数器的隐蔽丢包，挂载 `skb:kfree_skb` 追踪点读取 `SKB_DROP_REASON` 枚举可在秒级锁定丢包函数与原因码 [[15]](https://lwn.net/Articles/884104/)。

本文把全书四个核心维度落到 Linux 单机内核收发路径：**连通与寻址**穿透 Netfilter 五钩子、反向路径过滤（`rp_filter`）与本地临时端口池选配；**容量与排队**精确核算 DMA 描述符环、NAPI 轮询配额、`nf_conntrack` 内存水位、Socket 双队列与 BQL 在途字节上限；**故障域与收敛**评估单核软中断打满、状态表满溢或错误 `sysctl` 对整机全部业务容器的级联杀伤；**可观测与护栏**建立从 `ethtool -S`、`softnet_stat`、`conntrack -S`、`ss -lnt` 到 `perf trace -e skb:kfree_skb` 的零盲区定界闭环。

![单机收发包经过五道队列关卡，任一满溢都会静默丢包](assets/05-linux-netstack/fig-01.svg)

| 章节 | 回答的线上问题 | 核心内核机制与参数 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · DMA、多队列与 NAPI | 网卡 `rx_missed_errors` 与单核 `%si` 飙到 100% 怎么拆解？ | `rx_ring`、RSS/RPS/RFS、NAPI `netdev_budget` | `ethtool -g/-S`、`/proc/net/softnet_stat` |
| 第 2 章 · `sk_buff` 与分段卸载 | 为什么小包打爆 `tcp_rmem`？误关 GRO 为何瞬间打挂 100G 节点？ | `sk_buff`、`truesize`、TSO / GSO / GRO | `ethtool -k`、`ss -tm`、`sar -n DEV` |
| 第 3 章 · Netfilter 与 `conntrack` | `nf_conntrack: table full` 怎么算容量、扩哈希桶或无损旁路？ | 五钩子优先级、利特尔法则、桶比、`NOTRACK` | `conntrack -S`、`nft list ruleset` |
| 第 4 章 · Socket 双队列与发包栈 | 应用偶发建连超时 1 s、发包排队抖动如何定位？ | SYN/Accept 队列、`somaxconn`、`fq_codel`、BQL | `ss -lnt`、`nstat -az`、`tc -s qdisc` |
| 第 5–6 章 · 丢包追踪与 Runbook | 计数器不涨但包没了怎么抓？哪些网传 `sysctl` 绝对不能抄？ | `SKB_DROP_REASON`、端口池、13 项排障清单 | `perf trace -e skb:kfree_skb`、`dropwatch` |

## 第 1 章 · 网卡 DMA、多队列分流与 NAPI 轮询决定了单机收包上限

数据包抵达服务器物理网口（见 [NET-01](./01-l2-l3-mtu.md) 的 PCS/MAC 帧校验）后，如果每收一帧都触发一次 CPU 硬中断（Hardware IRQ）并做上下文切换，在 `10 Gbps` 最小帧线速（`14.88 Mpps`）下，每 `67.2 ns` 就会砸来一次中断，单核连保存寄存器现场的时间都不够。现代 Linux 内核依靠**环形 DMA 队列 + 硬件多队列 RSS + NAPI 中断转轮询**三层协同，才能在通用多核 CPU 上跑通 25G/100G 数据面 [[1]](https://docs.kernel.org/networking/scaling.html) [[2]](https://docs.kernel.org/networking/napi.html)。

### 1.1 DMA 描述符环（Ring Buffer）、中断合并与 `rx_missed_errors`

网卡驱动初始化（`ndo_open`）时，会在主机物理内存中为每个收发队列分配一块连续的环形描述符数组，即接收环（`rx_ring`）与发送环（`tx_ring`），常见容量介于 `256` 到 `4096` 帧之间（部分 100G 网卡支持到 `8192`）[[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。驱动预先分配一批空的 `sk_buff`（或页片段 Page Pool），将其物理总线地址写入 `rx_ring` 描述符并通过 PCIe 告知网卡硬件：

1. **无 CPU 介入的 DMA 落盘**：网口 PHY/MAC 收到合法以太网帧并校验 FCS 通过后，网卡 DMA 引擎直接顺着 `rx_ring` 下一个空闲描述符把报文写入主存（在现代 Xeon / EPYC 处理器上，借助 DDIO / Direct Cache Access 技术直接写入对应 NUMA 节点的 L3 Cache，省去访存延迟）[[6]](https://blog.cloudflare.com/how-to-achieve-low-latency-with-10gbps-ethernet/)。
2. **中断合并（Interrupt Coalescing）**：为避免包一落盘就敲响门铃，网卡支持按时间窗口（`rx-usecs`，如 `15–50 μs`）或攒够帧数（`rx-frames`，如 `32–64` 帧）再触发一次 MSI-X 硬中断，许多驱动还提供自适应动态调节（`adaptive-rx`）在低吞吐时压低延迟、高吞吐时压低中断率 [[6]](https://blog.cloudflare.com/how-to-achieve-low-latency-with-10gbps-ethernet/)。
3. **满环漏包现场**：当内核软中断消费 `rx_ring` 的速度赶不上网卡写入速度（例如某核被关中断临界区阻塞，或单流突发打满单核），`rx_ring` 空闲槽位耗尽，后续到达的以太网帧在网卡板载片上 FIFO 缓冲区溢出丢弃，累加进硬件寄存器计数 **`rx_missed_errors`**（Mellanox `mlx5` 驱动中对应 `rx_out_of_buffer`，Intel `ixgbe`/`i40e` 中对应 `rx_missed_errors` 或 `rx_no_dma_resources`）[[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。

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

看到 `rx_missed_errors > 0` 而 `rx_crc_errors == 0` 时，物理光纤与交换机完全无辜——丢包 100% 发生在主机侧内核未来得及取走 `rx_ring` 描述符。但要注意：**不要不问青红皂白直接 `ethtool -G eth0 rx 4096`**。以标准 `1500 B` 帧计，`4096` 个槽位在 `10 Gbps` 线速下可缓存约 `4.9 ms` 数据，但每个接收槽位预分配的 `2 KiB`–`4 KiB` 页块使得单队列工作集膨胀至 `8–16 MiB`，16 个队列叠加即达 `128–256 MiB`，直接冲刷掉 CPU L3 Cache 的 DDIO 命中率，迫使 DMA 退回慢速 DRAM 读写并抬高尾延迟 [[6]](https://blog.cloudflare.com/how-to-achieve-low-latency-with-10gbps-ethernet/)。遇到 `rx_missed_errors` 应先查多队列分流是否偏斜，确属微突发吸收不足再按 `1024 → 2048 → 4096` 阶梯式上调。

### 1.2 硬件 RSS 多队列绑核与软件 RPS / RFS / XPS 补位

单核处理协议栈的能力存在物理天花板（视规则复杂度约为 `0.5–1.5 Mpps`）。要把 25G/100G 流量摊平到多颗 CPU 核心，内核提供了硬件分流（RSS）与软件分流（RPS/RFS）两套机制 [[1]](https://docs.kernel.org/networking/scaling.html)：

- **RSS（Receive Side Scaling，硬件接收端扩展）**：现代 25G / 100G 多队列网卡内置 **Toeplitz 哈希引擎**，对收到的 IPv4/IPv6 包提取四元组 `{SrcIP, DstIP, SrcPort, DstPort}`（或含协议号的五元组）计算 32 位哈希值，取低位查间接映射表（Indirection Table）决定送入 `#0` 到 `#1..N` 中的哪一条硬件 `rx_ring`。每条 `rx_ring` 拥有独立的 MSI-X 中断号，通过 `/proc/irq/<IRQ>/smp_affinity_list` 静态绑定到本网卡所属 PCIe NUMA 节点的独立物理核（关闭乱跳的默认 `irqbalance` 或将其设为网卡队列感知模式），同一条 TCP 流的包始终落入同一队列与同一颗 CPU，既无锁竞争又不乱序 [[1]](https://docs.kernel.org/networking/scaling.html)。
- **RPS（Receive Packet Steering，软件接收包引导）**：当老旧虚拟网卡硬件队列数少于 CPU 核数，或流量外层套了 GRE / IP-in-IP 隧道导致网卡硬件只能按外层固定 IP 哈希把所有流量砸进单个 `rx_ring #0` 时，可在软件层配置 `/sys/class/net/eth0/queues/rx-0/rps_cpus` 掩码。负责 `rx_ring #0` 的 CPU 在软中断早期剥开隧道算出内层五元组哈希，将 `sk_buff` 挂入目标 CPU 的接收积压队列（`input_pkt_queue`，容量上限受 **`net.core.netdev_max_backlog` 控制，默认 `1000`**），并发起核间中断（IPI）唤醒目标核消费 [[1]](https://docs.kernel.org/networking/scaling.html) [[5]](https://docs.kernel.org/networking/ip-sysctl.html)。
- **RFS（Receive Flow Steering）与 aRFS**：普通 RSS/RPS 只保证同一条流固定落在比如 `CPU2`，但如果消费该 Socket 的用户态业务线程此时被内核调度器迁移到了 `CPU9`，就会出现 `CPU2` 跑软中断填缓冲区、`CPU9` 跑 `read()` 跨核拽缓存行的乒乓损耗。RFS 记录每条流最近调用 `recvmsg()` 的应用核编号，动态把该流的后续软中断引导至应用所在核；支持 `ntuple` 流表下发的网卡更可开启硬件加速版 **aRFS**，直接改写网卡流导向规则把包 DMA 到应用核对应的 `rx_ring` [[1]](https://docs.kernel.org/networking/scaling.html)。
- **XPS（Transmit Packet Steering，发送端队列绑定）**：与收包对称，发包路径通过 `/sys/class/net/eth0/queues/tx-<i>/xps_cpus` 将每颗 CPU 固定映射到专属 `tx_ring`，消除多核争抢同一发送队列锁与缓存行失效 [[1]](https://docs.kernel.org/networking/scaling.html)。

![RSS 用硬件哈希分流多队列，NAPI 轮询压低硬中断风暴](assets/05-linux-netstack/fig-02.svg)

需要注意：**在硬件队列充足（如 16 队列配 16 核）且网卡已支持 VXLAN/GENEVE 内层哈希的物理节点上，不要画蛇添足开启全核 RPS**。多余的 RPS 会平白引入一次跨核队列入队与核间中断（IPI）延迟，一旦突发超过默认 `1000` 的 `netdev_max_backlog` 还会触发本不该有的软件丢包 [[1]](https://docs.kernel.org/networking/scaling.html)。

### 1.3 NAPI 轮询预算与 `/proc/net/softnet_stat` 逐列排障

Linux 自 2.6 内核引入 **NAPI（New API）** 解决高包率硬中断风暴，核心思想是「**有包来时先敲一次硬中断唤醒，随后关掉该队列硬中断改为软中断批量轮询，收干净后再重开硬中断**」[[2]](https://docs.kernel.org/networking/napi.html)：

1. 网卡 `rx_ring #0` 收到首批包触发 MSI-X 硬中断，CPU0 执行极简硬中断处理函数：调用 `napi_schedule()` 将该队列的 `napi_struct` 挂入本核 `softnet_data->poll_list` 链表，置位 **`NET_RX_SOFTIRQ`** 软中断标志，并**立即屏蔽该队列的硬件中断寄存器**，整个硬中断上下文耗时不足 `1 μs`。
2. 硬中断退出时（或由内核线程 `ksoftirqd/0` 接手），CPU0 开始执行 `net_rx_action()` 软中断循环，依次调用链表上各队列注册的驱动 `poll()` 方法批量从 `rx_ring` 摘取报文送上协议栈 [[2]](https://docs.kernel.org/networking/napi.html)。
3. 为防止网络洪峰彻底饿死同一颗核上的用户态业务进程，内核给 NAPI 设了严格的双重配额闸门 [[2]](https://docs.kernel.org/networking/napi.html) [[5]](https://docs.kernel.org/networking/ip-sysctl.html)：
   - **单队列单次 `poll` 权重（`weight`）**：驱动注册硬编码上限通常为 **`64` 包**（`NAPI_POLL_WEIGHT = 64`），防止单张高速网卡饿死同核其他队列；若某次 `poll()` 实际收上来的包少于 `64` 个，说明 `rx_ring` 已清空，驱动调用 `napi_complete_done()` 移出轮询链表并重新打开该队列硬中断。
   - **单轮 `NET_RX_SOFTIRQ` 总预算**：受 `net.core.netdev_budget`（**默认 `300` 包**）与 `net.core.netdev_budget_usecs`（**默认 `2000 μs`**，即 `2 ms`）共同限制。只要单轮循环累计收满 `300` 包**或者**耗时触达 `2000 μs`，`net_rx_action()` 必须立刻停手退出，把未收完的队列留给下一轮调度（累计超时过多将唤醒 `ksoftirqd/<cpu>` 内核线程与普通进程公平竞争时间片），同时给本核的 **`time_squeeze` 计数器加 1** [[2]](https://docs.kernel.org/networking/napi.html) [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。

排查软中断瓶颈的黄金数据源是 `/proc/net/softnet_stat`（对应内核源码 `net/core/net-procfs.c` 的 `softnet_seq_show()`）。文件里每一行按顺序对应 `CPU0`、`CPU1`……的 **32 位十六进制无符号整数**累计值 [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)：

```bash
$ awk '{printf "CPU%-2d processed=%-12d dropped=%-8d squeeze=%-8d rps=%-10d\n", NR-1, strtonum("0x"$1), strtonum("0x"$2), strtonum("0x"$3), strtonum("0x"$10)}' /proc/net/softnet_stat
CPU0  processed=2849102341   dropped=0        squeeze=418920   rps=0
CPU1  processed=39102488     dropped=12054    squeeze=18       rps=38910220
CPU2  processed=41209331     dropped=0        squeeze=12       rps=0
```

对照内核源码列定义与处置策略（如下表所示）：**第 1 列 `processed`** 是该核累计处理的帧数，对比各核差值能一眼抓出单流热点或绑核错配；**第 2 列 `dropped`** 统计因超过 `net.core.netdev_max_backlog`（默认 `1000`）而在入队阶段被直接丢弃的包（开启 RPS 或 Loopback 本机高并发通信时最易暴涨，需将 `netdev_max_backlog` 调至 `16384`）；**第 3 列 `time_squeeze`** 持续快涨代表默认 `300` 包或 `2000 μs` 预算频繁截断收包轮询，若紧接着引发网卡侧 `rx_missed_errors`，可将 `net.core.netdev_budget` 上调至 `600`、`netdev_budget_usecs` 调至 `4000–8000`；**第 10 列 `received_rps`** 记录该核被跨核 IPI 唤醒的次数 [[7]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)。

![三组内核计数器精准区分网卡漏包与软中断饥饿](assets/05-linux-netstack/fig-03.svg)

## 第 2 章 · `sk_buff` 内存布局与分段聚包卸载把高速包率压低 97.7%

数据包脱离网卡驱动进入通用协议栈后，全程封装在 Linux 网络子系统最核心的元数据容器 **`struct sk_buff`（Socket Buffer，简称 SKB）** 之中 [[3]](https://docs.kernel.org/networking/skbuff.html)。理解 `sk_buff` 的四指针游标、`truesize` 核算口径（即缓冲区配额折算体积）与 TSO/GSO/GRO 分段卸载算术，才能解释为何几百字节的小包会瞬间撑爆数兆接收窗口，以及为何关闭网卡卸载会让 100G 服务器当场瘫痪。

### 2.1 `struct sk_buff` 零拷贝游标、分页片段与 `truesize` 内存放大

如果协议栈每跨一层（TCP → IP → Ethernet，或反向剥离）都要 `kmalloc()` 新内存并 `memcpy()` 整包载荷，CPU 内存带宽早已被拷贝吸干。Linux `sk_buff` 把「控制结构头（约 `232–256 B`，分配自 `skbuff_head_cache` Slab）」与「线性数据区 + 非线性分页区」解耦，用四个游标指针实现协议头零拷贝推拉 [[3]](https://docs.kernel.org/networking/skbuff.html)：

- **四指针游标（`head` / `data` / `tail` / `end`）**：`head` 与 `end` 卡定整块线性数据缓冲区的物理起止边界；`data` 与 `tail` 卡定当前有效报文内容的起止位置。发包时内核在头部预留充足 `headroom`（如 `MAX_TCP_HEADER`，涵盖 TCP + IP + VXLAN + 二层头空间），从传输层往下走只需调用 `skb_push()` 把 `data` 指针向前移动几十字节填入外层头；收包往上走只需调用 `skb_pull()` 把 `data` 指针向后推跳过外层头，**全程零字节载荷拷贝** [[3]](https://docs.kernel.org/networking/skbuff.html)。
- **`skb_shared_info` 与非线性分页片段（Scatter-Gather I/O）**：紧贴在线性区 `end` 指针末尾存放着 `struct skb_shared_info` 结构，内含 `nr_frags` 个物理页片段描述符（`skb_frag_t`，常规上限 `MAX_SKB_FRAGS = 17`）与 `frag_list` 链表指针 [[3]](https://docs.kernel.org/networking/skbuff.html)。应用层调用 `sendfile()` 或大块 `write()` 时，内核无需把几十 KiB 文件页拼进连续线性内存，直接把 Page Cache 物理页引用挂进 `frags[]` 数组，交由支持分散-聚集 DMA（`NETIF_F_SG`）的网卡按链表顺序从不同物理页直接读取组装上链。
- **`skb->truesize` 内存放大陷阱**：Socket 接收缓冲区（`sk_rmem_alloc` 对比 `tcp_rmem` 上限）扣减配额时，并非只扣有效载荷字节数 `skb->len`，而是按该包实际占用的内核总内存 **`skb->truesize`**（含 `sizeof(struct sk_buff)` 控制头、`skb_shared_info` 以及预分配内存页块对齐体积）计费 [[3]](https://docs.kernel.org/networking/skbuff.html)。极端场景下，对端高频发送仅含 `64 B` 有效载荷的微小 TCP 段，而网卡驱动为每帧独占了一个 `2,048 B` 或 `4,096 B` 的页片段，此时 `len / truesize` 比率暴跌至 `1.5%–3%`：`6 MiB` 的 `tcp_rmem` 上限实际上装入不到 `150 KiB` 真实业务数据就会判定缓冲区满溢，触发内核代价高昂的合并整理（`tcp_collapse`）甚至直接丢弃新包（`TCPRcvPruned` / `TcpExtPruneCalled` 暴涨，呼应 [NET-03](./03-tcp-congestion.md) 的窗口坍缩排障）。

### 2.2 TSO / GSO / GRO 分段聚包卸载：跨越 100 Gbps 的包率算术

在协议栈软件路径中，CPU 开销主要与**每秒穿栈的 `sk_buff` 个数（pps）**成正比（查路由 FIB、过 Netfilter 规则、拿 Socket 锁全是按包执行），而非与每包字节数成正比 [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。我们来算清标准 `1500 B` 以太网 MTU 下关闭与开启卸载的包率悬殊：

- **关闭卸载（逐帧穿栈）**：单个以太网满载帧在线路上的物理占用为 **`1538 B`**（`1500 B` IP 包 + `14 B` 以太网头 + `4 B` FCS + `8 B` 前导码/帧起始符 + `12 B` 帧间间隙 IFG，见 [NET-01](./01-l2-l3-mtu.md)），即每帧占 $`1538 \times 8 = 12,304\text{ bits}`$，内部携带 **`1460 B`** TCP 有效载荷（`1×MSS`）。
  - 在 **`10 Gbps`** 线速下：协议栈每秒需处理 $`10 \times 10^9 / 12,304 \approx \mathbf{812.7\text{ kpps}}`$；
  - 在 **`25 Gbps`** 线速下：飙升至 **`2031.9 kpps`**；
  - 在 **`100 Gbps`** 线速下：高达 **`8127.4 kpps`**（每 `123 ns` 就要完整走一遍 TCP/IP + Netfilter 栈）！
- **开启 TSO / GSO / GRO（`44×MSS` 超级包穿栈）**：Linux TCP 栈构造或合并单个最大约 `64 KiB` 的超级报文——扣除 `40 B`（或含时间戳 `52 B`）TCP/IP 头后，恰好装入 **`44×MSS`（`44 × 1460 B = 64,240 B` 载荷）** [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。原本需要走 44 趟协议栈的数据合并为 1 个 `sk_buff` 一次性穿过路由、防火墙与传输层，穿过协议栈的包率直接除以 `44`（压低 $`1 - 1/44 = \mathbf{97.7\%}`$）：
  - **`10 Gbps`** 线速下仅需 **`18.5 kpps`**；
  - **`25 Gbps`** 线速下仅需 **`46.2 kpps`**；
  - **`100 Gbps`** 线速下仅需 **`184.7 kpps`**，单颗现代 CPU 核心即可轻松跑满单流 100G！

![TSO 与 GRO 聚包把协议栈遍历包率压低 97.7%](assets/05-linux-netstack/fig-04.svg)

这组卸载特性在收发两侧分工严密（通过 `ethtool -k eth0` 查看）[[4]](https://docs.kernel.org/networking/segmentation-offloads.html)：

1. **TSO（TCP Segmentation Offload，`tx-tcp-segmentation`）**：发包时 TCP 层直接下发 `64,240 B` 载荷的超级 `sk_buff`，一路原封不动穿过 IP、Netfilter 与 Qdisc，直达网卡 DMA；由**网卡硬件**按 `1460 B` MSS 自动切分为 44 个独立以太网帧，逐帧递增 IP ID、TCP 序列号并重算硬件校验和（依赖 `tx-checksumming` 开启）。
2. **GSO（Generic Segmentation Offload，`generic-segmentation-offload`）**：纯软件推迟切包兜底。若底层虚拟设备（如早期容器 `veth` 或特定 UDP/隧道协议）不支持硬件 TSO，内核仍然允许超级包一路免切分穿过整个上层协议栈，**推迟到进入网卡驱动 `ndo_start_xmit` 前的最后一刻**再由软件切分，照样省掉上层 43 次路由与防火墙遍历；Linux 4.18+ 更引入 `UDP_SEGMENT`（UDP GSO）让用户态 QUIC（见 [NET-04](./04-udp-quic-dns-tls.md)）共享同等加速 [[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。
3. **GRO（Generic Receive Offload，`generic-receive-offload`）vs LRO（Large Receive Offload）**：早期硬件 LRO 合并规则过于粗暴，会抹掉包头细微差异（如不同 ECN 标志或 IP 选项），一旦宿主机开启 IP 转发或做网桥/容器宿主机就会破坏端到端透明性导致校验失败。Linux 设计了**纯软件但极其严谨的 GRO**，在 NAPI `napi_gro_receive()` 阶段仅当五元组、序列号连续性、TCP 标志位、TTL 与时间戳完全无损可逆时才合并进同一个超级 `sk_buff`（即使后续需要转发，GSO 也能按原样无损还原切包）[[4]](https://docs.kernel.org/networking/segmentation-offloads.html)。

**排障边界警示**：首先，在启用 GRO/TSO 的机器上跑 `tcpdump -ni eth0`，抓包点（`AF_PACKET` 钩子）位于网卡硬件分段之前、软件 GRO 合并之后，因此抓出 `length 64294` 甚至超过 `1500 B` MTU 的巨型包纯属正常现象，切勿误判为对端发出了违规 Jumbo Frame；其次，仅当怀疑某款网卡固件在特定隧道封装下存在 TSO 硬件切包校验和 Bug（导致对端 `TCPChecksumErrors` 涨）时，才可临时用 `ethtool -K eth0 tso off` 验证，**在 25G/100G 生产节点上严禁敲 `gro off`**，否则瞬间暴涨 44 倍的包率会直接把软中断顶满 100% 触发雪崩丢包。

## 第 3 章 · Netfilter 五钩子与 `nf_conntrack` 状态表决定了有状态转发上限

穿过二层与 GRO 聚包的 `sk_buff` 进入三层 `ip_rcv()` 后，立刻迎头撞上单机网络栈最常引发大规模生产雪崩的子系统——**Netfilter 框架与 `nf_conntrack` 连接跟踪状态表** [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html) [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。无论底层规则用传统 `iptables` 还是现代 `nftables` 编写，只要宿主机加载了有状态匹配规则（如 `-m conntrack --ctstate`、Docker / Kubernetes `kube-proxy` NAT 规则或主机安全组），每一个经过机器的包都必须去全局连接跟踪表登记与查验。

### 3.1 Netfilter 五钩子拓扑与钩子优先级流水线

Linux 内核在 IPv4/IPv6 协议栈的关键分岔口埋设了 **5 个标准 Netfilter 钩子点（Hooks）** [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html)：

1. **`NF_INET_PRE_ROUTING`（`PREROUTING`）**：数据包刚通过 IP 头基本校验、**尚未查询路由 FIB 表之前**触发，用于目标地址转换（DNAT）或早期免跟踪打标；
2. **`NF_INET_LOCAL_IN`（`INPUT`）**：查询 FIB 后判定目标 IP 属于本机，送往传输层 TCP/UDP 之前触发，是主机入向安全策略的主阵地；
3. **`NF_INET_FORWARD`（`FORWARD`）**：查询 FIB 后判定目标 IP 非本机且开启了 `ip_forward=1`，跨网卡路由转发途中触发；
4. **`NF_INET_LOCAL_OUT`（`OUTPUT`）**：本机进程发出的报文刚离开传输层、完成初步选路后触发；
5. **`NF_INET_POST_ROUTING`（`POSTROUTING`）**：无论本机发出还是跨网转发，在最终离开三层交由邻居子系统（ARP/NDP）与网卡驱动前触发，用于源地址转换（SNAT / `MASQUERADE`）。

在**同一个钩子点**内部，不同功能模块按内核预定义的整数**优先级（Priority，数值越小越先执行）**串行调用 [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html)：

| 优先级数值 | 传统表名 / 内核模块 | 挂载钩子点 | 核心职责与线上影响 |
|---|---|---|---|
| **`-300`** | `raw` | `PREROUTING`、`OUTPUT` | **唯一赶在 `conntrack` 之前执行的钩子**，用于打 `NOTRACK` 标记旁路连接跟踪 |
| **`-200`** | `nf_conntrack_in` | `PREROUTING`、`OUTPUT` | 提取五元组查找全局连接哈希表；未命中则分配新未确认 `nf_conn` 实例 |
| **`-150`** | `mangle` | 全部 5 个钩子 | 修改 DSCP / TOS、TTL 或打内核路由标记 `fwmark`（配合策略路由，见 [NET-02](./02-ip-routing-ecmp.md)） |
| **`-100`** | `nat`（DNAT） | `PREROUTING`、`OUTPUT` | 首包匹配时改写目的 IP/端口，结果缓存在 `nf_conn` 中供后续包直接复用 |
| **`0`** | `filter` | `INPUT`、`FORWARD`、`OUTPUT` | 执行 `ACCEPT` / `DROP` / `REJECT` 访问控制过滤 |
| **`+100`** | `nat`（SNAT） | `POSTROUTING`、`INPUT` | 首包匹配时改写源 IP/端口（如容器出公网 `MASQUERADE`） |
| **`INT_MAX`** | `nf_conntrack_confirm` | `INPUT`、`POSTROUTING` | 仅当报文未被前面任何 `filter` 规则丢弃时，才正式将新建 `nf_conn` **插入全局哈希表提交** |

![Netfilter 五钩子串联转发，NOTRACK 可旁路连接跟踪](assets/05-linux-netstack/fig-05.svg)

看懂这张优先级表，就能明白两个极其重要的工程事实：第一，`nat` 表之所以只看每条连接的首包，全仰仗 `-200` 优先级的 `conntrack` 把首包地址转换映射记在状态项里自动作用到后续双向报文；第二，新建连接在 `PREROUTING(-200)` 只是先从 Slab 池分配临时结构，直到走完规则过滤抵达 `INPUT` 或 `POSTROUTING` 最末尾（`INT_MAX = 2147483647`）才执行 `nf_conntrack_confirm()` 加锁插入全局哈希表——这也正是高并发 UDP（如 DNS 并发双栈查询）发生并发插入冲突丢包（`insert_failed`）的源码现场 [[10]](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)。

### 3.2 `nf_conntrack` 利特尔法则算术、哈希桶比红线与 `NOTRACK` 旁路

`nf_conntrack` 在内核内存中维护一张全局哈希表：表头是由 **`nf_conntrack_buckets`** 个双向链表头组成的数组，表内最多容纳 **`nf_conntrack_max`** 条连接状态项（`struct nf_conn`，含扩展区每条占用约 **`320 B`** 不可交换的内核 Slab 内存）[[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。一旦当前活跃条目数触顶 `nf_conntrack_max`，且无法驱逐旧连接（`early_drop`）时，新到达的首包将被直接静默丢弃，内核环形日志刷出经典的故障告警：

```text
nf_conntrack: nf_conntrack: table full, dropping packet
```

容量规划严禁用拍脑袋试错，必须使用排队论的**利特尔法则（Little's Law）**精确核定稳态水位：设节点每秒新建连接速率为 $`\lambda`$（条/秒），每条连接在状态表中的平均驻留超时时间为 $`W`$（秒），则稳态并发跟踪条目数 $`N`$ 与所需 Slab 内存 $`M`$ 为：

$$N = \lambda \times W, \qquad M = N \times 320\text{ B}$$

注意 Linux 默认的 TCP 状态表超时参数往往远长于业务直觉 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)：`net.netfilter.nf_conntrack_tcp_timeout_established` 默认高达 **`432000` 秒（整整 5 天！）**——如果大批移动客户端直接断网失联而未发 `FIN`/`RST`，死连接会在表里白占 5 天槽位；`nf_conntrack_tcp_timeout_time_wait` 默认则为 **`120` 秒**。

我们以一台承受**每秒 `50,000` 条新建短连接（$`\lambda = 50,000\text{ flows/s}`$）、平均驻留 `120` 秒（$`W = 120\text{ s}`$）**的高并发网关或 NAT 宿主机为例，调用本书 `tools/arith.py` 复算（见 [NET-22](./22-network-arithmetic.md)）：

```bash
$ python3 tools/arith.py conntrack 50000 120 320
entries 6,000,000, slab memory 1,831.1 MiB
```

稳态下该节点始终驻留着 **`6,000,000` 条活跃流**，稳态占用约 **`1,831.1 MiB`** 内核内存！对照下面三种工程配置的线上命运：

1. **方案 ① 默认小表硬扛（必炸）**：64 GiB 级通用宿主机上，内核按内存页推算的默认 `nf_conntrack_max` 常为 **`262,144`**，对应默认哈希桶数 `nf_conntrack_buckets` 为 **`65,536`**（桶比 **`4:1`**，满表约占 **`80.0 MiB`** 内存）[[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。面对每秒 `50,000` 条新建洪峰，仅需 $`262,144 / 50,000 \approx \mathbf{5.24\text{ 秒}}`$ 整张状态表即被彻底灌满，后续新建连接无差别随机超时！
2. **方案 ② 等比扩表与哈希桶（有状态 NAT / K8s 节点标准解法）**：若节点确实承担有状态 SNAT/DNAT（如 Kubernetes `kube-proxy` 节点或 VPC NAT 网关，见 [NET-15](./15-k8s-service-ebpf.md)），为承载 `6,000,000` 条稳态流并预留突发缓冲，需将 `net.netfilter.nf_conntrack_max` 上调至 **`8,388,608`**（$`2^{23}`$，稳态 `6,000,000` 条占用约 **`1,831.1 MiB`**），同时将已断连等待回收的超时收紧（如将 `tcp_timeout_established` 从 5 天收敛至 `1200–3600 s`、`tcp_timeout_time_wait` 降至 `30–60 s`）。**最致命的红线是哈希桶比（$`\text{nf\_conntrack\_max} / \text{nf\_conntrack\_buckets}`$）绝不能超过 `4`**：上调 `max` 至 `8,388,608` 时，**必须同步把 `nf_conntrack_buckets`（或 `/sys/module/nf_conntrack/parameters/hashsize`）调大至 `2,097,152`（维持 `4:1` 桶比）** [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)！线上无数团队只改 `/etc/sysctl.conf` 里的 `nf_conntrack_max = 8388608` 却漏改只读 sysctl 之外的模块参数 `hashsize`，导致 `8,388,608` 条连接挤在默认的 `65,536` 个桶里，平均每个桶拖着 **`128` 个节点**的超长链表——每收一个包都要在软中断里顺着百余个指针逐一比对五元组，哈希重查计数 `search_restart` 狂飙，CPU 软中断瞬间锁死 100%！
3. **方案 ③ `raw` 表 `NOTRACK` 旁路（无状态前端首选）**：对于四层/七层反向代理（Nginx / Envoy）、静态 CDN 边缘节点、权威 DNS 服务器或 BGP 路由器，服务本身完全不需要内核替它做 NAT 或状态防火墙。最彻底的解法是在优先级 `-300` 的 **`raw` 表**对业务端口双向上打 **`NOTRACK`** 标记 [[8]](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html) [[10]](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)：数据包抵达 `-200` 的 `conntrack` 钩子时见到免跟踪标记直接放行，跟踪条目数为 **`0`（跳过跟踪）**，不占全局哈希桶、零自旋锁竞争、新增内存开销 **`0 MiB`**！

![无状态前端用 NOTRACK 旁路，有状态节点桶比不超 4](assets/05-linux-netstack/fig-06.svg)

在生产无状态入口配置 `NOTRACK` 时，务必**成对放行入向目的端口与出向源端口**，同时在 `filter` 表显式放行 `UNTRACKED` 状态报文（否则默认依赖 `ESTABLISHED` 放行的主机防火墙会把旁路包误杀拦截）：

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

注意两条运维保命铁律：第一，排查状态表水位只敲 `conntrack -C`（瞬间读原子计数）与 `conntrack -S`（按核读统计），**严禁在数百万条连接的生产机上直接敲 `conntrack -L` 导出全表**，持锁序列化几百万条连接会让软中断瞬间卡顿数百毫秒引发全机断流；第二，观察 `conntrack -S` 中若 `drop` 大于 `0` 是表容量不足，`search_restart` 高速增长是桶比过大或锁冲突，而 `insert_failed` 增长则代表并发 UDP（如容器同源端口并发发 A 与 AAAA DNS 请求）在 `confirm` 阶段撞上 SNAT 映射竞态被丢弃 [[10]](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)（云原生场景根治方案见 [NET-17](./17-netpol-ebpf-observability.md)）。

## 第 4 章 · Socket 握手双队列与发包 Qdisc/BQL 控制应用边界排队

当报文顺利闯过网卡 DMA、NAPI 与 Netfilter 抵达传输层与用户态交界处时，收包侧最大的隐患转移到了**监听套接字的握手双队列与应用消费速度失配**；而在反向发包侧，数据包从 Socket 落入网卡 `tx_ring` 前还要经过 **Qdisc 流量控制层与字节队列限制（BQL）** 的节流调度。

### 4.1 监听套接字 SYN 半连接队列与 Accept 全连接队列溢出机制

如 [NET-03](./03-tcp-congestion.md) 所述，服务端进程对监听 FD 调用 `listen(fd, backlog)` 后，内核为该 `LISTEN` 套接字维护两个职责截然不同的队列 [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)：

![握手分驻半连接与全连接队列，应用卡顿直接触发溢出](assets/05-linux-netstack/fig-07.svg)

沿着上图 6 步握手入队时序逐帧拆解内核源码路径：

1. **客户端发 `SYN` 入半连接队列（第 1–2 步）**：服务端 `tcp_conn_request()` 收到 `SYN`，分配一个仅占约 `304 B` 的轻量级 `struct request_sock` 挂入 **SYN 半连接队列（`icsk_accept_queue.syn_table`）**，回传 `SYN+ACK`。半连接队列的有效深度受 `net.ipv4.tcp_max_syn_backlog`、`net.core.somaxconn` 与应用 `backlog` 共同制约 [[5]](https://docs.kernel.org/networking/ip-sysctl.html) [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。若突发洪峰塞满半连接队列：开启 `net.ipv4.tcp_syncookies = 1`（生产默认必开）时，内核无需分配内存入队，直接用密码学哈希把 MSS 等参数编码进初始序列号返回 Cookie（触发 `TcpExtSyncookiesSent` 计数）；若人为关掉了 `tcp_syncookies`，内核则直接丢弃 `SYN` 并累加 `TcpExtListenDrops` [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)。
2. **客户端回 `ACK` 晋升全连接队列（第 3–4 步）**：客户端第三步 `ACK` 到达后，服务端 `tcp_v4_syn_recv_sock()` 校验通过，从半连接队列摘除 `request_sock`，分配完整的重量级 `struct sock` 控制块，将其挂入 **Accept 全连接队列**尾部，唤醒阻塞在 `epoll_wait()` / `accept()` 上的用户态工作线程。
3. **全连接队列满溢静默丢 `ACK`（第 5–6 步）**：Accept 全连接队列的真实硬上限严格遵循木桶短板公式：

$$\text{AcceptQueue}_{\max} = \min\big(\text{listen}(\text{backlog}),\ \text{net.core.somaxconn}\big)$$

在 Linux 5.4 之前，`net.core.somaxconn` 的历史默认值仅有区区 **`128`**，直到 2019 年 Eric Dumazet 在 **Linux 5.4 Commit `19f92a030ca6`** 中才将其默认提升至 **`4096`** [[12]](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)。线上极易踩中的坑是「**只改内核不改应用，或只改应用不改容器 Namespace**」：第一，Python Gunicorn 默认 `backlog` 曾为 `2048`、Java Tomcat / Spring Boot 默认 `acceptCount` 常为 `100`、C/C++ 自研服务常随手写 `listen(fd, 128)`——只要代码里传了 `128`，哪怕宿主机 `somaxconn = 65535`，全连接队列上限依然死死卡在 `128`；第二，`net.core.somaxconn` 是 **Network Namespace 隔离参数**（见 [NET-14](./14-container-cni.md)），改了宿主机 `/etc/sysctl.conf` 对已经启动的业务 Pod 完全无效！

一旦用户态进程发生 `200 ms` 的 JVM Full GC 停顿、Go 协程调度饥饿或 CPU 限流（CFS Throttling）没能及时调用第 6 步 `accept()` 取走连接，每秒仅 `1,000` 次新建请求在 `0.2 s` 内就会灌进 `200` 条就绪连接，瞬间撑爆 `128` 槽位的 Accept 队列。此时默认 `net.ipv4.tcp_abort_on_overflow = 0` 下，内核**直接丢弃客户端发来的第三步 `ACK`**，并同时累加 **`TcpExtListenOverflows`** 与 `TcpExtListenDrops` [[11]](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)（千万不要听信偏方把 `tcp_abort_on_overflow` 改成 `1`，设为 `1` 会在瞬时毛刺时直接向客户端狂发 `RST` 导致业务直接报错 `Connection reset by peer`，设为 `0` 则允许服务端在 `1 s` 后重传 `SYN+ACK` 让连接在 GC 恢复后平滑自愈）。

排查队列积压时，切记 `ss -nt` 与 `ss -lnt` 的两列含义随套接字状态完全反转：

| 套接字状态 | `ss` 命令 | `Recv-Q` 真实内核含义 | `Send-Q` 真实内核含义 | 异常告警判据 |
|---|---|---|---|---|
| **`LISTEN`** | `ss -lnt` | **当前 Accept 全连接队列积压未 `accept()` 的连接数** | **该监听套接字生效的 Accept 队列最大上限** `min(backlog, somaxconn)` | `Recv-Q >= Send-Q`（正在溢出）或 `Send-Q` 仍显示 `128` |
| **`ESTABLISHED`** | `ss -nt` | 内核已收妥并回 `ACK`、但用户态进程尚未 `read()` 取走的字节数 | 用户态已 `write()` 提交内核、但尚未收到对端 `ACK` 确认的字节数 | 本端 `Recv-Q` 长期高企说明本机应用消费卡死 |

### 4.2 发包栈 Qdisc（`fq_codel` / `fq`）与字节队列限制（BQL）防队头膨胀

把视角切到反向发包路径：应用调用 `send()` / `write()` 后，TCP 层封装分段（或构造 `64,240 B` TSO 超级包），穿过 `ip_local_out()` 路由查找与 `POSTROUTING` 钩子，最终调用 `dev_queue_xmit()` 进入网卡驱动前的最后一道软件调度关卡——**Linux 流量控制层（Traffic Control，Qdisc）** [[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

如果发包不经公平调度而全部塞进单一先进先出队列（早期默认的 `pfifo_fast`，深度受网卡 `txqueuelen` 控制，默认 **`1000` 包**），就会引发经典的**本机队头阻塞与缓冲膨胀（Bufferbloat）**：后台一个备份进程发起单流大文件传输，瞬间把 `1000` 个满载包（若含 TSO 更可达数十兆字节）塞满发送队列，此时同一台机器上的在线微服务发出的一个 `200 B` RPC 响应或 SSH 敲键包只能排在第 `1001` 位干等十几毫秒。现代生产环境按场景精确匹配三类 Qdisc [[5]](https://docs.kernel.org/networking/ip-sysctl.html) [[14]](https://datatracker.ietf.org/doc/html/rfc8290)：

- **`fq_codel`（Flow Queue CoDel，RFC 8290，主流发行版物理网卡默认）**：先按报文五元组哈希随机分流到 `1024` 个独立子队列做随机公平轮询（Stochastic Fair Queueing），让稀疏小包流（RPC、DNS、心跳、SSH）天然绕开大象流队列**零等待插队发出**；再对每个子队列独立运行 CoDel 主动队列管理算法，跟踪包在队列中的驻留时长（默认目标 `target = 5 ms`，观察窗口 `interval = 100 ms`），一旦某条大象流持续驻留超时即精准标记 ECN 或早丢包通知发送端降窗 [[14]](https://datatracker.ietf.org/doc/html/rfc8290)。
- **`fq`（Fair Queue with Pacing，启用 BBR 节点必配）**：专为 TCP 协议栈层面的高精度步调发包（Earliest Departure Time，`EDT` 时间戳模型）打造，维护每条 TCP 流红黑树定时器，把原本微秒级扎堆喷射的突发窗口均匀摊平到整个 RTT 周期内平滑送出，从源头消除下游浅缓冲交换机微突发丢包（详见 [NET-03](./03-tcp-congestion.md) 与 [NET-09](./09-microburst-kernel-bypass.md)）。
- **`noqueue`（纯软件虚拟接口默认）**：`lo` 回环口、容器 `veth pair`、VLAN 子接口与 Bond/Bridge 逻辑口本身没有底层物理波特率瓶颈，直接采用 `noqueue` 零排队直通底层物理网卡 Qdisc，省去无谓的二次入队锁开销 [[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

然而，光有聪明的 Qdisc 还不算完：如果网卡驱动一股脑把 Qdisc 里的包全部抽空塞进底层 `tx_ring`（例如 `4096` 深度的硬件发送环），由于网卡硬件 `tx_ring` 是纯粹愚蠢的 FIFO 死队列，一旦包进了 `tx_ring`，上层 `fq_codel` 就彻底丧失了重新排序让小包插队的能力！为此，Linux 3.3 引入了极其精妙的 **BQL（Byte Queue Limits，字节队列限制）** 算法 [[13]](https://lwn.net/Articles/454390/)：

1. 驱动每次把包写入 `tx_ring` 时调用 `netdev_tx_sent_queue(pkts, bytes)` 累加硬件在途未发完字节数；网卡发完一批包触发 `NET_TX_SOFTIRQ` 清理完成中断时，调用 `netdev_tx_completed_queue()` 扣减字节数。
2. BQL 自动反馈调节一个动态阈值 `limit`（在 `10 Gbps` 网卡上通常自动收敛在 `64 KiB`–`512 KiB` 之间，仅够维持 PCIe 与 MAC 流水线不断流）：一旦硬件在途字节数触达 `limit`，BQL 立即调用 `netif_tx_stop_queue()` 暂停向 `tx_ring` 灌包，**迫使多余待发包全部留在上层聪明的 `fq_codel` / `fq` 队列里接受公平调度与 CoDel 控时** [[13]](https://lwn.net/Articles/454390/)！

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

判读指标时：少量的 `requeues`（从 Qdisc 出队后发现网卡硬件发送锁忙或 BQL 满而重新退回队列首部）属高并发正常现象；但若 **`dropped`** 或 **`drop_overlimit`** 持续增长，则说明网卡物理出口带宽已被彻底打满，或流量突发冲破了 Qdisc 队列上限（如默认 `pfifo_fast` 下 `txqueuelen=1000` 过小，可通过 `ip link set eth0 txqueuelen 10000` 或切换为 `fq_codel` / `fq` 化解）[[18]](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)。

## 第 5 章 · `SKB_DROP_REASON` 精准追踪、`sysctl` 盲抄陷阱与真实故障复盘

把前四章的收发路径拼成一张完整的五层协议栈切面图，就能看清 Linux 网络排障的核心方法论：**每一层队列或过滤器的静默丢包，都在内核里留有唯一对应的统计探针；当静态计数器仍不足以区分复杂协议分支时，内核追踪点可以直接抓出丢包源码现场**。

### 5.1 五层可观测性全景图与 Linux 5.17+ `SKB_DROP_REASON` 革命

下图自底向上串联了网卡驱动与 DMA 层、流量控制与软中断层、Netfilter 状态层、传输与路由转发层、应用与 Socket 缓冲层共五层边界，并在右侧标注了逐层定界的首选工具链：

![收发栈五层一一对应观测探针与丢包计数器](assets/05-linux-netstack/fig-08.svg)

在 Linux 5.17 之前，定位「网卡与 `softnet_stat` 均无丢包，但 `tcpdump` 抓到的入向包没有进入 Socket」是一件极其痛苦的苦差事：整个内核网络栈有上千个异常检查分支（校验和错误、反向路径过滤 `rp_filter`、头长度非法、无匹配路由、Netfilter `DROP`、时间戳 PAWS 拒绝、Socket 缓冲满），但它们最终全都调用同一个销毁函数 `kfree_skb(skb)` [[15]](https://lwn.net/Articles/884104/)。即便运维人员动用 `dropwatch -l kas` 或挂载 `kprobe:kfree_skb` 拿到调用栈指令偏移（例如 `tcp_v4_rcv+0x21c`），往往还要拉取同版本 `vmlinux` 调试符号逐行反汇编，才能搞明白究竟命中了该函数里的哪一个 `goto discard_it` 分支。

2022 年随 **Linux 5.17+** 合入主线的 **`SKB_DROP_REASON` 机制**（见 LWN 884104 报道）彻底终结了黑盒猜谜 [[15]](https://lwn.net/Articles/884104/)：内核开发者将原本无差别的 `kfree_skb(skb)` 全面重构为 `kfree_skb_reason(skb, reason)`，维护了一套语义极其精确的枚举类型 `enum skb_drop_reason`（在 Linux 6.x 中已细化超过 80 种具体原因，正常消费释放标记为 `SKB_CONSUMED` 不触发丢包告警）。在 Linux 5.17+（如 Ubuntu 22.04 HWE / 24.04、Debian 12、RHEL 9 新内核）生产节点上，无需安装任何第三方内核模块，直接用 `perf`、`dropwatch` 或一行 `bpftrace` 即可秒级抓获静默丢包真凶：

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
 TcpExtTCPRcvPruned              0                  0.0
```

常见高频枚举码一眼即懂：`IP_RPFILTER` 代表被 `rp_filter` 反向路径校验丢弃；`NETFILTER_DROP` 代表被 `iptables`/`nftables` 规则或 `conntrack` 拦截；`SOCKET_RCVBUFF` 代表套接字接收缓冲区超限；`TCP_CSUM` / `UDP_CSUM` 代表四层校验和损坏；`PKT_TOO_SMALL` 或 `IP_INHDR` 代表二三层畸形包 [[15]](https://lwn.net/Articles/884104/)（进入容器多命名空间与 CNI 复杂转发后，还可叠加基于 eBPF 的 `pwru` 追踪跨网桥/veth 全轨迹，详见 [NET-17](./17-netpol-ebpf-observability.md)）。

### 5.2 五大网传 `sysctl` 盲抄反模式（Cargo-Cult Tuning Traps）

线上至少一半离奇的单机网络故障，源自工程师未经核算直接从十几年前的博客复制粘贴一整段「Linux 高并发内核调优模板」。以下五条反模式必须从生产基线配置库中彻底拉黑：

1. **盲抄已死参数 `tcp_tw_recycle = 1` 或乱关 `tcp_timestamps = 0`**：早期网传模板习惯同时开启 `tcp_tw_recycle = 1` 与 `tcp_timestamps = 1` 来快速回收 `TIME_WAIT`。其致命缺陷在于开启后内核会按「源 IP」缓存最近一次 TCP 时间戳并启动严格 PAWS 校验——当成百上千名办公网员工或 4G/5G 手机用户经过同一个运营商 CGNAT 公网 IP 访问服务端时，不同设备时钟启动偏移各异，时间戳偏小的用户发来的 `SYN` 包会被服务端静默丢弃（计入 `PAWSPassive`），造成大面积随机连不上网（Linux 4.12 已彻底从源码删除 `tcp_tw_recycle`）[[17]](https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux)。反过来，另一些人为了规避该问题而粗暴设置 `net.ipv4.tcp_timestamps = 0`，结果直接连带废掉了安全的出向端口复用 `tcp_tw_reuse = 1`、10G/100G 防序列号回绕保护以及精确 RTT 采样 [[5]](https://docs.kernel.org/networking/ip-sysctl.html)！**正确基线**：保持 `tcp_timestamps = 1`，并在高并发出向节点配对开启 `tcp_tw_reuse = 1`。
2. **多网卡或非对称路由节点开启严格反向路径校验 `rp_filter = 1`**：`net.ipv4.conf.*.rp_filter` 用于校验「如果本机给这个入向包的源 IP 回包，选出的出口网卡是否就是刚才收到它的这张网卡」[[5]](https://docs.kernel.org/networking/ip-sysctl.html)。许多安全加固脚本无脑刷入 `rp_filter = 1`（严格模式），注意内核实际生效值取 `max(conf.all.rp_filter, conf.<iface>.rp_filter)`！一旦服务器拥有管理口 + 业务口双网卡、跑 BGP ECMP 非对称选路（见 [NET-02](./02-ip-routing-ecmp.md)）或运行容器跨节点直接路由，入包从 `eth1` 进、默认路由指向 `eth0` 时，严格模式会直接静默吞掉所有合法入包。**正确基线**：多宿主与云原生节点统一将 `all` 与对应接口的 `rp_filter` 设为 **`2`（松散模式：只要源 IP 在任意路由表可达即放行）**。
3. **混淆 `tcp_mem`（页单位）与 `tcp_rmem`（字节单位），或乱改 `rmem_default`**：`net.ipv4.tcp_rmem` 的三个数字单位是**字节（Bytes）**，用于单条 TCP 连接自调优；而全局协议栈内存水线 **`net.ipv4.tcp_mem` 的单位是系统内存页（`PAGE_SIZE = 4 KiB`）** [[5]](https://docs.kernel.org/networking/ip-sysctl.html)！把字节数值抄进 `tcp_mem` 要么大出 4096 倍形同虚设，要么小了 4096 倍导致整机几百兆流量就触发 `TCPMemoryPressures` 全局抑流丢包。同样，切勿把 `net.core.rmem_default` 盲调到 `16 MiB`——它会关掉或垫高每条空闲连接的初始内存占用，一台维持 50 万条空闲长连接的推送网关会因此白白多耗几十 GiB 物理内存。
4. **只调大 `nf_conntrack_max` 却不碰哈希桶 `buckets`**：前文第 3 章已算过，在 `/etc/sysctl.conf` 单改 `nf_conntrack_max = 8388608` 而不通过 `/sys/module/nf_conntrack/parameters/hashsize`（或启动参数）同步把 `buckets` 扩到 `2097152`，会让哈希桶平均链长突破百级，直接把软中断锁死在链表指针遍历上 [[9]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。
5. **短连接反向代理耗尽 `ip_local_port_range` 临时端口池**：Linux 默认 `net.ipv4.ip_local_port_range = 32768 60999` 仅提供 `28,232` 个临时源端口。当反向代理或网关未配后端 HTTP Keep-Alive / gRPC 连接池，每秒向同一个后端 `IP:8080` 发起上千次短连接时，`28,232` 个五元组在 `60 s` `TIME_WAIT` 周期内（约 `470 QPS`）即告枯竭，新 `connect()` 抛出 `EADDRNOTAVAIL`（`Cannot assign requested address`）[[16]](https://blog.cloudflare.com/how-to-run-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/)。**正确基线**：第一优先级永远是改为后端长连接复用；同时将 `ip_local_port_range` 扩至 `10240 65535`（避开业务监听端口段），开启 `tcp_tw_reuse = 1`，若代理需先 `bind()` 源 IP 再 `connect()`，务必开启套接字选项 `IP_BIND_ADDRESS_NO_PORT` 允许不同目标 IP 共享同一本地源端口 [[16]](https://blog.cloudflare.com/how-to-run-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/)。

### 5.3 三起生产环境单机网络栈故障复盘

#### 案例一：促销零点无状态接入层 `5.24 秒` 打满默认 `conntrack` 引发雪崩

**现象**：某电商大促零点峰值刚起 6 秒，边缘四层 LVS/Nginx 接入集群监控出现诡异背离：宿主机 25G 网卡带宽不到 `4 Gbps`，CPU 总利用率不到 `25%`，交换机端口零丢包，但公网拨测建连失败率瞬间飙至 `45%`。

**定位**：登录故障宿主机执行 `dmesg -T | tail -n 20`，满屏红色刷出 `nf_conntrack: nf_conntrack: table full, dropping packet`；敲 `conntrack -C` 与 `sysctl net.netfilter.nf_conntrack_max` 发现两者死死顶在默认值 `262,144`。原来上个月主机安全团队下发了一条带有 `-m state --state ESTABLISHED` 的审计 `iptables` 规则，悄悄触发内核自动加载了 `nf_conntrack` 模块。零点每秒超过 `50,000` 条公网新建连接涌入，仅用 **`5.24 秒`** 就灌满了 `262,144` 上限，后续所有新用户的首包 `SYN` 被直接丢弃。

**处置**：由于接入层 Nginx 纯属无状态代理（无需宿主机做 NAT），立即通过 `nftables` 在 `-300` 优先级 `raw` 钩子对 `80/443` 双向流量下发 `notrack` 旁路规则，并在 `filter` 链放行 `ct state untracked`。下发后 10 秒内活跃跟踪条目回落至不足 `200` 条（仅剩运维管理流量），建连成功率瞬间恢复 `100%`。

#### 案例二：应用层硬编码 `backlog=128` 叠加上 GC 停顿导致每秒重传毛刺

**现象**：某核心支付查询服务完成容器宿主机 Linux 6.1 升级后（宿主机与容器 `net.core.somaxconn` 均已设为 `4096`），上游网关每天高峰期仍周期性报出 `1,002 ms` 左右的耗时毛刺，每分钟出现数十笔。

**定位**：在业务容器内执行 `nstat -az | grep ListenOverflows`，发现每当毛刺出现时，`TcpExtListenOverflows` 每次跳增 `30–90`；紧接着跑 `ss -lnt 'sport = :8080'`，赫然看到 **`Send-Q` 一列并非预期的 `4096`，而仅仅是 `128`**！排查服务启动配置发现，其内置嵌入式 Tomcat 的 `server.tomcat.accept-count` 未显式配置，沿用了框架硬编码旧默认值 `100`（加微调后传给 `listen()` 为 `128`），按 `min(backlog, somaxconn)` 被截断在 `128`。高峰期该服务吞吐为 `800 新建连接/s`，JVM 每隔几十秒发生一次 `220 ms` 的 Young GC 暂停 `accept()` 线程，期间涌入约 `176` 条握手完成连接，超出的 `48` 条被静默丢弃第三步 `ACK`，迫使客户端硬等 `1 s` 超时重传才连通。

**处置**：将应用框架 `accept-count` 显式上调至 `4096` 与容器 `somaxconn` 对齐（复查 `ss -lnt` 确认 `Send-Q` 变为 `4096`），同时推进上游网关启用连接池复用减少高频短连握手，发布后 `ListenOverflows` 归零，`1 s` 毛刺彻底消失。

#### 案例三：双上联 ToR 路由割接撞上 `rp_filter=1` 静默吞包，靠 `SKB_DROP_REASON` 三分钟破案

**现象**：网络团队对机柜双上联 Leaf 交换机做热维护切流后，机柜内一批存储节点突然无法被跨机房备份客户端访问，`ping` 与 `telnet` 全部超时，同机柜互访却完全正常。

**定位**：在存储节点 `tcpdump -ni bond0.200 host <备份源IP>` 清晰抓到了客户端发来的 `SYN` 包，但本机没有任何 `SYN+ACK` 发出；查 `ethtool -S`、`softnet_stat` 与 `iptables -vnL` 丢包计数全为 `0`。值班 SRE 果断在 Linux 6.x 宿主机敲下 `perf trace -e skb:kfree_skb --filter 'reason > 1'`，不到 1 秒即捕获：

```text
swapper/4/0 skb:kfree_skb(... location: ip_rcv_finish_core+0x1a8, protocol: 2048, reason: IP_RPFILTER)
```

同时 `nstat -az | grep IPReversePathFilter` 每秒递增！核查路由表与 `sysctl -a | grep '\.rp_filter'` 发现：备份流量从专属备份子接口 `bond0.200` 进入，而存储节点去往该跨机房网段的回程路由在割接后指向了业务主接口 `bond0.100`；宿主机 OS 镜像中 `net.ipv4.conf.all.rp_filter = 1` 覆盖了子接口配置，触发严格反向路径校验丢包。

**处置**：执行 `sysctl -w net.ipv4.conf.all.rp_filter=2 net.ipv4.conf.bond0/200.rp_filter=2` 切为松散校验模式并持久化写入 `/etc/sysctl.d/90-network.conf`，跨机房备份流量当即恢复畅通。

## 第 6 章 · Runbook：Linux 单机网络栈静默丢包与软中断瓶颈排障清单

当线上出现单机重传率攀升、偶发建连超时或尾延迟跳刺，且已排除物理光纤误码与交换机端口拥塞时，严格按以下**自底向上四分支决策树**（先查网卡与 DMA，再查软中断轮询，三查连接跟踪表，四查套接字与协议栈原因码，每次间隔 **5 秒** 采样差值）逐项收敛：

![单机丢包排障按自底向上四分支逐层收敛](assets/05-linux-netstack/fig-09.svg)

- [ ] **1. 核查网卡硬件漏包与物理层 FCS 错包**：间隔 5 秒执行两次 `ethtool -S eth0 | grep -E 'missed|over|drop|out_of_buffer|no_dma|crc|fcs'`。**判据**：`rx_crc_errors > 0` 查光模块与跳线物理层（见 [NET-01](./01-l2-l3-mtu.md)）；`rx_missed_errors`（或 `rx_out_of_buffer`）增量 `> 0` 说明主机内核来不及从 `rx_ring` 取包导致板载 FIFO 溢出。
- [ ] **2. 审计多队列 RSS 分流与 MSI-X 硬中断绑核均衡度**：执行 `ethtool -l eth0` 看生效队列数，对比 `/proc/interrupts | grep eth0` 各队列中断增量与 `mpstat -P ALL 1 3` 的 `%soft` 列。**判据**：严禁所有队列硬中断挤在 `CPU0`；应将各队列 IRQ 均匀绑定在网卡所属 PCIe NUMA 节点的独立物理核上。
- [ ] **3. 按需阶梯式调整网卡 Ring Buffer 深度**：执行 `ethtool -g eth0` 对比 `Current hardware settings` 与 `Pre-set maximums`。**判据**：若多核负载均衡后微突发仍引发 `rx_missed_errors`，按 `1024 → 2048 → 4096` 阶梯执行 `ethtool -G eth0 rx <N>`，避免无故拉满冲刷 CPU L3 Cache（DDIO）。
- [ ] **4. 核对 `/proc/net/softnet_stat` 软中断丢包与预算耗尽**：间隔 5 秒采集 `/proc/net/softnet_stat` 各核十六进制列差值。**判据**：**第 2 列 `dropped`** 增长代表入队超过 `netdev_max_backlog`（默认 `1000`），调大 `net.core.netdev_max_backlog=16384`；**第 3 列 `time_squeeze`** 激增且伴随网卡漏包时，将 `net.core.netdev_budget` 从默认 `300` 上调至 **`600`**，`netdev_budget_usecs` 调至 `4000–8000`；物理网卡已具备硬件多队列 RSS 时，检查**第 10 列 `received_rps`** 避免开启多余的全核软件 RPS。
- [ ] **5. 保护 25G/100G 节点分段与聚包卸载开关**：执行 `ethtool -k eth0 | grep -E 'tcp-segmentation|generic-segmentation|generic-receive'`。**判据**：生产环境 `generic-receive-offload`（GRO）与 `generic-segmentation-offload`（GSO）必须为 `on`（将穿栈包率压低 `97.7%`），严禁在高速节点盲目敲 `gro off`。
- [ ] **6. 检查 `nf_conntrack` 水位与实时丢包竞态计数**：执行 `conntrack -C`、`sysctl net.netfilter.nf_conntrack_max` 与 `conntrack -S`（**严禁高负载敲 `conntrack -L`**）。**判据**：`conntrack -S` 中 `drop` 增量必须为 `0`；使用率超过 `70%` 时立即介入扩容或旁路，`insert_failed > 0` 排查并发 UDP SNAT 端口竞态。
- [ ] **7. 利特尔法则容量复算与哈希桶比（`≤ 4`）护栏校验**：执行 `python3 tools/arith.py conntrack <new_fps> <timeout_s> 320` 核定并发条目与 Slab 内存，并对比 `nf_conntrack_max / nf_conntrack_buckets`。**判据**：无状态反向代理/Web 入口优先在 `-300` 优先级 `raw` 表配双向 `NOTRACK`；必须开启跟踪的有状态节点，扩容 `nf_conntrack_max` 时必须同步调大 `hashsize`（`buckets`），确保桶比 **`≤ 4`** 且 `search_restart` 不异常飙升。
- [ ] **8. 核查监听套接字 Accept 全连接队列与双端 `backlog` 对齐**：执行 `ss -lnt` 检查各监听端口 `Recv-Q / Send-Q` 与 `nstat -az | grep -E 'ListenOverflows|ListenDrops'`。**判据**：`TcpExtListenOverflows` 增量必须为 `0`，且 `Send-Q` 应等于预期上限（如 `4096`）；若 `Send-Q` 卡在 `128`，同步调大容器 Namespace 内 `net.core.somaxconn` 与业务框架 `listen backlog` 参数，并排查进程 GC / 线程阻塞。
- [ ] **9. 排查 Socket 接收缓冲区 `truesize` 坍缩与全局内存压力**：执行 `nstat -az | grep -E 'TCPRcvPruned|TCPMemoryPressures|PruneCalled'` 与 `ss -tm`。**判据**：增量必须为 `0`；校验 `net.ipv4.tcp_mem` 确按 `4 KiB` 页为单位配置，且未因海量微小包放大 `truesize` 触顶 `tcp_rmem` 上限。
- [ ] **10. 检查发包侧 Qdisc 队列丢弃与 BQL 水位**：执行 `tc -s qdisc show dev eth0` 与检查 `/sys/class/net/eth0/queues/tx-0/byte_queue_limits/`。**判据**：物理网卡应采用 `fq_codel`（或配对 BBR 采用 `fq`）防大象流队头阻塞；`dropped` 与 `drop_overlimit` 持续增长时排查出口带宽打满或 `txqueuelen` 过小。
- [ ] **11. 审计本地临时端口池与出向连接复用**：在反向代理或高频客户端节点执行 `ss -tan | awk 'NR>1 {print $1}' | sort | uniq -c` 与 `sysctl net.ipv4.ip_local_port_range net.ipv4.tcp_tw_reuse net.ipv4.tcp_timestamps`。**判据**：首选启用后端长连接池；端口范围设为 `10240 65535`，保持 `tcp_timestamps=1` 并开启 `tcp_tw_reuse=1`。
- [ ] **12. 校验多网卡与非对称路由节点的 `rp_filter` 模式**：执行 `sysctl -a 2>/dev/null | grep '\.rp_filter'` 与 `nstat -az | grep IPReversePathFilter`。**判据**：凡存在双上联 ECMP、多业务子接口或容器路由的节点，确保 `conf.all.rp_filter` 与对应接口均设为 `2`（松散模式），杜绝非对称回包被静默黑洞。
- [ ] **13. 用 `SKB_DROP_REASON` 一键抓获隐蔽协议栈丢包**：当前 12 步计数器均未定位时，在 Linux 5.17+ 节点执行 `perf trace -e skb:kfree_skb --filter 'reason > 1' --max-events 20`（旧内核用 `dropwatch -l kas`）。**判据**：直接根据捕获的内核函数位置与枚举原因码（如 `NETFILTER_DROP`、`TCP_CSUM`、`IP_INHDR`）定点清除故障源。

## 延伸阅读

- 📎 [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：FIB 路由查找、策略路由 `fwmark` 联动与非对称路径撞上 `rp_filter=1` 的路由层成因。
- 📎 [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：进入传输层后的 TCP 状态机、`tcp_rmem`/`tcp_wmem` 窗口缩放、`TIME_WAIT`/`CLOSE_WAIT` 处置与 `BBR + fq` 步调发包。
- 📎 [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：当通用 Linux 内核 `sk_buff` 分配与软中断在千万级 pps 下触及物理极限时，XDP（在驱动层早于 `sk_buff` 分配拦截处理）与 DPDK 轮询旁路如何接棒。
- 📎 [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：数万规模 Kubernetes Service 规则在 Netfilter 链式遍历下的性能退化，以及 Cilium eBPF 如何在 Socket 层直接旁路 `conntrack` 转发。
- 📎 [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：`nf_conntrack` UDP 并发插入竞态引发的容器 DNS 5 秒超时完整源码拆解，以及跨虚拟网卡 eBPF `pwru` 追踪实战。
- 📎 [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：`conntrack` 利特尔法则容量与内存换算公式汇总及 `tools/arith.py` 复算指南。

## 参考文献

[1] Linux Kernel Organization. Scaling in the Linux Networking Stack (RSS, RPS, RFS, Accelerated RFS, XPS) (2024) [https://docs.kernel.org/networking/scaling.html](https://docs.kernel.org/networking/scaling.html)

[2] Linux Kernel Organization. NAPI — Driver API and Polling Architecture (Documentation/networking/napi.rst) (2024) [https://docs.kernel.org/networking/napi.html](https://docs.kernel.org/networking/napi.html)

[3] Linux Kernel Organization. Socket Buffer (struct sk_buff) Documentation (Documentation/networking/skbuff.rst) (2024) [https://docs.kernel.org/networking/skbuff.html](https://docs.kernel.org/networking/skbuff.html)

[4] Linux Kernel Organization. Segmentation Offloads in the Linux Networking Stack (TSO, UFO, GSO, GRO) (2024) [https://docs.kernel.org/networking/segmentation-offloads.html](https://docs.kernel.org/networking/segmentation-offloads.html)

[5] Linux Kernel Organization. IP Sysctl Documentation (Documentation/networking/ip-sysctl.rst) (2024) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[6] Marek Majkowski. How to Achieve Low Latency with 10Gbps Ethernet (Cloudflare Blog, 2015) [https://blog.cloudflare.com/how-to-achieve-low-latency-with-10gbps-ethernet/](https://blog.cloudflare.com/how-to-achieve-low-latency-with-10gbps-ethernet/)

[7] Joe Damato. Monitoring and Tuning the Linux Networking Stack: Receiving Data (Packagecloud Blog, 2016) [https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-receiving-data/)

[8] Rusty Russell & Harald Welte. Linux Netfilter Hacking HOWTO (Netfilter Project, 2002) [https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html](https://www.netfilter.org/documentation/HOWTO/netfilter-hacking-HOWTO.html)

[9] Linux Kernel Organization. Netfilter Conntrack Sysfs Variables (nf_conntrack-sysctl.rst) (2024) [https://docs.kernel.org/networking/nf_conntrack-sysctl.html](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)

[10] Marek Majkowski. Conntrack Tales — One Thousand and One Flows (Cloudflare Blog, 2020) [https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/](https://blog.cloudflare.com/conntrack-tales-one-thousand-and-one-flows/)

[11] Marek Majkowski. SYN Packet Handling in the Wild (Cloudflare Blog, 2018) [https://blog.cloudflare.com/syn-packet-handling-in-the-wild/](https://blog.cloudflare.com/syn-packet-handling-in-the-wild/)

[12] Eric Dumazet. net: increase somaxconn default value from 128 to 4096 (Linux 5.4 Commit 19f92a030ca6, 2019) [https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id=19f92a030ca6)

[13] Jonathan Corbet. Byte Queue Limits (LWN.net, 2011) [https://lwn.net/Articles/454390/](https://lwn.net/Articles/454390/)

[14] Toke Høiland-Jørgensen, Paul McKenney, Dave Taht, John Gettys & Eric Dumazet. The Flow Queue CoDel Packet Scheduler and Active Queue Management Algorithm. RFC 8290 (2018) [https://datatracker.ietf.org/doc/html/rfc8290](https://datatracker.ietf.org/doc/html/rfc8290)

[15] Jonathan Corbet. Reasons for Dropping Packets (SKB_DROP_REASON in Linux 5.17) (LWN.net, 2022) [https://lwn.net/Articles/884104/](https://lwn.net/Articles/884104/)

[16] Jakub Sitnicki & Marek Majkowski. How to Run Out of Ephemeral Ports and Start to Love Long-Lived Connections (Cloudflare Blog, 2022) [https://blog.cloudflare.com/how-to-run-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/](https://blog.cloudflare.com/how-to-run-out-of-ephemeral-ports-and-start-to-love-long-lived-connections/)

[17] Vincent Bernat. Coping with the TCP TIME-WAIT State on Busy Linux Servers (2014) [https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux](https://vincent.bernat.ch/en/blog/2014-tcp-time-wait-state-linux)

[18] Joe Damato. Monitoring and Tuning the Linux Networking Stack: Sending Data (Packagecloud Blog, 2017) [https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/](https://blog.packagecloud.io/monitoring-tuning-linux-networking-stack-sending-data/)

---

上一篇：[NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md) · [目录](./README.md) · 下一篇：[NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)


