# NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑

> 大模型同步训练与高性能存储要求百吉比特网络在端到端 `1.5 μs` 量级内直写远端显存且不耗宿主机 CPU，传输层因此下沉至网卡 ASIC（RNIC）。但经典硬件受片上 SRAM 限制采用回退 N 步（Go-Back-N）重传，`400 Gbps` 下遇 `0.01%`–`0.1%` 丢包就会冲刷整窗报文；在本文含 `10%` 尾超时的模型下，`0.1%` 丢包即可使有效吞吐跌至 `15.7%`。InfiniBand 靠链路层信用流控避免缓冲溢出；RoCEv2 则在标准 BGP 以太网上用浅队列 ECN（DCQCN）先行降速、用 IEEE 802.1Qbb PFC 兜底防丢包，并配合轨道优化拓扑与交换机 Watchdog 守住无损边界。
>
> 适用范围：承接 [NET-18](./18-ai-collective-traffic.md) 的 AI 集合通信模型，面向 `400 Gbps` / `800 Gbps` RDMA 集群的架构选型、无损水线调参（含 `114.7 KiB` PFC XOFF 缓冲复算与 DCQCN 约束）及 PFC 风暴、环路死锁、轨道优化与 NCCL PXN 线上排障。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **RDMA 靠「内核全旁路 + 硬件传输卸载 + 远端零拷贝 DMA」，把单跳软件开销压至 `1.5 μs` 量级**。应用通过 `ibv_reg_mr()` 锁页建硬件页表，数据面直接敲用户态门铃（MMIO Doorbell）。单边 `RDMA Write` / `Read` 由对端 RNIC 硬件校验 `32 位` `rkey` 并经 PCIe / GPUDirect BAR1 直读写远端显存，全程对端 CPU 零参与 [[1]](https://www.infinibandta.org/ibta-specification/) [[11]](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)。
- **传输层固化进 ASIC 的代价是片上状态极浅，经典 Go-Back-N 在 `400 Gbps` 含 `10%` 尾超时的窗口模型下，遇 `0.01%` 丢包即损失逾三成吞吐，`0.1%` 丢包降至 `15.7%`**。传统 RNIC 每个 QP 仅按序校验 PSN，丢 1 包即丢弃后续数百个乱序完好包，遇突发尾丢包更需等待毫秒级硬件超时 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[10]](https://dl.acm.org/doi/10.1145/3230543.3230557)。尽管新一代网卡引入选择性重传，经典 RoCEv2 生产网仍以零拥塞丢包（Lossless Fabric）为基线。
- **InfiniBand 用「先领信用证再发包」在物理上避免溢出，RoCEv2 用「先线速发包、快满发暂停帧（PFC）」换取多厂商以太网生态**。InfiniBand 逐跳维护虚拟通道（VL）空闲缓冲信用，单跳芯片时延仅 `130–200 ns`，但受限于单厂商封闭生态与集中式 Subnet Manager（SM）故障半径 [[1]](https://www.infinibandta.org/ibta-specification/)。RoCEv2 将 IB 传输头装入 `UDP 4791` 跑在标准 eBGP Clos 上，靠 IEEE `802.1Qbb` PFC 实现无损转发 [[2]](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/) [[3]](https://standards.ieee.org/ieee/802.1Qbb/4361/)。
- **无损水线必须满足 `K_min < K_max < PFC_XOFF < Port_Headroom`，且 CNP 与 BGP 必须放入免暂停的 `Priority 6` 严格高优队列**。`400 Gbps`、`100 m` 光纤单无损优先级每口须预留 `117,415 B`（`114.7 KiB`）XOFF 缓冲，`800G` 加 `500 m` 时升至 `603.6 KiB`。日常靠 DCQCN 在 `K_min` 打 ECN 标记、经 `Priority 6` 回发 CNP 降速，并强制开启交换机 PFC Watchdog（`100–200 ms` 熔断切丢包）阻断死卡风暴与死锁 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484) [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[6]](https://dl.acm.org/doi/10.1145/3005745.3005760)。
- **8 卡 GPU 节点采用轨道优化（Rail-Optimized）拓扑与 NCCL PXN，实现同轨 `32–64` 节点同号卡一跳互通并减少跨轨 Spine 绕行**。将第 `i` 号网卡接入专属 `Rail-i Leaf`，配合机内 `900 GB/s` NVSwitch 运行 PXN 跨卡代发，可压缩跨层跳数与 ECMP 碰撞 [[15]](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html) [[16]](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)。

从全书四个核心维度切入：连通与寻址在 IP/MAC 与 `UDP 4791` 之上叠加 GID、24 位 QPN、虚拟地址 `va`、`32 位` `rkey` 及 DSCP 到无损队列的端网映射；容量与排队核算光纤飞行预留（PFC XOFF Headroom）、多口静态预留对片上 SRAM 的挤压及 ECN `[K_min, K_max]` 浅水位；故障域与收敛揭示 PFC 反压如何把单卡拥塞扩散至 Spine 乃至闭合成路由微环死锁，以及轨道优化如何收敛故障平面；可观测与防护依托 `mlnx_qos`、`rdma statistic`、`ethtool` 暂停计数、`ibstat`/`perfquery` 与 PFC Watchdog 构建防扩散机制。

![RDMA 硬件卸载把时延压到微秒级，却要求端网死守无损水线](assets/19-rdma-rocev2-pfc/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与配置工具 |
|---|---|---|---|
| 第 1 章 · RDMA 原理与丢包敏感 | 怎样零 CPU 直写远端显存？为何丢万分之一包就掉速？ | 双边/单边 Verbs、MR/QP/CQ、Go-Back-N 窗口冲刷算式 | `ibv_devinfo`、`ib_write_bw`、`rdma statistic` |
| 第 2 章 · IB 对决 RoCEv2 与队列隔离 | 选 InfiniBand 还是 RoCEv2？为何 CNP 禁开 PFC？ | 信用流控 VL vs PFC、`UDP 4791` BTH/RETH、`Trust DSCP` | `ibstat`、`sminfo`、`mlnx_qos`、`tcpdump port 4791` |
| 第 3 章 · PFC 算术、风暴与死锁 | `400G`/`800G` 留多少 XOFF 缓冲？单卡挂死怎样拖垮全网？ | `arith.py pfc` 公式、拥塞扩散、环路死锁、Watchdog | `ethtool -S *pause*`、SONiC `pfcwd show stats` |
| 第 4 章 · DCQCN 拥塞控制与调参 | ECN 与 PFC 水线按什么顺序配？万卡集合通信有何特例？ | `[K_min, K_max]` 打标、高优 CNP、因子 $`\alpha`$、Meta 实证 | `cnp_dscp`、交换机 `ecn_marked_packets` |
| 第 5–6 章 · 轨道优化与 Runbook | 8 卡节点怎样连线省 Spine 绕行？线上故障按哪 12 步查？ | Rail-Optimized SU、GPUDirect BAR1、NCCL PXN、Runbook | `nvidia-smi topo -m`、`NCCL_PXN_DISABLE`、`perfquery` |

---

## 第 1 章 · RDMA 为什么快，又为什么天生怕丢包

通用 Linux 内核 TCP 栈收发数据绕不开系统调用、`sk_buff` 分配、内存拷贝与软中断抢占（见 [NET-05](./05-linux-netstack.md)、[NET-09](./09-microburst-kernel-bypass.md)）。在单口 `400 Gbps`（即 `50 GB/s`，十进制 $`5 \times 10^{10}\text{ B/s}`$）、整机 `8×400 Gbps` 聚合双向吞吐达 `6.4 Tbps` 的 GPU 节点上，走内核协议栈会消耗大量主机 CPU 与内存带宽，小消息 RTT 也难以压低至微秒级。RDMA（Remote Direct Memory Access）将传输层卸载至网卡 ASIC（RNIC / HCA），由硬件独立完成分片、可靠重传与跨网 PCIe DMA 直读写，把同机架端到端单向时延压至 `1.5 μs` 量级 [[1]](https://www.infinibandta.org/ibta-specification/) [[11]](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)。

### 1.1 Verbs 语义分野：双边 `Send/Recv` 与单边零唤醒 `RDMA Write/Read`

RDMA 用 IBTA Verbs 接口（`libibverbs`）替代 `socket` [[1]](https://www.infinibandta.org/ibta-specification/)。为使网卡绕过内核安全读写应用虚拟内存，或经 GPUDirect RDMA 访问 PCIe BAR1 映射的 GPU HBM，控制面须先调 `ibv_reg_mr()` 注册内存区域（MR）。该调用会锁定物理页禁止 Swap（GPU 显存由 `nvidia-peermem` 锁定），将「虚拟地址 `va` → DMA 物理地址」写入网卡 MTT 页表缓存，并签发本地 `lkey` 与远端直写凭证 `32 位` `rkey` [[1]](https://www.infinibandta.org/ibta-specification/) [[11]](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)。数据面分两类原语：
- **双边操作（`Send` / `Receive`）**：接收端 CPU 须预先调 `ibv_post_recv()` 挂好空闲描述符（否则硬件回传 RNR NAK），适合短小控制信令 [[11]](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)。
- **单边操作（`RDMA Write` / `Read` / `Atomic`）**：集合通信与存储主力。建连时带外同步一次目标 `va` 与 `32 位` `rkey`。此后发端指定 `(va, rkey)` 发起 `RDMA Write`，收端 RNIC 收到 `UDP 4791` 包后经硬件校验 `rkey` 直写远端内存或 HBM，对端 CPU 占用恒为 `0%`、零中断唤醒；如需通知则改用 `RDMA Write with Immediate` 投递 CQE [[1]](https://www.infinibandta.org/ibta-specification/) [[2]](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/)。

![单边 RDMA Write 经硬件 DMA 直写远端显存，对端 CPU 零参与](assets/19-rdma-rocev2-pfc/fig-02.svg)

### 1.2 Queue Pair（`SQ`/`RQ`）、完成队列 `CQ` 与用户态门铃（MMIO Doorbell）

每个端点在用户态虚拟地址空间直连网卡无锁环形队列，即队列对（QP，以 24 位 QPN 标识） [[1]](https://www.infinibandta.org/ibta-specification/)。应用调 `ibv_post_send()` 时仅向用户态 `SQ` 填入 `64 B` WQE，再向 `mmap` 的网卡 PCIe BAR 寄存器写数个字节敲门铃（MMIO Doorbell），全程零系统调用。RNIC 随后经 DMA 拉取 WQE 与源内存，按 `4096 B` MTU 切成带 24 位 PSN 的帧发出，收到对端硬件 `ACK` 后向 `CQ` 写入 CQE 供 `ibv_poll_cq()` 轮询 [[1]](https://www.infinibandta.org/ibta-specification/) [[11]](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)。NCCL 与块存储普遍运行在硬件保序无损的 RC（Reliable Connected）模式 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。

### 1.3 硅片面积换来的软肋：`400 Gbps` 下经典 Go-Back-N 为何遇 `0.01%` 丢包性能急剧下降

内核 TCP 拥有数十 GiB 主机内存，可维护乱序队列与 SACK 仅重传单个丢失报文（见 [NET-03](./03-tcp-congestion.md)）。而单张 RNIC 需并发维护上万个 QP，片上高速 SRAM（ICM Cache）仅数 MiB，每个 QP 上下文仅数百字节。由于存不下乱序位图，传统 RNIC 只能为每个 RC QP 维护单个期望序号寄存器 `ePSN`，采用极简的回退 N 步（Go-Back-N，GBN）重传状态机 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[10]](https://dl.acm.org/doi/10.1145/3230543.3230557)：

1. **中间丢包冲刷整窗完好报文（NAK PSN Error）**：`400 Gbps` 下发送 `4096 B` 载荷帧的单包时间约 `81.92 ns`。若第 `100` 号包被交换机丢弃，第 `101` 号包到达时即触发 $`\text{PSN}(101) > \text{ePSN}(100)`$ 乱序错误。接收端硬件直接丢弃第 `101` 号包（计入 `out_of_sequence`）；在反向 `NAK` 传回发送端并排空流水线的约 `20.5 μs` 内，后续飞抵的约 $`W = \mathbf{250}`$ 个完好包也会被悉数丢弃，发送端只能回退指针重发整窗 `250` 包 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。
2. **尾包丢失陷入毫秒级硬件超时（Tail Drop Timeout）**：若微突发最后一包被丢弃，后方无新包撞击 `ePSN` 触发 `NAK`，发送端只能等待硬件定时器 $`T_{\text{to}} = 4.096\text{ }\mu\text{s} \times 2^{\text{timeout}}`$ 过期。常见压测工具 `perftest` 默认 `timeout = 14`（`67.1 ms`），NCCL 默认 `NCCL_IB_TIMEOUT=20`（约 `4.3 s`）；即便将 `timeout` 调小至 `10`，单次尾超时仍达 `4.19 ms`，折合 `400 Gbps` 上约 `51,200` 个包时隙无数据传输 [[1]](https://www.infinibandta.org/ibta-specification/) [[10]](https://dl.acm.org/doi/10.1145/3230543.3230557)。

按 Go-Back-N 有效效率公式（设随机丢包率 $`p`$，单次丢包平均浪费包时隙 $`W_{\text{eff}}`$）：

$$\eta_{\text{GBN}}(p) = \frac{1 - p}{1 + W_{\text{eff}} \cdot p}$$

对照选择性重传理想上界 $`\eta_{\text{SR}}(p) = 1 - p`$，可以核算 `400 Gbps`、`4096 B` 载荷下的两类恢复曲线：一是「纯 NAK 恢复（$`W = 250`$）」，二是「`90%` 中间丢包 NAK + `10%` 尾超时 `4.19 ms`」，后者等效浪费 $`W_{\text{eff}} = 0.9 \times 250 + 0.1 \times 51200 = \mathbf{5345}`$ 包。下表列出 `0%`、`0.01%`、`0.1%`、`0.5%`、`1.0%` 五档丢包率对应的有效吞吐：

![400 Gbps 下经典 Go-Back-N 遇 0.1% 丢包有效吞吐跌至 15.7%](assets/19-rdma-rocev2-pfc/fig-03.svg)

- **`0%` 丢包**：三条曲线均跑满 `100.0%`；
- **`0.01%` 丢包**：选择性重传维持 `99.99%`，纯 NAK 降至 `97.6%`，含 `10%` 尾超时的 GBN 直接跌至 `65.2%`；
- **`0.1%` 丢包**：选择性重传 `99.9%`，纯 NAK 降至 `79.9%`，含尾超时 GBN 降至 `15.7%`；
- **`0.5%` 与 `1.0%` 丢包**：选择性重传尚有 `99.5%` 与 `99.0%`，纯 NAK 跌至 `44.2%` 与 `28.3%`，含尾超时 GBN 跌至 `3.6%` 与 `1.8%` [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[10]](https://dl.acm.org/doi/10.1145/3230543.3230557)。

尽管学术界 IRN [[10]](https://dl.acm.org/doi/10.1145/3230543.3230557) 及 ConnectX-6 DX / ConnectX-7 起的新一代网卡已引入硬件选择性重传（详见 [NET-20](./20-gpu-fabric-sre.md)），但受限于多路径乱序窗口上限与 `RDMA Read` 保序约束，由交换网提供无拥塞丢包的「无损承载层」仍是当前经典 RoCEv2 集群的工程基线 [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。

---

## 第 2 章 · InfiniBand 与 RoCEv2 的架构分野：信用流控对决反压暂停

围绕「如何构建不因拥塞丢包的 RDMA 网络」，工业界分化出原生无损专网 InfiniBand 与融合以太网 RoCEv2 两条技术栈 [[1]](https://www.infinibandta.org/ibta-specification/) [[2]](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/)。

![InfiniBand 靠信用流控原生无损，RoCEv2 借标准以太网换开放生态](assets/19-rdma-rocev2-pfc/fig-04.svg)

### 2.1 InfiniBand 原生无损体系：信用流控（Credit-Based VL）、集中式 SM 与 SHARP

InfiniBand（NDR `400 Gbps` / XDR `800 Gbps`）从链路层消除了缓冲溢出可能 [[1]](https://www.infinibandta.org/ibta-specification/)：
- **虚拟通道（VL）与信用流控**：单条物理链路划分为 `VL0`–`VL14` 数据通道与 `VL15` 管理通道。下游接收端口持续通过硬件流控包向相邻上游通告本端各 `VL` 剩余空闲缓冲配额（以 `64 B` Credit 为单位）；上游发送端仅当剩余信用充足时才允许发包，无信用则本地静默等待，物理上不会发生接收溢出 [[1]](https://www.infinibandta.org/ibta-specification/)。免除事后暂停缓冲负担后，IB 交换芯片单跳时延低至 `130–200 ns`。
- **集中式子网管理器（SM）与网内加速**：全网无 IP/ARP，由集中式 Subnet Manager（`OpenSM` / UFM）扫描拓扑、分配 `16 位` LID 并经 `VL15` 下发转发表；交换芯片原生支持逐包自适应路由（AR）与 SHARP 硬件网内浮点规约（使 `AllReduce` 跨网字节量减半）[[12]](https://doi.org/10.1109/COMHPC.2016.006)。
- **工程边界**：单厂商封闭生态缺乏多源供应议价；独立于 BGP/SONiC 运维体系之外；万卡规模下光模块闪断易触发集中式 SM 高频重扫（Heavy Sweep），故障爆炸半径覆盖整张子网 [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。

### 2.2 RoCEv2 报文封装解构：把 IB 传输层装进标准 `UDP 4791` 三层以太网

早期 RoCEv1 直接跑在二层以太网（`0x8915`）上无法跨三层路由；2014 年 RoCEv2（IBTA Annex A17）将 IB 传输头封装进标准 IP + UDP（固定目的端口 `4791`），得以运行在多厂商商用交换芯片（单跳时延约 `400–800 ns`）与分布式 eBGP Clos 之上 [[2]](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/)：

```
+--------------------+---------------------+---------------------+-------------------+-------------------+--------------------+----------+------+
| Ethernet L2 (14 B) | IPv4 (20B)/IPv6(40B)|     UDP Header      |   IB BTH (12 B)   |  IB RETH (16 B)   |    DMA Payload     | ICRC(4B) |FCS(4)|
| VLAN 802.1Q (+4 B) | DSCP=26 + ECN=ECT(0)| Src=Hash, Dst=4791  | OpCode|QPN|A|PSN  | va(64b)|rkey|len  | 1024 B / 4096 B    | 端到端校验 | 链路 |
+--------------------+---------------------+---------------------+-------------------+-------------------+--------------------+----------+------+
```

四个核心字段直接服务于运维与排障 [[2]](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/)：
1. **IP 头（`DSCP` + `ECN`）**：承载 RoCEv2 GID 三层路由；高 6 位 DSCP（如 `DSCP 26` / `AF31`）索引交换机无损队列，低 2 位 ECN（`ECT(0)` / `CE`）传递 DCQCN 拥塞信号 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)。
2. **UDP 头（目的端口 `4791`）**：目的端口恒为 `4791`；源端口由源/目的 QPN 哈希生成，供交换机五元组 ECMP 分流。
3. **IB BTH（`12 B`）与 RETH（`16 B`）**：BTH 含操作码 `OpCode`（含 CNP `0x81`）、24 位目的 `QPN` 与 24 位 `PSN`；首包 RETH 携带远端 `64 位` `va`、`32 位` `rkey` 与 DMA 字节长度。
4. **端到端 ICRC（`4 B`）与巨型帧约束**：ICRC 屏蔽三层可变字段保护端到端静默错包。因 IB 载荷 MTU 按 2 的幂分档，要启用最高效的 `4096 B` IB MTU，主机与沿途三层交换口 IP MTU 必须统一设为 `4200 B`–`9000 B`（物理帧长约 `4224 B`）；留在默认 `1500 B` 会被迫退化至 `1024 B` 档 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。

### 2.3 以太网怎样补齐「无损」：IEEE 802.1Qbb PFC 与三层 DSCP 队列隔离规范

IEEE `802.1Qbb` 优先级流控（PFC）把物理链路分为 `0`–`7` 八个独立优先级 [[3]](https://standards.ieee.org/ieee/802.1Qbb/4361/)。当下游某优先级（如 `Priority 3`）入向缓冲越过 `XOFF` 阈值时，端口立即向上游回发目的 MAC `01:80:C2:00:00:01`、`EtherType = 0x8808`、`OpCode = 0x0101` 的 PFC PAUSE 帧。帧内以 `512 bit time` 为单位携带 `quanta` 暂停时长（`65535` 为最大暂停），水线回落后发 `quanta = 0` 的 `XON` 恢复；上游仅冻结该优先级发送而放行其余优先级 [[3]](https://standards.ieee.org/ieee/802.1Qbb/4361/)。

三层 Clos 路由会剥离二层 VLAN `PCP` 标签，因此大规模生产 RoCEv2 须遵循微软 SIGCOMM 2016 验证的四条队列隔离基线：全网统一 `Trust DSCP`，最多给 `1–2` 个业务优先级开 PFC，严禁把 CNP 与 BGP 混入无损暂停队列 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[17]](https://networking-docs.nvidia.com/mlnxofedswum/585112lts/quality-of-service-qos)：

![RoCEv2 载荷与 CNP 控制帧必须分队列隔离，严禁全优先级开 PFC](assets/19-rdma-rocev2-pfc/fig-05.svg)

1. **常规 TCP / 监控日志（`DSCP 0` / `CS0` → `Priority 0`）**：有损尾丢包（Lossy），物理隔离共享缓冲池，TCP 突发丢包不影响 RDMA。
2. **RoCEv2 业务数据（`UDP 4791`，`DSCP 26` / `AF31` → `Priority 3`）**：开启 PFC + ECN，配 DWRR 大权重与单口 `114.7 KiB`（`400G`/`100 m`）XOFF 预留 [[17]](https://networking-docs.nvidia.com/mlnxofedswum/585112lts/quality-of-service-qos)。
3. **DCQCN 拥塞通知包 CNP（`DSCP 48` / `CS6` → `Priority 6`）**：免暂停（No-PFC）+ `Strict Priority` 严格高优。一旦误将 CNP 放入开 PFC 的队列，反向暂停会把降速通知包堵在半路，把局部微突发锁死成全网暂停风暴 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484) [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。
4. **BGP / BFD 控制面（`DSCP 48` / `56`，即 `CS6/CS7` → `Priority 6` / `7`）**：免暂停严格高优保底，防止底层 PFC 风暴阻断路由心跳引发全网邻居震荡 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。

---

## 第 3 章 · PFC 的缓冲算术、暂停风暴与环路死锁

开启 `Priority 3` 无损流控若未按光速与芯片反应时间算准端口 XOFF 吸收缓冲（Headroom Buffer），微突发下仍会发生入向溢出丢包（`rx_discards` / `mmu_drop`）；而一旦 PFC 高频触发，又会把局部异常放大为三类线上故障 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[6]](https://dl.acm.org/doi/10.1145/3005745.3005760)。

### 3.1 PFC XOFF Headroom 缓冲算术：为「喊停之后仍在路上的比特」留足跑道

PFC 是事后反压（Reactive Backpressure）机制：从下游端口入向水位触及 `XOFF` 决定发送 `PAUSE` 帧，到上游端口真正停止向光纤发包，存在物理不可消除的响应空窗期 [[3]](https://standards.ieee.org/ieee/802.1Qbb/4361/) [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。下游必须在 `XOFF` 水线之上预留独占 Headroom 缓冲吸收三部分在途数据：
1. **双程光纤传播时延在途字节（$`\text{RTT}_{\text{cable}}`$）**：覆盖正向已在光纤内的飞行比特加上反向 `PAUSE` 帧飞抵上游期间继续灌入的线速比特。单模石英光纤群速度 $`v = c / 1.468 \approx 204,218\text{ km/s}`$，折合约 `4.897 ns/m`；
2. **双端 MAC / PHY / RS-FEC / PFC 芯片反应延迟（$`T_{\text{dev}}`$）**：涵盖越限检测、生成控制帧、PAM4 FEC 编解码及上游冻结调度器耗时，工程实测典型值 `1200 ns`；
3. **尾帧串行化余量（$`2 \times \text{MTU}`$）**：上游收到暂停指令时不能截断正在发送的最大帧（RoCE 物理帧长取 `4224 B`），叠加反向发送控制帧等待余量，统一预留 `2 × MTU` [[3]](https://standards.ieee.org/ieee/802.1Qbb/4361/)。

设链路速率 $`R`$（`Gbps`），光纤长度 $`L`$（`m`），芯片反应延迟 $`T_{\text{dev}}`$（`ns`），最大物理帧长 $`\text{MTU}`$（`B`），单端口单无损优先级最小 `XOFF Headroom` 公式为：

$$B_{\text{headroom}} = \frac{R \times (\text{RTT}_{\text{cable}} + T_{\text{dev}})}{8} + 2 \times \text{MTU}$$

调用 `tools/arith.py pfc` 核算主流 `400 Gbps` 端口、`100 m` 光纤、`1200 ns` 反应延迟与 `4224 B` 帧长：

```bash
$ python3 tools/arith.py pfc 400 100 1200 4224
per-priority XOFF headroom 117,415 B (114.7 KiB)
```

拆解这 `117,415 B`（`114.7 KiB`）的三项组成：
- **`100 m` 光纤往返飞行字节**：往返传播 `0.98 μs`（`979.3 ns`），乘 `400 Gbps`（`50 B/ns`）得 `48,967 B`；
- **`1200 ns` 芯片反应字节**：$`1200\text{ ns} \times 50\text{ B/ns} = \mathbf{60,000\text{ B}}`$；
- **`2 × 4224 B` 尾帧保护垫**：`8,448 B`；合计 `117,415 B`（二进制 `114.7 KiB`）。

将速率演进至 `800 Gbps`（`800G`）及跨列光纤拉远至 `500 m` 一并复算，可见静态预留对片上 SRAM 的占用幅度：

![速率升至 800G 且拉远至 500 m 时单口 PFC 预留暴涨至 603.6 KiB](assets/19-rdma-rocev2-pfc/fig-06.svg)

- **`100 Gbps` · `100 m` 光纤**：单口仅需 `35,690 B`（`34.9 KiB`）；
- **`400 Gbps` · `100 m` / `500 m` 光纤**：分别需 `117,415 B`（`114.7 KiB`）与 `313,284 B`（`305.9 KiB`）；
- **`800 Gbps` · `100 m` / `500 m` 光纤**：单口升至 `226,382 B`（`221.1 KiB`）与 `618,120 B`（`603.6 KiB`）。

在一台配备 `165 MB` 片上 SRAM 的 `64` 口 `800G` 交换机（如 Tomahawk 5，见 [NET-09](./09-microburst-kernel-bypass.md)）上，若走 `500 m` 光纤，仅开启 1 个无损优先级的静态预留就会占去 $`64 \times 618{,}120\text{ B} \approx \mathbf{39.56\text{ MB}}`$（`37.73 MiB`），占全芯片总缓冲的 `24.0%`。因此高速智算机房必须严控光纤长度（压在 `50`–`150 m`）并严禁多开无损优先级 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。

### 3.2 生产环境三类 PFC 故障复盘：拥塞扩散、环路死锁与死卡风暴

PFC 只按队列号粗粒度反压、不识别具体五元组流，在大规模 Clos 中易诱发三类严重故障 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[6]](https://dl.acm.org/doi/10.1145/3005745.3005760) [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)：

![单台卡死网卡发 PAUSE 逐跳反压，冻结全组无辜节点的跨机架流量](assets/19-rdma-rocev2-pfc/fig-07.svg)

1. **队头拥塞扩散与无辜流连坐（Congestion Spreading）**：源 Leaf `#1` 下的训练节点 A（发往目的 Leaf `#2` 下异常节点 C）与无辜节点 B（发往目的 Leaf `#3` 下空闲节点 D）共用 `Priority 3` 穿过 Spine `#1`。Leaf `#2` 向 Spine `#1` 回发 `PAUSE` 后，节点 A 的流量迅速填满 Spine `#1` 入向缓冲并触发向源 Leaf `#1` 的二级 `PAUSE`。源 Leaf `#1` 上联口整个 `Priority 3` 队列随之冻结，无辜节点 B 发往空闲节点 D 的跨机架流量被队头阻塞完全停止 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。
2. **PFC 环路缓冲死锁（Cyclic Buffer Deadlock）**：Hu 等人 [[6]](https://dl.acm.org/doi/10.1145/3005745.3005760)、Guo 等人 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908) 与 Qian 等人 [[13]](https://dl.acm.org/doi/10.1145/3341302.3342065) 证实：链路闪断触发 BGP 重收敛瞬态微环或故障回弹（U-Turn `Spine → Leaf → Spine`）时，哪怕微环仅持续 `1 ms`，只要多台交换机无损缓冲形成循环等待环，因无损队列永不超时丢包，路由恢复后死锁仍会持续卡在芯片队列内直至人工清理 [[6]](https://dl.acm.org/doi/10.1145/3005745.3005760)。
3. **死卡暂停风暴（Dead-NIC PFC Storm）与 PFC Watchdog 止损**：主机内核 Panic、PCIe 锁死或固件挂死时，网卡 MAC 会连续发送 `quanta = 65535` 的 `PAUSE` 帧阻断全网转发 [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)。生产交换机必须开启 PFC Watchdog [[14]](https://github.com/sonic-net/SONiC/wiki/PFC-Watchdog-Design)：一旦某无损队列连续被暂停 `100–200 ms` 且零排空，立即切入 `drop` 丢包模式忽略异常 `PAUSE` 并丢弃积压报文，保住全集群正常训练 [[14]](https://github.com/sonic-net/SONiC/wiki/PFC-Watchdog-Design)。

---

## 第 4 章 · DCQCN 端到端拥塞控制（ECN + CNP）与调参顺序：让 ECN 跑在 PFC 前面

要让 PFC 退居撞墙前最后弹出的兜底防线，日常拥塞控制必须交给 Zhu 等人在 SIGCOMM 2015 提出的硬件拥塞控制协议 DCQCN（Data Center Quantized Congestion Notification） [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)。

### 4.1 DCQCN 三方硬件反馈回路：交换机 CP 打标、接收端 NP 回发 CNP、发送端 RP 调速

DCQCN 将控制回路完全卸载进交换机（CP）、接收端 RNIC（NP）与发送端 RNIC（RP）三颗芯片内部 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)：

![DCQCN 借浅水位 ECN 与高优 CNP 闭环降速，把队列拦在 PFC 前面](assets/19-rdma-rocev2-pfc/fig-08.svg)

1. **发端步调发包（RP）**：发送端网卡按每条 QP 的当前速率 $`R_c`$ 步调发包，IP 头置 `ECT(0)`。
2. **交换机出向浅水位概率打标（CP）**：交换机按分段线性参数 $`[K_{\min}, K_{\max}, P_{\max}]`$ 检测出向队列深度 $`Q`$ [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)。当 $`Q \le K_{\min}`$（`400 Gbps` 口典型设 `200 KiB`）时不打标；当 $`K_{\min} < Q < K_{\max}`$（如 `200`–`800 KiB`）时按线性概率 $`p(Q) = P_{\max}(Q - K_{\min})/(K_{\max} - K_{\min})`$（常见 $`P_{\max}`$ 取 `5%`–`20%`）改写为 `CE=11`；当 $`Q \ge K_{\max}`$ 时 100% 置 `CE=11`。
3. **接收端聚合回发高优 CNP（NP）**：接收端网卡收到 `CE=11` 数据包后，由硬件直接生成 CNP（BTH `OpCode = 0x81`），打上 `DSCP 48` 经免暂停 `Priority 6` 高优队列原路回传发送端，并对同一 QP 限频聚合（DCQCN 原文部署取每 `50 μs` 最多发 1 个 CNP）[[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)。
4. **发送端按 $`\alpha`$ 乘性降速（RP）**：发送端收到 CNP 后记录目标锚点 $`R_t \leftarrow R_c`$，调高拥塞因子 $`\alpha \leftarrow (1 - g)\alpha + g`$，并削减发包速率：
   $$R_c \leftarrow R_c \times \left(1 - \frac{\alpha}{2}\right)$$
5. **字节计数与 `55 μs` 定时升速（RP）**：连续未收到 CNP 时，$`\alpha`$ 指数衰减，由网卡字节计数器与默认 `55 μs` 速率定时器驱动快速恢复 $`R_c \leftarrow (R_c + R_t)/2`$、加性增与超加性增渐进探顶 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484)。

### 4.2 四道水线单调不等式与万卡集合通信实证

线上审计交换机流控参数时，四道水线必须严格单调递增 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484) [[5]](https://dl.acm.org/doi/10.1145/2934872.2934908)：

$$K_{\min} < K_{\max} \ll \text{PFC\_XOFF\_Threshold} < \text{Port\_Max\_Buffer\_Limit}$$

从出向越过 `K_max` 打上 `CE=11` 到 CNP 飞回发送端降速约需 `10`–`25 μs` RTT。期间 `400 Gbps` 链路在途新增 `500 KB`–`1.25 MB`（合二进制 `488.3 KiB`–`1.19 MiB`），因此出向 `K_max`（如 `600`–`800 KiB`）须远低于入向 `PFC_XOFF`（如 `1.5`–`3.0 MiB`），其上再预留 `114.7 KiB` Headroom。一旦 `K_min >= PFC_XOFF`，PFC 会在 ECN 生效前先触发，DCQCN 随之失效。

此外，Meta SIGCOMM 2024 万卡 `400G` RoCEv2 训练实证表明，集群调参不能把「存储随机网」与「训练同步网」混为一谈 [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)。不同于随机扇入的块存储，NCCL 集合通信每卡仅少数大象 QP 同步齐射，标准 DCQCN 不仅首轮满速发包滞后，概率 ECN 降速还会拉大流间速率差造成慢流拖尾；相比依赖硬件测 RTT 的 TIMELY [[8]](https://dl.acm.org/doi/10.1145/2785956.2787510) 与交换机 INT 遥测的 HPCC [[9]](https://dl.acm.org/doi/10.1145/3341302.3342085)，Meta 在 `400G` 纯训练网中关闭传输层拥塞控制、改由深缓冲与接收端准入兜底 [[7]](https://dl.acm.org/doi/10.1145/3651890.3672233)（生产演进细节见下节）。

### 4.3 【厂商公告】Meta 万卡级 `400G` RoCEv2 训练网路由演进与停用 DCQCN 生产实证（`2024-08`）

`2024` 年 `8` 月，Meta 工程团队公开披露了支撑 Llama 3.1 405B 等大规模分布式训练的 RoCEv2 后端网络演进经验 [[19]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)。其训练网采用与前端存储网物理分离的两级 Clos AI Zone（机架交换机 RTSW 以铜缆 DAC 接机内 GPU，经单模光纤与 `400G` 光模块上联深缓冲模块化脊交换机 CTSW，再经 ATSW 跨区扩展），在真实生产中先后踩过三道关键工程边界 [[19]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)：

1. **静态路径固定（Path Pinning）遇机柜碎片化劣化超 `30%`**：由于训练流量低熵、毫秒级突发且单流打满线速，早期静态五元组 ECMP 碰撞严重，团队曾改按目标下行口编号做路径固定。但一旦同一机柜仅部分节点分给同一作业，或某条上联/CTSW 故障迫使受影响流经 ECMP 重映射碰撞，上联负载不均即令训练性能下降超过 `30%`（临时将 RTSW 上联扩至 `1:2` 反收敛虽可缓解却成倍推高网络成本） [[19]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)。
2. **NCCL QP 扩展配合交换机 ASIC E-ECMP 提速最高 `40%`**：改由集合通信库按轮询将消息投递到多个 Queue Pair，并在交换机 ASIC 借 UDF 能力把 RoCE 目的 QP 字段纳入哈希（Enhanced ECMP）后，相比无 QP 扩展的基线 ECMP，AllReduce 集合通信性能提升最高达 `40%` [[19]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)。
3. **`400G` 升级期固件 DCQCN 缺陷促使转向接收端准入控制**：从 `200G` 迁至 `400G` 时，沿用默认 DCQCN 参数并将 ECN 阈值翻倍后性能反而下滑，追查确认网卡固件内 DCQCN 实现变更引入缺陷且 CNP 计数失准。Meta 最终在 `400G` 训练网关闭 DCQCN，依靠静态分端口的深缓冲 CTSW、PFC 流控与 NCCL 接收端 Clear-to-Send（CTS）通道缓冲准入（同时在交换机给 CTS 控制包配高优先级队列）稳定运行逾一年；在过去四年生产训练流量中，未出现过 CTSW 持续向 RTSW 反压 PFC 的场景 [[19]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)。这一实证说明，RDMA 拥塞策略必须结合交换机缓冲规格、网卡固件行为与集合通信库准入机制协同验证，而不能照搬存储网的默认模板。

---

## 第 5 章 · 轨道优化（Rail-Optimized）拓扑：让同号卡一跳互通，省掉跨轨道绕行

单台 8 卡智算节点配备 `8` 张 GPU 与 `8×400 Gbps` 专属计算网卡，整机双向吞吐达 `6.4 Tbps`。若沿用通用机柜 ToR 收敛接法（见 [NET-06](./06-clos-topology.md)），一台 `64` 口 `400G` Leaf 交换机在 `1:1` 无阻塞收敛比下仅能接 `4` 台服务器，跨第 5 台节点的通信全部被迫上绕 Spine 经历三跳转发与 ECMP 哈希碰撞。为此，NVIDIA DGX SuperPOD 与大量万卡 AI 集群转向轨道优化拓扑（Rail-Optimized Topology） [[15]](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html)。

![轨道优化拓扑配合 PXN 把跨节点通信收敛在同一同号卡交换机内](assets/19-rdma-rocev2-pfc/fig-09.svg)

### 5.1 轨道对齐（`Rail 0..7`）：让同 SU 内 `32–64` 节点的同号卡一跳直通

对照上图审视机内硬件亲和与机外分轨布线规则 [[15]](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html)：
1. **机内 `1:1` PCIe Switch 亲和与 GPUDirect BAR1**：`GPU 0..7` 经机内 NVSwitch 构成 `900 GB/s` 双向无阻塞 Scale-Up 域（见 [NET-18](./18-ai-collective-traffic.md)）。同时每对同号 `GPU-i` 与 `NIC-i` 挂在同一颗专用 PCIe Gen5 Switch 下组成 `1:1` 亲和对（`nvidia-smi topo -m` 显示为 `PIX`），网卡 DMA 直接通过 PCIe BAR1 读写本地 GPU HBM，不跨 CPU Root Complex、不占主机 DDR 内存。
2. **机外按卡号分轨汇聚（`Rail-0` 至 `Rail-1..7`）**：在一个包含 `32–64` 台 8 卡节点（`256`–`512` 张 GPU）的可扩展单元（SU）内，所有节点的 `NIC-0` 统一接入 `Rail-0` Leaf 交换机，所有 `NIC-1` 接入 `Rail-1` Leaf，依此类推构成 8 个平行轨道平面。由于 3D 并行中张量并行（TP=8）留在机内 NVSwitch，跨机数据并行（DP）与流水线并行（PP）天然发生在同号卡（`GPU-k ↔ GPU-k`）之间。整个 SU 内 `32–64` 台节点（如 DGX H100 SuperPOD 每 SU 为 `32` 节点）间的同号卡通信均可在单颗 `Rail-k Leaf` 芯片内一跳（1-Hop）直达，无需上绕 Spine [[15]](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html)。

### 5.2 NCCL PXN（PCIe × NVLink）：借机内 `900 GB/s` 互联消灭跨轨 Spine 绕行

当 MoE 专家并行 `All-to-All` 或跨机环回需要让节点 A 的 `GPU-0` 发包给节点 B 的异号卡 `GPU-3` 时，若直接从 `NIC-0` 发往 `Rail-0 Leaf` 再跨 Spine 路由至 `Rail-3 Leaf`，仍会导致 Spine 拥塞。NVIDIA 自 NCCL 2.12 起引入 PXN（PCIe × NVLink）跨卡代发机制 [[16]](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)：
- 节点 A 的 `GPU-0` 先借机内 `900 GB/s` NVSwitch 将数据转交给本机同轨兄弟卡 `GPU-3`；
- 再由本机直连 `GPU-3` 的 `NIC-3` 经 GPUDirect RDMA 直接把包打入 `Rail-3 Leaf`。

借机内高速互联提前完成「换轨」后，同 SU 内的异号卡 `All-to-All` 同样缩减为 `Rail-3 Leaf` 一跳直通，实测大规模 `All-to-All` 吞吐最高翻倍 [[16]](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)。在跨 SU 万卡集群中，由于所有出机报文已对齐目标轨道，业界研究（如 Rail-Only 架构）甚至提出将上层网络拆分为 8 张物理隔离的两层轨道子网，把单台交换机 PFC 风暴或路由故障的爆炸半径隔离在八分之一平面内（详见 [NET-20](./20-gpu-fabric-sre.md)）。

---

## 第 6 章 · Runbook：RoCEv2 / InfiniBand 集群无损水线核对、PFC 风暴止损与慢流排障清单

遇到 `NCCL WARN ... ibv_poll_cq failed with error 12 (Transport retry counter exceeded)`、集合通信 `busbw` 减半或交换机 PFC 风暴告警时，按以下 12 项端网排障清单逐条收敛：

- [ ] **1. 核查交换机 PFC Watchdog 统计并隔离「死卡风暴」源**：登录相关 Leaf/Spine 执行 `pfcwd show stats`（SONiC）或对应看门狗统计。判据：若某下联口 `STORM DETECTED > 0` 或切入 `drop` 状态（持续暂停达 `100–200 ms` [[14]](https://github.com/sonic-net/SONiC/wiki/PFC-Watchdog-Design)），立即 `cordon` 摘除该节点并执行 `mlxfwreset` 重置网卡固件，严禁关闭 Watchdog。
- [ ] **2. 对比双向 PFC 暂停帧增量定界反压方向**：在慢节点间隔 `5 s` 采集 `ethtool -S <netdev> | grep -E 'prio[0-7]_pause'`。判据：`tx_prio3_pause` 上涨说明本机接收排空慢（查 PCIe 降速或 `nvidia-peermem` 异常）正在向外发反压；`rx_prio3_pause` 上涨且 `tx == 0` 说明下游网络或对端接收慢正在暂停本机发送。
- [ ] **3. 审计双端 QoS 信任模式（严防 `dscp` 与 `pcp` 错配）**：在主机跑 `mlnx_qos -i <netdev>` 并核对直连交换机口配置 [[17]](https://networking-docs.nvidia.com/mlnxofedswum/585112lts/quality-of-service-qos)。判据：三层 RoCEv2 双端必须统一为 `Trust state: dscp`（若交换机误留二层 `pcp`，无 VLAN 的 RoCE 包会全部跌入有损 `Priority 0` 持续丢包），且仅业务无损队列（如 `Priority 3`）开启 PFC。
- [ ] **4. 核验业务载荷 `DSCP 26` 与高优 `CNP DSCP 48` 队列物理隔离**：检查 `/sys/class/infiniband/mlx5_0/tc/1/traffic_class` 与 `/sys/class/net/<netdev>/ecn/roce_np/cnp_dscp`（主线内核可通过 `debugfs` 的 `cc_params/np_cnp_dscp` 查看）。判据：业务 `UDP 4791` 须打 `ToS 106`（`DSCP 26` + `ECT(0)` → `Priority 3`），`cnp_dscp` 必须为 `48`（映射至免暂停 `Strict Priority` 的 `Priority 6`），抓包确认 `tos 0x6a`。
- [ ] **5. 校验端到端巨型帧与 `IBV_MTU_4096` 协商状态**：执行 `ip link show <netdev>`、`ibv_devinfo -d mlx5_0 -v | grep active_mtu` 及 `ping -M do -s 4172 <peer_ip>`。判据：主机与沿途三层交换口 IP MTU 须 `>= 4200 B`（常设 `4200` 或 `9000`），且 `active_mtu: 4096 (5)`，严防退化至 `1024`。
- [ ] **6. 复算并核对端口水线约束（`K_min < K_max < PFC_XOFF < Headroom`）**：按实际最大纤长运行 `python3 tools/arith.py pfc <Gbps> <cable_m> 1200 4224` 审计交换机配置。判据：`400 Gbps`、`100 m` 单优先级预留 `>= 117,415 B`（`114.7 KiB`）；出向 `K_max` 远低于入向 `PFC_XOFF`，且运行期 `ecn_marked_packets` 远高于 `pfc_tx_pause`。
- [ ] **7. 检查 RNIC 硬件重传与乱序计数定位 `error 12` 根因**：执行 `rdma statistic show link mlx5_0/1` 对比差值 [[18]](https://man7.org/linux/man-pages/man8/rdma-statistic.8.html)。判据：稳态下 `packet_seq_err`、`out_of_sequence`、`local_ack_timeout_err`（连续超 `retry_cnt=7` 即报 `error 12`）与 `rnr_nak_retry_err` 增量均须为 `0`；`out_of_buffer > 0` 则查本机 PCIe 拥塞。
- [ ] **8. 验证 DCQCN 收发端硬件计数器咬合**：对比收发双端 `np_ecn_marked_roce_packets`、`np_cnp_sent` 与 `rp_cnp_handled` [[4]](https://dl.acm.org/doi/10.1145/2785956.2787484) [[18]](https://man7.org/linux/man-pages/man8/rdma-statistic.8.html)。判据：若交换机 `ecn_marked_packets` 激增而收端 `np_ecn_marked_roce_packets == 0`，查 ECN 洗白或网卡 `roce_np` 未开；若 `np_cnp_sent > 0` 而发端 `rp_cnp_handled == 0`，查反向 CNP 丢弃。
- [ ] **9. 审计机内 GPU–RNIC PCIe `PIX` 亲和与 ACS 开关**：执行 `nvidia-smi topo -m`、`lsmod | grep nvidia_peermem` 与 `lspci -vvv | grep -E 'LnkSta:|ACSCtl:'`。判据：同号 `GPU-i` 与 `mlx5_i` 物理拓扑必须为 `PIX`（避免 `PHB` 或 `SYS`），且 `ACSCtl` 中 `SrcValid` 为关闭状态；未关 PCIe ACS 会将 P2P 流量重定向绕道 CPU Root Complex，即使拓扑仍显示 `PIX` 也会严重降速。同时确认链路协商跑满 `Gen5 x16 (32GT/s)` 且 `nvidia_peermem` 已加载。
- [ ] **10. 核对轨道连线 LLDP 一致性与 NCCL PXN 状态**：通过交换机 LLDP 表确认所有节点 `NIC-i` 均落在 `Rail-i Leaf` 无交叉错插，并用 `NCCL_DEBUG=INFO` 检查初始化日志 [[15]](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html) [[16]](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)。判据：确认 `NCCL_PXN_DISABLE` 未被置 `1`，日志正常输出 `PXN` 代发启用信息。
- [ ] **11. InfiniBand 专网巡检：验证 `Active` 状态、SM 活性与 `VL15` 计数**：在 IB 节点运行 `ibstat`、`sminfo` 与 `perfquery -x <lid> 1` [[1]](https://www.infinibandta.org/ibta-specification/)。判据：`State: Active`（卡在 `Initializing` 说明 SM 未完成路由下发）、`Rate: 400`；`SymbolErrorCounter`、`PortXmitDiscards` 与管理通道 `VL15Dropped` 增量均为 `0`。
- [ ] **12. 同轨点对点 `ib_write_bw` 基准压测二分定界**：用 `ib_write_bw -d mlx5_0 -s 65536 -q 4 -D 10 --report_gbits` 在同轨相邻两节点间对打 `10 s`。判据：`400 Gbps` 口有效应用层带宽通常可达 `385`–`392 Gbps`；若同轨一跳对打不满 `380 Gbps`，可排除跨 Spine 拥塞，将排查收敛到双端主机/PCIe、直连光模块或该台 Rail Leaf 端口及 MTU/QoS 配置。

---

## 延伸阅读

- [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：标准折叠 Clos 基数公式、收敛比与 ECMP 哈希碰撞模型。
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：片上共享 SRAM 动态阈值 $`\alpha`$ 与通用 DCTCP 浅水位反馈控制。
- [NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md)：`AllReduce` / `All-to-All` 流量算式与同步屏障木桶效应。
- [NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md)：逐包喷洒、UEC 超以太网、KV Cache 传输与光模块闪断排障。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：包含 `tools/arith.py pfc` 在内的全书工程算术速查。
- [从 0 开始 GPU 优化 · 第 17 篇：RDMA 与 GPUDirect 硬件卸载原理](https://zyaochen.github.io/zero-to-gpu/17-rdma/)：CUDA Kernel 视角下的 GPUDirect BAR1 与 IBGDA 门铃卸载。

## 参考文献

[1] InfiniBand Trade Association (IBTA). InfiniBand Architecture Specification Volume 1, Release 1.5 (2021) [https://www.infinibandta.org/ibta-specification/](https://www.infinibandta.org/ibta-specification/)

[2] InfiniBand Trade Association (IBTA). Supplement to InfiniBand Architecture Specification Volume 1 Release 1.2.1 — Annex A17: RoCEv2 (IP Routable RoCE) (2014) [https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/](https://web.archive.org/web/20220527160205/https://cw.infinibandta.org/document/dl/7781/)

[3] IEEE Standards Association. IEEE Std 802.1Qbb-2011: Media Access Control (MAC) Bridges and Virtual Bridged Local Area Networks — Priority-based Flow Control (2011) [https://standards.ieee.org/ieee/802.1Qbb/4361/](https://standards.ieee.org/ieee/802.1Qbb/4361/)

[4] Yibo Zhu, Haggai Eran, Daniel Firestone, Chuanxiong Guo, Marina Lipshteyn, Yehonatan Liron, Jitendra Padhye, Shachar Raindel, Mohamad Haj Yahia & Ming Zhang. Congestion Control for Large-Scale RDMA Deployments (DCQCN) (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787484](https://dl.acm.org/doi/10.1145/2785956.2787484)

[5] Chuanxiong Guo, Haitao Wu, Zhong Deng, Gaurav Soni, Jianxi Ye, Jitu Padhye & Marina Lipshteyn. RDMA over Commodity Ethernet at Scale (ACM SIGCOMM, 2016) [https://dl.acm.org/doi/10.1145/2934872.2934908](https://dl.acm.org/doi/10.1145/2934872.2934908)

[6] Shuihai Hu, Yibo Zhu, Peng Cheng, Chuanxiong Guo, Kun Tan, Jitendra Padhye & Kai Chen. Deadlocks in Datacenter Networks: Why Do They Form, and How to Avoid Them (ACM HotNets, 2016) [https://dl.acm.org/doi/10.1145/3005745.3005760](https://dl.acm.org/doi/10.1145/3005745.3005760)

[7] Adithya Gangidi, Rui Miao, Shengbao Zheng, Sai Jayesh Bondu, Guilherme Goes, Hany Morsy, Rohit Puri, Mohammad Riftadi, Ashmitha Jeevaraj Shetty, Jingyi Yang, Shuqiang Zhang, Mikel Jimenez Fernandez, Shashidhar Gandham & Hongyi Zeng. RDMA over Ethernet for Distributed Training at Meta Scale (ACM SIGCOMM, 2024) [https://dl.acm.org/doi/10.1145/3651890.3672233](https://dl.acm.org/doi/10.1145/3651890.3672233)

[8] Radhika Mittal, Vinh The Lam, Nandita Dukkipati, Emily Blem, Hassan Wassel, Monia Ghobadi, Amin Vahdat, Yaogong Wang, David Wetherall & David Zats. TIMELY: RTT-based Congestion Control for the Datacenter (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787510](https://dl.acm.org/doi/10.1145/2785956.2787510)

[9] Yuliang Li, Rui Miao, Hongqiang Harry Liu, Yan Zhuang, Fei Feng, Lingbo Tang, Zheng Cao, Ming Zhang, Frank Kelly, Mohammad Alizadeh & Minlan Yu. HPCC: High Precision Congestion Control (ACM SIGCOMM, 2019) [https://dl.acm.org/doi/10.1145/3341302.3342085](https://dl.acm.org/doi/10.1145/3341302.3342085)

[10] Radhika Mittal, Alexander Shpiner, Aurojit Panda, Eitan Zahavi, Arvind Krishnamurthy, Sylvia Ratnasamy & Scott Shenker. Revisiting Network Support for RDMA (IRN) (ACM SIGCOMM, 2018) [https://dl.acm.org/doi/10.1145/3230543.3230557](https://dl.acm.org/doi/10.1145/3230543.3230557)

[11] Anuj Kalia, Michael Kaminsky & David G. Andersen. Design Guidelines for High Performance RDMA Systems (USENIX ATC, 2016) [https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia](https://www.usenix.org/conference/atc16/technical-sessions/presentation/kalia)

[12] Richard L. Graham, Devendar Bureddy, Pak Lui, Hal Rosenstock, Gilad Shainer, Gil Bloch, Dror Goldenerg, Mike Dubman, Sasha Kotchubievsky, Vladimir Koushnir, Lion Levi, Alex Margolin, Tamir Ronen, Alexander Shpiner, Oded Wertheim & Eitan Zahavi. Scalable Hierarchical Aggregation Protocol (SHARP): A Hardware Architecture for Efficient Data Reduction (COMHPC@SC, 2016) [https://doi.org/10.1109/COMHPC.2016.006](https://doi.org/10.1109/COMHPC.2016.006)

[13] Kun Qian, Wenxue Cheng, Tong Zhang & Fengyuan Ren. Gentle Flow Control: Avoiding Deadlock in Lossless Networks (ACM SIGCOMM, 2019) [https://dl.acm.org/doi/10.1145/3341302.3342065](https://dl.acm.org/doi/10.1145/3341302.3342065)

[14] SONiC Community. PFC Watchdog Design (SONiC Wiki) [https://github.com/sonic-net/SONiC/wiki/PFC-Watchdog-Design](https://github.com/sonic-net/SONiC/wiki/PFC-Watchdog-Design)

[15] NVIDIA Corporation. NVIDIA DGX SuperPOD Reference Architecture: Scalable Infrastructure for H100 Network Fabrics & Rail-Optimized Topology (2024) [https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html](https://docs.nvidia.com/dgx-superpod/reference-architecture-scalable-infrastructure-h100/latest/network-fabrics.html)

[16] Karthik Mandakolathur (NVIDIA Technical Blog). Doubling all2all Performance with NVIDIA Collective Communication Library 2.12 (2022) [https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)

[17] NVIDIA Corporation. MLNX_OFED Software Documentation (5.8-5.1.1.2 LTS): Quality of Service (QoS) (2022 LTS) [https://networking-docs.nvidia.com/mlnxofedswum/585112lts/quality-of-service-qos](https://networking-docs.nvidia.com/mlnxofedswum/585112lts/quality-of-service-qos)

[18] iproute2 / Linux Foundation. rdma-statistic(8) — RDMA statistic counter configuration (2019) [https://man7.org/linux/man-pages/man8/rdma-statistic.8.html](https://man7.org/linux/man-pages/man8/rdma-statistic.8.html)

[19] Adi Gangidi & James Hongyi Zeng. RoCE networks for distributed AI training at scale. Engineering at Meta (2024) [https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)

---

上一篇：[NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md) · [目录](./README.md) · 下一篇：[NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md)


