# NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位

> **一句话**：当集群迈入 `10,000`–`16,384` 卡规模，五元组静态 ECMP 在低熵 RDMA 大象流下碰撞率达 `87.92%`、闲置三至五成 Spine 带宽，推理 PD 分离把单请求 `1280.00 MiB` KV Cache 搬运压上 `26.84 ms` 红线，数万至逾十万只 `55–70 °C` 的 `400G`/`800G` 光模块则以频繁闪断（按 `1.5%` 年化失效率估算日均数次）与 KP4 FEC 纠错悬崖成为网络侧最高频的物理故障源之一——新一代网络用逐包喷洒 + 网卡硬件乱序重排及 UEC 1.0 缓解碰撞与全网 PFC 依赖，靠 Multus + GPUDirect RDMA 承载零拷贝 KV 专网，并以飞行记录仪 + 二分压测 + 自动自愈力争在 `3 分钟`目标预算内摘除慢节点。
>
> 🎯 **这篇文档解决什么问题**：按 [NET-19](./19-rdma-rocev2-pfc.md) 配齐无损水线后，万卡运维仍面临四大难题：跨轨 `All-to-All` 卡在理论带宽的 `55%–70%`；PD 分离推理误走 `25 Gbps` 容器 TCP 网络致首字延迟（TTFT）超 `429.5 ms`；端口 `Link Up` 且零 PFC 死锁，训练却频繁掉速或触发 `600 s` `NCCL WATCHDOG` 挂死；万卡因单张降级至 `PCIe Gen3 x4` 的亚健康网卡陪跑空转。本篇复算 ECMP 碰撞与 KV 传输算术，拆解包喷洒、UEC 1.0、光模块闪断与 FEC 悬崖，并给出慢节点 `180 s` 定界管线与 13 项清单。
>
> 使用方式：第 1 章演进拆解多 QP、DLB/Flowlet、Spectrum-X 包喷洒与 UEC 1.0 / SRD 免 PFC 传输；第 2 章复算 `4096` 词元 KV 传输耗时，落地 NIXL / Mooncake 与 Multus RDMA 双网；第 3 章剖析 `400G`/`800G` 光模块闪断、MPO-12 污染与 `RS(544,514)` FEC 悬崖；第 4 章构建 Flight Recorder、二分压测与热备自愈闭环；第 5 章提供 13 项线上 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **五元组静态 ECMP 在低熵 RDMA 大象流下易发生极化，`16` 条上联跑 `8` 条流即有 `87.92%` 碰撞率，「逐包喷洒 + 硬件乱序重排」是突破碰撞瓶颈的主流演进方向**。从扩 `4–8` 个 QP 凑源端口熵，到交换机按 `50–250 μs` 间隙切分 Flowlet，再演进至 NVIDIA Spectrum-X 逐包选路（厂商公布有效带宽最高可达 `95%`）与 UEC 1.0 / AWS SRD 原生乱序窗口 + 选择性重传，显著提升多路径利用率并降低对全网 PFC 的依赖 [[5]](https://doi.org/10.1109/MM.2020.3016891) [[6]](https://ultraethernet.org/specification/) [[8]](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)。
- **推理 PD 分离把瞬态显存变成高频跨机流量，`4096` 词元的 `80` 层 GQA 模型单次须搬运 `1280.00 MiB`（`1.25 GiB`）KV Cache，必须走 `400 Gbps` GPUDirect RDMA 专网**。走 `25 Gbps` 容器 TCP 网理想线速耗时达 `429.50 ms`；切至单口 `400 Gbps` RDMA 压至 `26.84 ms`，叠加 `8×400 Gbps` 条带化（`3.36 ms`）或 `61` 层 MLA 压缩（`274.50 MiB`、`5.76 ms`），并由 Multus + SR-IOV 物理隔离 `eth0` 与数据面 [[11]](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin) [[12]](https://www.usenix.org/conference/fast25/presentation/qin) [[14]](https://arxiv.org/abs/2412.19437) [[15]](https://github.com/k8snetworkplumbingwg/multus-cni)。
- **万卡规模下 `400G`/`800G` 光模块是网络侧最高频的物理故障源之一：按大规模部署与年化失效率估算，全网日均可能出现数次失效或闪断冲击路由，越过 `2.4e-4` 的 KP4 FEC 悬崖更会制造「端口 Up 却静默丢包」的灰故障**。有源光模块功耗达 `9–18 W`、壳温 `55–70 °C`，失效率比 NVL72 机内 `≤ 2–3 m` 无源铜缆（DAC，`< 0.1 W`）高一个数量级；突发误码一旦超出 `RS(544,514)` 单码字 `15` 符号上限，便会静默丢弃 RoCE 帧 [[1]](https://arxiv.org/abs/2407.21783) [[3]](https://dl.acm.org/doi/10.1145/3651890.3672265) [[16]](https://standards.ieee.org/ieee/802.3df/11107/)。
- **同步屏障决定了 `16,384` 卡受制于最慢单卡，可组合「飞行记录仪 + 成对压测 + 硬件门禁 + 热备顶替」按 `3 分钟`目标预算自动自愈**。注入 `TORCH_NCCL_TRACE_BUFFER_SIZE` 在 `600 s` 超时前转储卡死序号，对节点执行双机成对并发压测（目标 `< 90 s` 定界），核验 `Pre-FEC BER`、PCIe `Gen5 x16` 与 RNIC 计数后自动 `cordon` 并切入热备续训 [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng) [[18]](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)。

从全书四个核心维度切入：连通与寻址从五元组单路哈希走向逐包多路喷洒，并通过 Multus 为 Pod 挂载 `eth0` 控制网与 `net1..net8` 直通 RDMA 专网；容量与排队消除 ECMP 碰撞浪费，核算每请求 `1.25 GiB` KV 在数十毫秒预算内的线速带宽；故障域与收敛对比 NVL72 铜缆与跨柜光模块失效率，用闪断抑制、双平面冗余与免 PFC 传输阻断抖动扩散；可观测与护栏将光功率 DOM、`KP4 FEC` 直方图、PCIe 速率与飞行记录仪纳入 `180 s` 自愈闭环。

![万卡集群把瓶颈推向负载均衡、KV 专网与光模块稳定性](assets/20-gpu-fabric-sre/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与排障工具 |
|---|---|---|---|
| 第 1 章 · 包喷洒与超以太网 | 为何无损 Clos 跑不满理论带宽？怎样摆脱全网 PFC？ | `arith.py ecmp` 碰撞算式、多 QP、Flowlet、Spectrum-X、UEC 1.0 | `NCCL_IB_QPS_PER_CONNECTION`、`rdma statistic` |
| 第 2 章 · PD 分离与 KV 专网 | Prefill 传 KV 给 Decode 需要多大带宽？容器怎么挂 RDMA？ | `arith.py kvtransfer`、GQA vs MLA、NIXL/Mooncake、Multus SR-IOV | `kubectl describe net-attach-def`、`ib_write_bw` |
| 第 3 章 · 光模块闪断与 FEC 悬崖 | 万卡网络侧什么物理部件最爱坏？为何端口 `Up` 却疯狂重传？ | DAC/ACC 对照 `400G`/`800G` 光模块、`RS(544,514)` KP4 悬崖 | `mlxlink -d mlx5_0 -m -c --rx_fec_histogram --show_histogram`、`ethtool -m` |
| 第 4–5 章 · 慢节点定界与 Runbook | `16,384` 卡挂死如何按 `3 分钟`目标预算抓出真凶？日常巡检看哪 13 项？ | Flight Recorder、双机成对压测、PCIe 降级门禁、热备切换 | `TORCH_NCCL_TRACE_BUFFER_SIZE`、`lspci -vv`、`cordon` |

---

## 第 1 章 · 终结 ECMP 大象流碰撞：从多 QP 负载均衡到包喷洒（Packet Spraying）与超以太网（UEC）

在通用云数据中心里，单台服务器同时承载数千条 TCP 短连接（老鼠流），交换机硬件对报文五元组 `(SrcIP, DstIP, SrcPort, DstPort, Proto)` 做 CRC/XOR 静态哈希选路（ECMP，见 [NET-02](./02-ip-routing-ecmp.md)、[NET-06](./06-clos-topology.md)），靠大数定律即可把流量大致均匀摊平到各条 Spine 上联。然而当负载切换为大模型分布式训练的 `AllReduce` 或 MoE `All-to-All` 时，这一统计假设彻底崩塌——即使按 1:1 无收敛比建好了全双工 `400 Gbps` 折叠 Clos，实测跨机架有效吞吐往往只能跑出理论线速的 `55%–70%`，整整 `30%–50%` 的昂贵 Spine 容量在空转 [[3]](https://dl.acm.org/doi/10.1145/3651890.3672265) [[4]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[8]](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)。

### 1.1 为什么五元组静态 ECMP 在 RDMA 大象流面前失灵：`87.92%` 的生日悖论碰撞

AI 集合通信呈现出极端的「流数极少、单流线速、严格同步」特征（见 [NET-18](./18-ai-collective-traffic.md)）。在轨道优化拓扑中，一台下挂 `16` 张同轨 `400 Gbps` GPU 网卡、上联 `m = 16` 条 `400 Gbps` Spine 链路的 Leaf 交换机，在 Ring `AllReduce` 阶段每张源网卡只向下一跳节点建立 `1` 对 RC QP 长连接，每条流都试图吃满 `400 Gbps` 线速、持续数十毫秒乃至数秒 [[4]](https://dl.acm.org/doi/10.1145/3651890.3672233)。由于 RoCEv2 目的 UDP 端口恒定为 `4791`、协议号恒定为 `17`，静态 ECMP 对同一条 QP 流的所有报文永远计算出同一个出端口索引。

把 $`k`$ 条并发 `400 Gbps` 大象流随机哈希到 $`m`$ 条等开销上联链路，完全等价于经典的「生日悖论」——全无碰撞的概率为 $`\prod_{i=0}^{k-1} \frac{m-i}{m}`$，因此至少发生一次双流抢占同一条 `400 Gbps` 上联链路的碰撞概率为：

$$P_{\text{collision}}(m, k) = 1 - \prod_{i=0}^{k-1} \frac{m - i}{m}$$

一旦两条 `400 Gbps` 大象流在某条 Spine 上联发生碰撞，每条流被迫降速至 `200 Gbps`（或触发 DCQCN 降速与 PFC 反压），而另外一条空闲的 `400 Gbps` 上联链路却滴水未进；受集合通信同步屏障制约，其余所有未碰撞的满速流必须在屏障处停下来干等这两条 `200 Gbps` 受害流。可直接调用全书复算脚本核验 `m = 16` 与 `m = 32` 上联路径下的碰撞率：

```bash
$ python3 tools/arith.py ecmp 16 8
P(at least one ECMP collision) = 87.92%
$ python3 tools/arith.py ecmp 32 16
P(at least one ECMP collision) = 98.96%
```

![16 条等开销路径跑 8 条大象流，ECMP 碰撞率达 87.92%](assets/20-gpu-fabric-sre/fig-02.svg)

将并发大象流数 $`k = 2, 4, 8, 12, 16`$ 代入上式：
- **`16` 条上联路径（`m = 16`）**：`2` 流碰撞率 `6.25%`，`4` 流 `33.35%`，半负载 `8` 流已高达 `87.92%`，`12` 流与 `16` 流更升至 `99.69%` 与 `100.0%`（`16` 流无碰撞概率仅 $`16! / 16^{16} \approx 1.13 \times 10^{-6}`$）[[4]](https://dl.acm.org/doi/10.1145/3651890.3672233)。
- **`32` 条上联路径（`m = 32`）**：`2`、`4`、`8`、`12`、`16` 流碰撞率仍达 `3.12%`、`17.69%`、`61.43%`、`90.62%` 与 `98.96%`。单纯超配带宽无法根治静态哈希极化。

### 1.2 演进第一站：NCCL 多 QP 扩熵与交换机 DLB / Flowlet 空闲切分

在不改网卡乱序逻辑的前提下，早期工程方案从端侧拆流与网侧间隙换路切入：

1. **端侧 NCCL 多 QP 扩熵**：设置 `NCCL_IB_QPS_PER_CONNECTION`（常取 `4–8`）与 `NCCL_IB_SPLIT_DATA_ON_QPS=1` [[20]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)，将单对 GPU 间的 `1` 个 QP 拆为 `4–8` 个独立 QP 并把单条消息均匀切片并行发送（设为 `0` 时则按消息在多 QP 间轮询），借不同 QPN 映射出的外层 UDP 源端口扩充五元组哈希熵。瓶颈：万卡全网 `All-to-All` 时连接基数极大，每连接翻 `8` 倍会使单卡活跃 QP 数突破数万，击穿网卡片上 ICM 高速缓存触发 PCIe 换页抖动，吞吐反降 [[3]](https://dl.acm.org/doi/10.1145/3651890.3672265) [[4]](https://dl.acm.org/doi/10.1145/3651890.3672233)。
2. **网侧 DLB 与 Flowlet 切分**：商用交换芯片（如 Broadcom DLB/GLB，源自 CONGA [[9]](https://dl.acm.org/doi/10.1145/2619239.2626316) 与 LetFlow [[10]](https://www.usenix.org/conference/nsdi17/technical-sessions/presentation/vanini)）监测各上联队列深度；当同一条流相邻突发簇间出现大于多路径时延差的空闲间隙（`50–250 μs`）时，将后续突发（Flowlet）切往最空闲 Spine 口而不产生乱序，使有效利用率升至 `75%–85%`。瓶颈：大张量 `AllReduce` 与长 KV `RDMA Write` 以 `400 Gbps` 连续背靠背发包数十毫秒，包间隙仅数十纳秒，找不到 `50–250 μs` 切分窗口；强压阈值则会触发传统 RNIC `out_of_sequence` 重传风暴（见 [NET-19](./19-rdma-rocev2-pfc.md)）。

### 1.3 演进第二站：逐包喷洒（Packet Spraying）+ 乱序容忍网卡（NVIDIA Spectrum-X 协同范式）

彻底消灭碰撞的最优解是逐包喷洒（Packet Spraying）——源 Leaf 把同一 QP 的 `PSN 101`、`102`、`103` 逐包均匀洒向全部 Spine 链路。多路径排队差虽会导致 `PSN 102` 先于 `PSN 101` 到达，但只要升级接收端智能网卡（RNIC / DPU）在片上硬件吸收重排，即可兼得高带宽利用率与极低重传 [[8]](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)。

![逐包喷洒打平负载，接收网卡硬件重排消除乱序](assets/20-gpu-fabric-sre/fig-03.svg)

以 NVIDIA Spectrum-X（Spectrum-4 `51.2 Tbps` 交换机 + BlueField-3 SuperNIC）为例，其三项硬件机制紧密咬合 [[8]](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)：
1. **交换机逐包自适应路由**：源 Leaf 实时量化各 Spine 上联队列占用，对 RoCEv2 `UDP 4791` 报文逐包动态选路，把 `PSN 101`、`PSN 102`、`PSN 103` 分别送入 `Spine-1`、`Spine-2`、`Spine-3`。
2. **接收网卡硬件乱序重排（DDP & OOO Bitmap）**：报文以 `102 → 101 → 103` 乱序抵达 BlueField-3 SuperNIC 时，单边 `RDMA Write` 载荷凭自描述偏移经 DDP（Direct Data Placement）直接 DMA 写入目标 HBM 对应地址并更新片上乱序位图；待 `PSN 101` 补齐空洞后再按序向 `CQ` 投递 CQE，对上层 NCCL 完全透明。
3. **带内硬件遥测拥塞控制**：Spectrum-4 向报文注入带内拥塞遥测以动态调节 SuperNIC 发送注入速率，按 NVIDIA 公布数据可将大规模集群有效带宽推升至最高约 `95%`（相对传统商用以太网性能提升约 `1.6×`）。

### 1.4 演进第三站：超以太网联盟（UEC 1.0）、AWS SRD 与 Google Falcon——彻底告别全网 PFC

跨厂商超大规模集群更需要一套开放互通且免除全网无损 PFC 依赖的标准协议。云厂商早已在生产专网中验证了这一范式：
- **AWS SRD（IEEE Micro 2020）**[[5]](https://doi.org/10.1109/MM.2020.3016891)：Nitro 网卡将单流分散至多条路径并摆脱交换机 PFC 依赖，允许乱序交付并通过细粒度快速重传绕行故障路径；论文实测其流完成时间（FCT）中位数仅比理想值高 `15%`，尾时延较 TCP 降低 `1–2` 个数量级，最大 FCT 低于 TCP 平均 FCT。
- **Google 1RMA** [[7]](https://dl.acm.org/doi/10.1145/3387514.3405897)：采用无连接（connection-free）设计，摆脱对交换机无损 PFC 的依赖，由硬件提供细粒度时延测量与故障通知、软件控制循环执行基于时延的拥塞控制与速率整形。

2025 年发布首版规范的超以太网联盟（UEC 1.0）[[6]](https://ultraethernet.org/specification/) 将上述架构标准化为 UET（Ultra Ethernet Transport）：① 发送端逐包旋转标准 UDP 源端口熵值，在任意商用交换芯片上实现原生包喷洒；② 网卡硬件内置大乱序窗口位图（PDS）与精准 SACK 选择性重传，偶发尾丢包仅重传单包，不再强制开启全网 `802.1Qbb` PFC；③ 引入零 RTT 轻量上下文与接收端显式信用（Receiver Credit）抑制多打一 Incast。

![从多 QP 凑熵到 UEC 包喷洒，端网协同解除无损枷锁](assets/20-gpu-fabric-sre/fig-04.svg)

横向对照四代路线（上图）：存量 RoCEv2（①②）靠 `4–8` QP 与 `50–250 μs` Flowlet 将有效利用率从 `55%–70%` 提至 `75%–85%` 但受困于 PFC；新建万卡集群可采用 Spectrum-X（③，带内硬件遥测控速，厂商公布最高约 `95%` 有效带宽）或 UEC 1.0 / SRD（④，原生乱序窗口与选择性重传，免全网 PFC 依赖）来缓解碰撞与拥塞扩散。

---

## 第 2 章 · 大模型推理改变网络形态：PD 分离（Prefill-Decode Disaggregation）与 KV Cache 传输网络

如果说分布式训练的网络画像是「周期性同步屏障下的确定性集合通信」，那么近年在线大模型推理架构的一场根本变革——预填充与解码分离（Prefill-Decode Disaggregation，简称 PD 分离）——则在数据中心里催生出一种全新的网络物种：受百毫秒级首字延迟（TTFT）硬约束的非对称、点对点大块显存突发直传网络 [[11]](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin) [[12]](https://www.usenix.org/conference/fast25/presentation/qin) [[13]](https://github.com/ai-dynamo/nixl)。

### 2.1 为什么要把一次推理拆到两组机器上跑：算力密集与访存密集的解耦

自回归推理包含两个硬件瓶颈截然相反的阶段：
1. **Prefill（预填充）**：并行读入全部 Prompt（如 `4096` 词元）算出注意力 KV Cache 并吐出首词元，属算力受限（Compute-Bound），核心 SLO 为首词元延迟（TTFT，`< 300–500 ms`） [[11]](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin)。
2. **Decode（解码）**：每步生成 `1` 个词元却须遍历全量历史 KV Cache，算术强度仅 `1–2 FLOPs/Byte`，属显存带宽受限（Memory-Bandwidth-Bound），核心 SLO 为词元间延迟（ITL，`< 25–50 ms`）。

共部署混跑时，插入长 Prompt Prefill 会把同批正在吐字的 Decode 卡顿上百毫秒导致 ITL 毛刺；分块预填充又会拖慢 TTFT。DistServe（OSDI 2024）[[11]](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin)、Mooncake（FAST 2025）[[12]](https://www.usenix.org/conference/fast25/presentation/qin) 与 NVIDIA Dynamo [[13]](https://github.com/ai-dynamo/nixl) 因此将集群拆为独立 Prefill 池与 Decode 池——代价是 Prefill 算完后必须在数十毫秒预算内把巨量 KV Cache 跨网搬进 Decode 显存。

### 2.2 KV Cache 跨网传输算术：为什么 `25 Gbps` 容器网会直接击穿首字延迟 SLO

对 $`L`$ 层 GQA 模型（$`H_{\text{kv}}`$ 个 KV 头、头维 $`d_h`$、元素字节 $`b_{\text{elem}}`$、序列长 $`S`$），单请求 KV 字节量与在 $`B_{\text{nic}}`$（`Gbps`）链路上的理想传输耗时为：

$$\text{Bytes}_{\text{KV}} = 2 \times L \times H_{\text{kv}} \times d_h \times b_{\text{elem}} \times S, \qquad T_{\text{wire}} = \frac{\text{Bytes}_{\text{KV}} \times 8}{B_{\text{nic}} \times 10^9}$$

取 `80` 层 GQA 主力模型（$`L = 80, H_{\text{kv}} = 8, d_h = 128`$，BF16 $`b_{\text{elem}} = 2\text{ B}`$，单词元 `320 KiB/token`）处理 `S = 4096` 词元请求，用 `tools/arith.py` 复算：

```bash
$ python3 tools/arith.py kvtransfer 80 8 128 2 4096 400
KV cache 1280.00 MiB, wire transfer 26.84 ms
$ python3 tools/arith.py kvtransfer 80 8 128 2 4096 25
KV cache 1280.00 MiB, wire transfer 429.50 ms
```

单请求 KV 高达 `1,342,177,280 B`（`1280.00 MiB` = `1.25 GiB`）。以跨机 KV 预算 `50 ms` 为红线横向核对：

![25G 容器网搬 KV 需 429.5 ms，400G RDMA 压至 26.84 ms](assets/20-gpu-fabric-sre/fig-05.svg)

1. **`25 Gbps`（`25G`）容器 TCP 网**：理想耗时 `429.50 ms`（上图首行 `429.5 ms`），叠加内核拷贝与 PCIe 中转实测超 `550 ms`，直接击穿 TTFT SLO。
2. **`100 Gbps`（`100G`）RoCEv2 与 `400 Gbps`（`400G`）单口 RDMA**：`100G` 耗时 `107.37 ms` 仍超标；`400G` 单口压至 `26.84 ms` 达标（若扩至 `32,768` 词元即 `10,240.00 MiB`，耗时回升至 `214.75 ms`）。
3. **三大减负杠杆**：① FP8（`1 B`）量化将体积减半至 `640.00 MiB`，`400G` 耗时 `13.42 ms`；② MLA 潜空间压缩（如 DeepSeek-V3 `61` 层每层仅缓存 $`512 + 64 = 576`$ 个 BF16 元素，单词元 `70,272 B` ≈ `68.6 KiB/token`，`4096` 词元仅 `287,834,112 B` = `274.50 MiB`，`400G` 耗时 `5.76 ms` [[14]](https://arxiv.org/abs/2412.19437)）；③ `8×400G` 条带化并发直传（整机 `3.2 Tbps` 聚合带宽，每卡传 `160.00 MiB`），理想耗时仅 `3.36 ms`。

### 2.3 零拷贝 KV 传输引擎（NIXL / Mooncake）与 K8s Multus 双平面容器网络

推理实例弹性扩缩频繁且 PagedAttention 显存非连续分页，不能照搬阻塞式 `ncclSend`。Mooncake Transfer Engine [[12]](https://www.usenix.org/conference/fast25/presentation/qin) 与 NVIDIA NIXL [[13]](https://github.com/ai-dynamo/nixl) 采用控制面与数据面双网协同：

![PD 分离借预分配显存块与单边 RDMA，绕过 CPU 搬运 KV](assets/20-gpu-fabric-sre/fig-06.svg)

1. **阶段一（`eth0` 控制面预留句柄）**：网关经 `eth0` 通知 Decode 实例预留 Paged KV 显存块，取回已注册虚拟地址 `va` 与 `32 位` `rkey` 列表随 `4096` 词元请求下发 Prefill。
2. **阶段二（逐层计算与 `400G` RDMA 流式重叠）**：Prefill 每算完一层即异步投递聚合描述符，RNIC 经 PCIe BAR1 抓取显存块走 `400G`/`800G` 专网执行单边 `RDMA Write` 直写远端 HBM（双端零 CPU 拷贝）；前 `79` 层传输与后续层计算重叠，末层以 `Write with Immediate` 触发 CQE 让 Decode 立即接棒解码。

在 Kubernetes（承接 [NET-14](./14-container-cni.md)）中，通过 Multus CNI + SR-IOV（或 `rdma-shared-device-plugin` / `ipoib`）为 Pod 挂载主网 `eth0`（仅跑探针与路由信令）与 `net1..net8` 直通 RNIC（配 `IPC_LOCK` 锁页）[[15]](https://github.com/k8snetworkplumbingwg/multus-cni)：

```yaml
apiVersion: "k8s.cni.cncf.io/v1"
kind: NetworkAttachmentDefinition
metadata:
  name: roce-rail-net
  namespace: llm-serving
spec:
  config: '{
    "cniVersion": "0.3.1",
    "name": "roce-rail-net",
    "plugins": [
      {
        "type": "sriov",
        "vlan": 0,
        "spoofchk": "off",
        "trust": "on",
        "ipam": {"type": "whereabouts", "range": "10.192.0.0/16"}
      },
      {
        "type": "rdma"
      }
    ]
  }'
```

生产红线护栏：NIXL 与 Mooncake 均支持多后端自动降级（如 RDMA 不可用时悄悄退回 TCP Socket）。线上必须显式禁用静默回退至 `eth0` TCP（或对回退计数器配置 P0 熔断告警）——一旦某台机器因 `nvidia-peermem` 未加载或 `/dev/infiniband` 权限漏挂触发 TCP 回退，单实例 `26.84 ms` 的传输会瞬间恶化 16 倍至 `429.50 ms` 以上，还会把宿主机 `25 Gbps` `eth0` 打满导致 Kubelet 心跳断连驱逐。

---

## 第 3 章 · 万卡网络高频物理故障源：光模块闪断（Link Flap）、FEC 纠错悬崖与污染隔离

在百卡实验室里，工程师讨论最多的是路由协议与水线调优；一旦集群规模跨过 `10,000` 张 GPU，最令值班 SRE 头疼的头号杀手既非 BGP Bug，也非交换芯片死机，而是最底层的物理硬件——高速有源光模块（Optical Transceiver） [[1]](https://arxiv.org/abs/2407.21783) [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng) [[3]](https://dl.acm.org/doi/10.1145/3651890.3672265)。

### 3.1 万卡公开故障实证：当 `60,000+` 只光模块同时在高温下全负荷运转

三份万卡公开生产论文揭示了同一物理事实：
- **Meta Llama 3（`16,384` 卡 H100，`54` 天 `419` 次意外中断）**[[1]](https://arxiv.org/abs/2407.21783)：约 `78%` 的意外中断归因于确认或疑似硬件故障，其中 GPU 类问题占比最高（`58.7%`），网络交换机/线缆占 `8.4%`（`35` 次）、网卡占 `1.7%`（`7` 次）。
- **MegaScale（`12,288` 卡）**[[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng) 报告生产中频繁的网卡链路闪断（Link Flapping）会导致训练停顿或掉速；**Alibaba HPN（`15,000` 卡）**[[3]](https://dl.acm.org/doi/10.1145/3651890.3672265) 为降低传统三层 Clos 的复杂度与单点故障面，采用两层双平面（2-tier dual-plane）架构替代三层 Clos。按传统三层 Clos 每张 `400 Gbps` GPU 配套 `6` 只光模块（服务器—Leaf、Leaf—Spine、Spine—Core 各 2 只）估算，`16,384` 卡集群即需约 `98,304` 只光模块（含冗余与管理面逾 `10` 万只）；假设年化失效率 `1.5%`，折合全网日均约 `4` 次物理失效或链路闪断。

### 3.2 机内铜缆（NVL72 DAC）与跨机架光模块的热力学及可靠性鸿沟

为什么 NVIDIA GB200 NVL72 [[17]](https://www.nvidia.com/en-us/data-center/gb200-nvl72/) 坚持在机柜内用 `5,000+` 根无源铜缆背板取代光模块？核心差异在光电转换的功耗密度与热敏感度：

![跨机架光模块功耗与失效率高出机内无源铜缆一个数量级](assets/20-gpu-fabric-sre/fig-07.svg)

1. **无源铜缆 DAC（`≤ 2–3 m`）与有源铜缆 ACC / AEC（`3–7 m`）**：机内 NVL72 背板或同柜 ToR 采用 DAC，零激光器与零 DSP，单端功耗 `< 0.1 W`、壳温 `30–40 °C`，近乎零失效；跨相邻柜采用 ACC / AEC，单端功耗也仅 `1.5–3.5 W`（壳温 `40–50 °C`）。
2. **跨机架 `400G`（`50–500 m`）与 `800G`（`100 m–2 km`）有源光模块**：按主流 MSA 与厂商典型规格，`400G` SR4/DR4 单端功耗常为 `9–12 W`（工作壳温 `55–68 °C`），`800G` OSFP / QSFP-DD 功耗常达 `14–18 W`（`64` 口交换机仅面板光模块发热即可逾 `1,000 W`），壳温常处 `60–70 °C` 区间。高温加速激光器偏置漂移与 PAM4 DSP 失锁，诱发 `10–200 ms` 重训闪断；同时 MPO-12 / MPO-16 多芯端面（单模纤芯仅 `9 μm`）一旦沾染微米级灰尘，便会造成 `2–5 dB` 光衰甚至烧结镀膜。

### 3.3 最凶险的灰故障：`RS(544, 514)` KP4 FEC 纠错悬崖与「不断连静默丢包」

光模块彻底断光（`LOS`）会由 BFD 毫秒级切走；真正凶险的是端口保持 `Link Up`、却持续静默丢帧的光层灰故障，源于 IEEE 802.3df `RS(544, 514)` KP4 FEC 悬崖效应 [[16]](https://standards.ieee.org/ieee/802.3df/11107/) [[19]](https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility)：
- 每个码字含 `544` 个 `10-bit` 符号（`514` 负载 + `30` 校验），硬件单码字最多无损纠正 `15` 个错误符号（`Bin 1`..`Bin 15`），设计安全上限为 `Pre-FEC BER ≤ 2.4e-4`。
- **掩盖期与坠崖期**：当 `Pre-FEC BER` 从 `1e-7` 退化千倍至 `1e-4` 时，错符号数仍 `≤ 15`，全被 FEC 掩盖，MAC 层零丢包；一旦退化越过 `2.4e-4` 逼近 `5e-4`–`1e-3` 或遇 PAM4 连发簇误码使单码字错 `≥ 16` 个符号，`fec_uncorrectable_blocks` 瞬间上升，报文因 FCS CRC 错误（`rx_crc_errors_phy` / `rx_discards_phy`）被丢弃，但因光信号与块同步未断，端口绝不 `Link Down`，直接把 RoCEv2 拖入重传坍缩。

### 3.4 污染隔离与双平面防闪断设计：不让一只脏模块晃动万卡路由

1. **端口闪断自动封禁（Error-Disable）**：在交换机配置 `60 s` 内连续 Flap `≥ 3` 次自动 `errdisable` 关口，防止故障模块反复冲刷 BGP 路由表。
2. **双上联双平面冗余（Alibaba HPN 范式）**[[3]](https://dl.acm.org/doi/10.1145/3651890.3672265)：单张 `400G` 网卡拆 `2×200G` 分支双归属接入独立双 ToR 平面，单只光模块闪断时微秒级切换至存活半平面，实现作业零中断。
3. **FEC 直方图预警门禁**：通过 `mlxlink --rx_fec_histogram --show_histogram` 监控 `Bin 0`..`Bin 15` 分布 [[19]](https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility)；一旦 `Pre-FEC BER > 1e-5` 或高阶 `Bin 10`..`Bin 15` 持续增长，趁 Checkpoint 间隙提前预防性换下。

---

## 第 4 章 · 揪出拖慢一万张卡的那一个慢节点（Straggler）与 NCCL 挂死定位

在无状态微服务集群中，如果 `2,048` 台服务器里有 `1` 台网卡掉速十倍，负载均衡器按最少连接数或异常驱逐即可轻松消化，全站 QPS 损失不足 `0.05%`。而在 `16,384` 张卡（`2,048` 节点）协同推进的大模型同步训练作业中，数据并行 `AllReduce`、流水线并行 `Send/Recv` 与专家并行 `All-to-All` 每隔数百毫秒便构成一道全局硬件同步屏障（见 [NET-18](./18-ai-collective-traffic.md)）——哪怕只有 `1` 张网卡退化或挂死，其余 `16,383` 张健康的 H100/B200 算力卡就只能停在 CUDA Stream 上干等，整座价值数十亿元的算力集群瞬间随着这根最短木板坍缩 [[1]](https://arxiv.org/abs/2407.21783) [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)。

### 4.1 为什么「亚健康慢节点」比硬件直接宕机可怕十倍

如果节点直接掉电或 GPU 抛出 `Xid 79`（掉卡），进程会立刻退出并由调度器精准捕获报错主机名。线上耗费 SRE 最多排障时间的，是不抛致命异常、只导致训练步耗时（Step Time）拉长 `2–10` 倍乃至全网静默卡死在 `Watchdog` 超时里的四类硬件亚健康退化 [[1]](https://arxiv.org/abs/2407.21783) [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng) [[18]](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)：

![单卡亚健康卡死万卡屏障，根因收敛于四类硬件退化](assets/20-gpu-fabric-sre/fig-08.svg)

如故障拆解树所示，四类静默杀手覆盖从光电层到主机总线的完整路径：
1. **光层灰故障（链路 `Up` 却间歇丢帧）**：KP4 FEC 越过 `2.4e-4` 阈值触发 `rx_discards_phy` 丢帧，或频繁链路闪断冲刷路由，令集合通信陷入超时重传。
2. **主机 PCIe 总线静默降速降宽**：受接触不良或信号衰减影响，原本 `PCIe Gen5 x16`（128b/130b 编码下有效单向约 `63.0 GB/s`，原始线速率 `64 GB/s`）的插槽在复位后可能静默降级为 `Gen3 x4`（有效仅 `3.94 GB/s` ≈ `31.5 Gbps`），DMA 带宽下降约 `93.8%` 并向外触发 PFC 反压；BIOS 漏关 PCIe ACS 也会迫使跨卡/卡网 P2P 流量绕行 CPU Root Complex，导致实测带宽大幅下降。
3. **RNIC 传输异常与反压风暴**：网卡固件挂死持续发暂停超 `100–200 ms`，或序列号失步导致 `out_of_sequence` 上升；某张卡卡死在硬件重传中不抛错，会使全网 `16,384` 个进程苦等默认 `600 s` 后同时刷屏 `ProcessGroupNCCL Watchdog Timeout`，淹没首发根因 [[18]](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)。
4. **轨道错插与路由黑洞**：机房维护把 `NIC-i` 误插异号 `Rail` 交换机，或 Spine 等价路由黑洞引起特定跨轨流丢包。

### 4.2 万卡 SRE 自动化定界与自愈流水线：`3 分钟`（`180 s`）内抓出真凶并续训

结合 MegaScale（自检诊断耗时 `< 10 分钟`、从检查点追回进度 `< 15 分钟`）[[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng) 与 Meta Llama 3（PyTorch 与 NCCLX 通信状态追踪快照）[[1]](https://arxiv.org/abs/2407.21783) 的自动化容错思路，工程上可组装如下五步参考闭环，将快检定位与热备切入目标预算压在 `3 分钟`（`180 s`）左右：

![飞行记录仪叠加成对压测，目标 3 分钟隔离慢卡并热备自愈](assets/20-gpu-fabric-sre/fig-09.svg)

1. **NCCL 飞行记录仪秒级还原挂死现场（`10 s`）**：所有健康 Rank 均因等不到上游数据而报相同的超时栈；开启 PyTorch Flight Recorder 环形缓冲可在进程退出前零损耗留存现场 [[18]](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)：

```bash
export TORCH_NCCL_TRACE_BUFFER_SIZE=2000        # 环形缓冲记录最近 2000 条集合通信事件
export TORCH_NCCL_DUMP_ON_TIMEOUT=1             # Watchdog 600 s 触发前自动落盘全 Rank 追踪
export TORCH_NCCL_DESYNC_DEBUG=1                # 开启跨 Rank 进度失步比对
export TORCH_NCCL_HEARTBEAT_TIMEOUT_SEC=600     # 守护线程心跳超时阈值（600 s）
```

汇总分析器在 `10 s` 内比对全量追踪文件：若 `16,383` 个 Rank 已进入 `collective_seq_id = 84920` 的 `started` 态，唯独 `Rank 5107` 停在 `84919`，则该宿主机即为本地卡死源；若全员 `started` 未完成，结合 `NCCL_DEBUG=INFO` 环序 [[20]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html) 与未确认 WQE 即可锁定故障网卡边 `(Node A mlx5_3 ↔ Node B mlx5_3)`。

2. **双机成对并发压测（目标 `< 90 s`）**：针对「不挂死但每步慢一倍」的拖尾故障，可借鉴 MegaScale 同 ToR 邻居 `all-reduce` 自检思路 [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)，在典型 `2,048` 节点规模下按相邻双机分成 `1,024` 对并发运行 `mpirun -np 16 -H nodeA:8,nodeB:8 all_reduce_perf -b 512M -e 2G -f 2 -g 1`（示例首轮约 `30 s`）：健康 `8×400 Gbps` 节点对 `busbw` 通常在 `360–385 GB/s` 区间，含慢节点的异常对会显著掉速（如跌至数十 `GB/s`）；次轮用健康基准机与该对两节点分别交叉复测，即可锁定唯一慢节点。
3. **硬件核验、隔离封禁与热备续训（`120 s` → `180 s`）**：`120 s` 内自动采集嫌疑机 `mlxlink` BER、PCIe `LnkSta` 与 `rdma statistic` 铁证建单；`150 s` 执行 `kubectl cordon` 加污点并关停高频闪断交换机口；`180 s`（`3 分钟`）内由 Kueue / Slurm 从热备池切入健康节点重编通信环，加载最近 Checkpoint 自动续训。

---

## 第 5 章 · Runbook：万卡 AI 集群光模块巡检、NCCL 超时挂死与慢节点隔离清单

当万卡训练作业触发 `NCCL WATCHDOG Timeout`、整体 MFU 莫名下跌超过 `10%`，或 PD 分离推理集群出现 TTFT p99 毛刺上升时，按以下 13 项可量化操作清单由光层、总线层、RDMA 层至调度层逐项核验止损：

- [ ] **1. 采集光模块数字诊断（DOM）收发光功率与壳温红线**：在主机执行 `sudo mlxlink -d mlx5_0 -m` [[19]](https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility) 或 `sudo ethtool -m <netdev>`。判据：模块温度 `Module Temperature` 须 `< 68 °C`（超 `70 °C` 触发高温告警查机柜风道或液冷背门）；多模/硅光各通道接收光功率 `Rx Power` 须 `> -8.0 dBm` 且 `4`/`8` 条通道间极差 `< 2.5 dB`（若单通道下降超 `3 dB`，优先用光纤端面显微镜排查 MPO-12 灰尘污染并用一键清洁笔处理）。
- [ ] **2. 审计 KP4 FEC 纠错悬崖与高阶符号错误直方图（防静默丢包）**：执行 `sudo mlxlink -d mlx5_0 -c --rx_fec_histogram --show_histogram` 查看物理误码率与 `RS(544,514)` 错误分布 [[16]](https://standards.ieee.org/ieee/802.3df/11107/) [[19]](https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility)。判据：`Effective Physical Errors`（Post-FEC）必须恒为 `0`；原始 `Raw Physical BER`（Pre-FEC BER）健康基线须 `< 1e-5`，一旦逼近或越过 `2.4e-4` 悬崖线，或直方图中高阶 `Bin 12`..`Bin 15` 出现持续增长、交换机 `fec_uncorrectable_blocks > 0`，立即判定为亚健康灰故障模块并预约摘除。
- [ ] **3. 排查光模块秒级闪断（Link Flap）计数并启用交换机自动封禁**：执行 `ip -s link show <netdev>`（检查 `carrier_changes`）及 `mlxlink -d mlx5_0 --show_counters`，并在交换机侧检查端口 `flap` 历史。判据：运行期 `24 h` 内端口 `carrier_changes` 增量须为 `0`；若某口在 `60 s` 内连续闪断 `≥ 3` 次，交换机闪断抑制策略必须自动将其置为 `errdisable` 关停，严禁放任脏模块在环内反复冲刷 BGP 路由表 [[3]](https://dl.acm.org/doi/10.1145/3651890.3672265)。
- [ ] **4. 核验 GPU 与 RNIC PCIe `Gen5 x16` 链路协商速率与宽度（防静默降级）**：遍历全部设备执行 `sudo lspci -vv -s <BDF> | grep -E 'LnkCap:|LnkSta:'`。判据：`LnkSta` 实际协商速率与宽度必须与 `LnkCap` 完全一致——H100/B200 与 `400G`/`800G` 网卡须跑满 `Speed 32GT/s (ok), Width x16 (ok)`（`PCIe Gen5 x16`）；一旦抓到 `Downgraded` 字样（如跌至 `Gen3 x4` `Speed 8GT/s, Width x4`），立即下线整机重插或报修主板。
- [ ] **5. 核查 RNIC 物理层 CRC 丢帧与传输层乱序/重传计数**：间隔 `10 s` 采集 `ethtool -S <netdev> | grep -E 'rx_crc_errors_phy|rx_discards_phy|tx_discards_phy'` 与 `rdma statistic show link mlx5_0/1` [[4]](https://dl.acm.org/doi/10.1145/3651890.3672233)。判据：`rx_crc_errors_phy` 增量 `> 0` 直指本段光纤/光模块越过 FEC 悬崖；传统无包喷洒 RoCEv2 下 `out_of_sequence`、`packet_seq_err` 与 `local_ack_timeout_err` 稳态增量须为 `0`（若开启包喷洒，则重点监控硬件乱序窗口溢出计数而非普通乱序包计数）。
- [ ] **6. 开启并解析 PyTorch NCCL Flight Recorder 定位 `600 s` 超时挂死真凶**：确认训练容器已注入 `TORCH_NCCL_TRACE_BUFFER_SIZE=2000` 与 `TORCH_NCCL_DUMP_ON_TIMEOUT=1` [[18]](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)。判据：挂死转储后运行官方解析脚本比对各 Rank 最大 `collective_seq_id`——落后全组 `1` 个序号未进入 `started` 的节点即为本地卡死源；全员 `started` 未完成则顺着未收到 `ACK` 的 Ring 边定位故障网卡对。
- [ ] **7. 执行双机成对 `nccl-tests` 交叉压测快速定位慢节点**：参考 MegaScale 同 ToR 邻居 `all-reduce` 自检思路 [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)，在维护态下对可疑节点池按相邻双机并发执行 `mpirun -np 16 -H nodeA:8,nodeB:8 all_reduce_perf -b 512M -e 2G -f 2 -g 1`。参考判据（目标约 `90 s` 内完成）：`8×400 Gbps` 节点对 `2 GiB` 消息的跨机 `busbw` 须 `≥ 360 GB/s`；低于 `320 GB/s` 的配对再与健康基准节点交叉单测一轮，精准剥离唯一掉速机器。
- [ ] **8. 校验负载均衡策略与多 QP / 包喷洒开关对齐**：在经典三层 RoCEv2 Clos 中核查 `NCCL_IB_QPS_PER_CONNECTION`（建议 `4` 或 `8`，但须保证单卡总活跃 QP 数 `< 8,192` 以免击穿 ICM 缓存）及交换机 DLB（`50–250 μs` 间隙）配置 [[4]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[20]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)；在 Spectrum-X 或 UEC 环境中核查交换机自适应路由（AR）与网卡硬件乱序重排（OOO DDP）已双端同步开启 [[6]](https://ultraethernet.org/specification/) [[8]](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)。判据：跨轨多对多 `alltoall_perf` 有效带宽须达到物理线速的 `85%–95%`。
- [ ] **9. 审计 K8s PD 分离推理 Pod 的 Multus RDMA 辅网卡与 `IPC_LOCK` 挂载**：进入 Prefill / Decode 容器执行 `ip -br addr`、`ls -l /dev/infiniband/` 与 `ulimit -l` [[15]](https://github.com/k8snetworkplumbingwg/multus-cni)。判据：除 `eth0` 外，`net1`..`net8` 高速接口须全部 `UP` 且 MTU `>= 4200 B`，`/dev/infiniband/uverbs0..7` 齐全，`memlock` 为 `unlimited`（防止 `ibv_reg_mr` 锁页失败）。
- [ ] **10. 严防 KV Cache 传输静默回退至 `25 Gbps` `eth0` 容器 TCP 网络**：监控宿主机 `sar -n DEV 1` 并核对 NIXL / Mooncake 传输后端日志与传输配置（如在 NIXL 的 `device_list` 与底层 UCX 的 `UCX_TLS`/`UCX_NET_DEVICES` 中显式限定 RDMA 传输与网卡，在 Mooncake Transfer Engine 初始化参数中显式指定 `protocol=rdma` 及对应 RDMA 设备；若推理进程同时使用 NCCL 集合通信，再另配 `NCCL_SOCKET_IFNAME=^eth0,docker0`）[[12]](https://www.usenix.org/conference/fast25/presentation/qin) [[13]](https://github.com/ai-dynamo/nixl) [[20]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)。判据：高并发推理期 `eth0` 吞吐应维持在 `< 1–2 Gbps` 纯信令水平，单条 `4096` 词元（`1280.00 MiB`）GQA KV 跨机传输 p99 耗时须 `< 40 ms`（单口 `400G` 理论 `26.84 ms`），严禁出现 `eth0` 跑满 `25 Gbps` 的回退事故。
- [ ] **11. 核对 GPUDirect RDMA 内核模块 `nvidia_peermem` 与拓扑亲和性**：在推理与训练节点运行 `lsmod | grep nvidia_peermem` 与 `nvidia-smi topo -m`。判据：`nvidia_peermem` 引用计数 `> 0`（未加载会导致 KV 传输被迫经主机内存 Bounce Buffer 中转，耗时翻倍且打爆 CPU 内存带宽），且每对 `(GPU_i, mlx5_i)` 拓扑关系均为 `PIX`（严禁退化为 `SYS`）。
- [ ] **12. 执行故障节点标准化隔离（Cordon + Taint）与热备自愈切换**：确认节点硬件亚健康后立即执行：
  ```bash
  kubectl cordon <bad-node>
  kubectl taint nodes <bad-node> ai.sre/net-degraded=fec-or-pcie:NoSchedule --overwrite
  ```
  参考判据：按目标预算将故障节点在 `150 s` 内移出可调度池并打上明确退化原因标签，由热备池健康节点接管 Rank 恢复训练（参考 MegaScale 故障剔除与检查点快恢复实践 [[2]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)），修复重验通过 `ib_write_bw`（单口 `>= 385 Gbps`）与 `24 h` 零未纠错 FEC 后方可 `uncordon` 放回生产池。
- [ ] **13. 边界巡检：区分机柜内铜缆（NVL72 DAC）与跨机架光模块排障路径**：若慢链路落在 NVL72 机柜内部 Scale-Up 域，通过 `nvidia-smi nvlink -s` 与 `nvidia-smi nvlink -e` 检查 NVLink 通道速率与 CRC 错误计数（排查背板连接器就位状态而非光功率）[[17]](https://www.nvidia.com/en-us/data-center/gb200-nvl72/)；若落在跨机架 Scale-Out 域，则严格遵循第 1–3 项光层 DOM + KP4 FEC 流程。判据：NVLink 全通道处于满速激活态且 `Replay / Recovery Error` 增量为 `0`。

---

## 延伸阅读

- 📎 [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)：容器网络命名空间底层开销剖析，解释为何 `eth0` veth 数据面扛不住百吉比特 KV 搬运。
- 📎 [NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md)：`AllReduce` / `All-to-All` 流量算术与万卡同步屏障木桶效应推导。
- 📎 [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：Verbs 单边直写、Go-Back-N 丢包坍缩、PFC 缓冲算术与轨道优化底座。
- 📎 [NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md)：汇总全书排障决策树与历年公开重大网络故障复盘索引。
- 📎 [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：收录 `tools/arith.py ecmp` 与 `tools/arith.py kvtransfer` 在内的全部工程公式速查。
- 📎 [从 0 开始 GPU 优化 · 第 20 篇：万卡集群可靠性、静默数据损坏（SDC）与容错训练](https://zyaochen.github.io/zero-to-gpu/20-reliability/)：从 GPU 计算单元、HBM ECC 到异步秒级 Checkpoint 的算力侧容错全景。
- 📎 [从 0 开始 vLLM · 第 15 篇：Prefill-Decode 分离架构与 KV Cache 路由实战](https://zyaochen.github.io/zero-to-vllm/15-pd-disagg/)：推理引擎内部 Paged KV 块调度、前缀缓存复用与 PD 配比算术。
- 📎 [SRE-RunBook · 第 23 篇：AI 基础设施可靠性工程与慢节点治理](https://zyaochen.github.io/sre-runbook/23-ai-infra-reliability/)：从集群级 SLO、热备池水位到自动化巡检自愈系统的平台侧实践。
- 📎 [CTL-19｜训练作业控制](https://zyaochen.github.io/sre-control/19-training-job-control/)（SRE-Control）：训练作业侧的慢节点检测、隔离与重启预算

## 参考文献

[1] Abhimanyu Dubey, Abhinav Jauhri, Abhinav Pandey, Abhishek Kadian, Ahmad Al-Dahle, et al. (Meta AI). The Llama 3 Herd of Models (arXiv:2407.21783, 2024) [https://arxiv.org/abs/2407.21783](https://arxiv.org/abs/2407.21783)

[2] Ziheng Jiang, Haibin Lin, Yinmin Zhong, Qi Huang, Yangrui Chen, Zhi Zhang, Yanghua Peng, Xiang Li, et al. MegaScale: Scaling Large Language Model Training to More Than 10,000 GPUs (USENIX NSDI, 2024) [https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)
[3] Kun Qian, Yongqing Xi, Jiamin Cao, Jiaqi Gao, Yichi Xu, Yu Guan, Binzhang Fu, Xuemei Shi, et al. Alibaba HPN: A Data Center Network for Large Language Model Training (ACM SIGCOMM, 2024) [https://dl.acm.org/doi/10.1145/3651890.3672265](https://dl.acm.org/doi/10.1145/3651890.3672265)

[4] Adithya Gangidi, Rui Miao, Shengbao Zheng, Sai Jayesh Bondu, Guilherme Goes, Hany Morsy, et al. RDMA over Ethernet for Distributed Training at Meta Scale (ACM SIGCOMM, 2024) [https://dl.acm.org/doi/10.1145/3651890.3672233](https://dl.acm.org/doi/10.1145/3651890.3672233)

[5] Leah Shalev, Hani Ayoub, Nafea Bshara & Erez Sabbag (AWS). A Cloud-Optimized Transport Protocol for Elastic and Scalable HPC (IEEE Micro, 2020) [https://doi.org/10.1109/MM.2020.3016891](https://doi.org/10.1109/MM.2020.3016891)

[6] Ultra Ethernet Consortium (UEC). Ultra Ethernet Specification 1.0 Overview & Transport Layer Architecture (Linux Foundation, 2025) [https://ultraethernet.org/specification/](https://ultraethernet.org/specification/)

[7] Arjun Singhvi, Aditya Akella, Dan Gibson, Thomas F. Wenisch, Monica Wong-Chan, Sean Clark, et al. (Google). 1RMA: Re-envisioning Remote Memory Access for Multi-tenant Datacenters (ACM SIGCOMM, 2020) [https://dl.acm.org/doi/10.1145/3387514.3405897](https://dl.acm.org/doi/10.1145/3387514.3405897)

[8] NVIDIA Corporation. Turbocharging Generative AI Workloads with NVIDIA Spectrum-X Networking Platform (NVIDIA Technical Blog, 2023) [https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/](https://developer.nvidia.com/blog/turbocharging-ai-workloads-with-nvidia-spectrum-x-networking-platform/)

[9] Mohammad Alizadeh, Tom Edsall, Sarang Dharmapurikar, Ramanan Vaidyanathan, Kevin Chu, Andy Fingerhut, Vinh The Lam, Francis Matus, Rong Pan, Navindra Yadav & George Varghese. CONGA: Distributed Congestion-Aware Load Balancing for Datacenters (ACM SIGCOMM, 2014) [https://dl.acm.org/doi/10.1145/2619239.2626316](https://dl.acm.org/doi/10.1145/2619239.2626316)

[10] Erico Vanini, Rong Pan, Mohammad Alizadeh, Parvin Taheri & Tom Edsall. Let It Flow: Resilient Asymmetric Load Balancing with Flowlet Switching (USENIX NSDI, 2017) [https://www.usenix.org/conference/nsdi17/technical-sessions/presentation/vanini](https://www.usenix.org/conference/nsdi17/technical-sessions/presentation/vanini)

[11] Yinmin Zhong, Shengyu Liu, Junda Chen, Jianbo Hu, Yibo Zhu, Xuanzhe Liu, Xin Jin & Hao Zhang. DistServe: Disaggregating Prefill and Decoding for Goodput-optimized Large Language Model Serving (USENIX OSDI, 2024) [https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin)

[12] Ruoyu Qin, Zheming Li, Weiran He, Jialei Cui, Feng Ren, Mingxing Zhang, Yongwei Wu, Weimin Zheng & Xinran Xu. Mooncake: Trading More Storage for Less Computation — A KVCache-centric Architecture for Serving LLM Chatbot (USENIX FAST, 2025) [https://www.usenix.org/conference/fast25/presentation/qin](https://www.usenix.org/conference/fast25/presentation/qin)

[13] NVIDIA Corporation. NVIDIA Dynamo & NIXL (NVIDIA Inference Xfer Library) Open-Source Architecture Documentation (2025) [https://github.com/ai-dynamo/nixl](https://github.com/ai-dynamo/nixl)

[14] DeepSeek-AI. DeepSeek-V3 Technical Report (arXiv:2412.19437, 2024) [https://arxiv.org/abs/2412.19437](https://arxiv.org/abs/2412.19437)

[15] Kubernetes Network Plumbing Working Group. Multus CNI & SR-IOV/RDMA Secondary Network Attachment Specification (2024) [https://github.com/k8snetworkplumbingwg/multus-cni](https://github.com/k8snetworkplumbingwg/multus-cni)

[16] IEEE Standards Association. IEEE Std 802.3df-2024: IEEE Standard for Ethernet Amendment 9: Media Access Control Parameters for 800 Gb/s and Physical Layers and Management Parameters for 400 Gb/s and 800 Gb/s Operation (2024) [https://standards.ieee.org/ieee/802.3df/11107/](https://standards.ieee.org/ieee/802.3df/11107/)

[17] NVIDIA Corporation. NVIDIA GB200 NVL72 (2024) [https://www.nvidia.com/en-us/data-center/gb200-nvl72/](https://www.nvidia.com/en-us/data-center/gb200-nvl72/)

[18] PyTorch Contributors. Flight Recorder for Debugging Stuck Jobs (PyTorch Tutorials, 2024) [https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html](https://pytorch.org/tutorials/prototype/flight_recorder_tutorial.html)

[19] NVIDIA Corporation. mlxlink Utility — NVIDIA Firmware Tools (MFT) v4.38.0 Documentation (2026) [https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility](https://networking-docs.nvidia.com/mftswum/4.38.0/mlxlink-utility)
[20] NVIDIA Corporation. NCCL Environment Variables Reference (NCCL_IB_QPS_PER_CONNECTION, NCCL_IB_SPLIT_DATA_ON_QPS, NCCL_SOCKET_IFNAME) (2024) [https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)

---

上一篇：[NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md) · [目录](./README.md) · 下一篇：[NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md)


