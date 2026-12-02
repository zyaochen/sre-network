# NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面

> **一句话**：传统云原生微服务依靠万级独立“老鼠流”的统计复用容忍 `3:1` 超分与毫秒级抖动，而大模型训练与推理以少量确定性 `GiB` 级“大象流”叠加全员同步屏障——`16` 路等价路径跑 `8` 条大象流的五元组 ECMP 碰撞概率高达 `87.92%`，单条慢链路拖尾 `60 ms` 即可让 `16,384` 张 GPU 集体空转损失 `25%` 算力；这迫使 AI 服务器在物理上劈出超节点 `NVLink`（双向 `900–1800 GB/s`）Scale-Up 平面、每卡 `1:1` 独享 `400/800 Gbps` RDMA Scale-Out 平面与独立前端存储管理网三张隔离网络。
>
> 🎯 **这篇文档解决什么问题**：熟悉数据中心 Clos（[NET-06](./06-clos-topology.md)）与云原生容器网络（[NET-14](./14-container-cni.md)～[NET-17](./17-netpol-ebpf-observability.md)）的 SRE 初管 GPU 集群时，常遇四类现场：交换机平均利用率仅 `45%`，训练耗时却翻倍且部分上行口 `100%` 满载；整机 `8` 张 `400 Gbps` 网卡在 `iperf3` 下跑满线速，`nccl-tests` 总线带宽（`busbw`）却从 `46 GB/s` 跌至 `18 GB/s`；把张量并行（`TP`）跨机切分或把 MoE 专家并行（`EP`）铺在普通 TCP 网，GPU 算力利用率（MFU）跌破 `15%`；一次 TB 级 Checkpoint 写盘直接拖垮相邻训练作业的集合通信。本篇从集合通信模型、并行负载映射与机内硬件拓扑逐一拆解。
>
> 使用方式：第 1 章对比老鼠流与大象流，推算 ECMP 碰撞率与同步屏障放大效应；第 2 章拆解四大集合原语及 `TP`/`PP`/`DP`/`EP` 的带宽延迟映射；第 3 章剖析三网分离硬件架构与 `GPUDirect RDMA` 零拷贝路径；第 4 章讲解 `nccl-tests` 四级验收与 `PCIe ACS` 降级排障；上架验收请直翻第 5 章 12 项量化 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **AI 集合通信以“少数周期性线速大象流 + 全员同步屏障”击穿了云数据中心依赖多年的统计复用假设**。微服务单机并发超 `10,000` 条独立 `KiB` 短流，大数定律平滑峰值；分布式训练每张 GPU 仅维持 `1–4` 个 RDMA 队列对（QP），单次同步达数百 `MiB` 至数 `GiB` [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233)。`16` 条等价路径并发 `8` 条大象流时，五元组 ECMP 碰撞率高达 `87.92%`；在全员同步屏障下，`16,384` 卡中 `1` 张网卡重传拖尾即迫使其余 `16,383` 张卡停机空等 [[2]](https://arxiv.org/abs/2407.21783)。
- **`AllReduce` 等价于 `ReduceScatter + AllGather`，千卡以上必须用 $`O(\log_2 N)`$ 双二叉树替代 $`O(N)`$ 环形拓扑**。`N` 卡对体积 $`D`$ 执行 Ring AllReduce，每卡收发总量为 $`2\frac{N-1}{N}D`$ [[3]](https://doi.org/10.1016/j.jpdc.2008.09.002)，`busbw = algbw × 2(N-1)/N` [[7]](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)。`8` 卡在 `400 GB/s`、`5 us` 步延迟下同步 `1 GiB` 搬运 `1.750 GiB`、耗时 `4.77 ms`；扩至 `4,096` 卡跑 `64 MiB` 分桶时，Ring 串行 `8,190` 步仅步延迟就达 `40.95 ms`（总计 `43.63 ms`），而双二叉树凭 `24` 步对数深度稳压在 `2.80 ms` [[4]](https://doi.org/10.1016/j.parco.2009.09.001) [[5]](https://developer.nvidia.com/blog/massively-scale-deep-learning-training-nccl-2-4/)。
- **并行策略严格锁定承载平面：`TP` 困在超节点 `NVLink` 域，`MoE EP` 跨机 `All-to-All` 成为东西向头号瓶颈**。`TP` 每层前反向共触发 `2–4` 次不可隐藏同步通信 [[8]](https://arxiv.org/abs/1909.08053)，严禁跨出超节点；`EP=64` 下每卡 `4,096` token（`7,168 B`、`top-8`）单层往返达 `441.00 MiB/GPU`，在 `400 Gbps` 网卡上理想线速耗时 `9.25 ms`，叠加专家负载倾斜后直接决定集群 MFU 上限 [[11]](https://arxiv.org/abs/2412.19437)。
- **AI 节点演化出 Scale-Up、Scale-Out 与前端存储三网物理隔离架构**。Scale-Up 靠 `NVLink + NVSwitch` 提供双向 `900 GB/s`（H100）至 `1800 GB/s`（`1.8 TB/s`，GB200 NVL72 跨 `72` 卡铜缆背板）带宽 [[13]](https://www.nvidia.com/en-us/data-center/nvlink/)；Scale-Out 按每卡 `1:1` 配 `400/800 Gbps` RDMA 网卡，经同级 PCIe Gen5 Switch（单向 `64 GB/s`）与 `nvidia-peermem` 实现 `GPUDirect RDMA` 零拷贝 [[14]](https://docs.nvidia.com/cuda/gpudirect-rdma/index.html)；前端 `100/200 Gbps` 网卡独立承载 K8s 控制面与 TB 级 Checkpoint 写盘 [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233)。
- **新节点入池必过 `nccl-tests` 四级门禁，BIOS 漏关 `PCIe ACS` 会使跨机吞吐静默跌去六成以上**。默认开启 `ACSCtl: SrcValid+` 会把同级 P2P 事务强行重定向回 CPU Root Complex，打断 `GPUDirect RDMA` 并回退主机内存弹跳缓冲，使 `400 Gbps`（`50 GB/s`）网卡实测 `busbw` 从 `46 GB/s` 跌至 `18 GB/s` [[15]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)。

将全书四个核心维度落到 AI GPU 基础设施：**连通与寻址**厘清机内 `NVLink` 域、`PCIe Switch` 亲和层级（`NV#`/`PIX`/`PHB`/`SYS`）与跨机轨道（Rail）寻址边界；**容量与排队**用 `algbw`/`busbw`、步进延迟 $`\alpha`$ 与带宽项 $`\beta`$ 精确核算四大集合原语耗时及 `18` 倍层间带宽断层；**故障域与收敛**揭示 `87.92%` ECMP 哈希极化与全员同步屏障如何将单链路抖动放大为万卡停摆；**可观测与护栏**建立从 `nvidia-smi topo -m`、`ACSCtl` 审计、`NCCL_DEBUG=INFO` 到 `nccl-tests` 门禁的交付标准。

![AI 负载按延迟与吞吐劈出三张物理隔离网络平面](assets/18-ai-collective-traffic/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与定量判据 | 首选排障与核验命令 |
|---|---|---|---|
| 第 1 章 · 老鼠流与大象流反差 | 为何平均带宽未满却频繁拥塞，且 `1` 条慢链路能卡住上万张 GPU？ | 低熵大象流、`87.92%` ECMP 碰撞、全员同步屏障木桶效应 | `python3 tools/arith.py ecmp 16 8`、交换机端口水位 |
| 第 2 章 · 原语与并行映射 | `TP`/`PP`/`DP`/`EP` 各自发什么包、多大流量、该跑在哪张网上？ | Ring $`2\frac{N-1}{N}D`$、双二叉树 $`O(\log_2 N)`$、MoE `All-to-All` `441.00 MiB/GPU` | `python3 tools/arith.py allreduce`、`alltoall` |
| 第 3 章 · 三网分离硬件拓扑 | 为何一台 `8` 卡服务器要插 `10` 张网卡，且网卡不能乱插槽位？ | `NVSwitch` `900–1800 GB/s`、`PIX` 同级 P2P、`GPUDirect RDMA`、存储网隔离 | `nvidia-smi topo -m`、`nvidia-smi nvlink -s` |
| 第 4 章 · `nccl-tests` 验收与排障 | 单卡测速正常，跨机集合通信 `busbw` 掉到 `18 GB/s` 怎么定位？ | 四级阶梯压测、`GDRDMA`/`PXN` 日志、`PCIe ACS` 弹跳缓冲回退 | `all_reduce_perf`、`lspci -vvv \| grep ACSCtl` |
| 第 5 章 · 节点交付 Runbook | 新批次 GPU 节点上架入池前，哪 12 项硬件与带宽门禁必须全绿？ | PCIe 协商速率、`nvidia_peermem`、NUMA 亲和与集合原语基线 | 12 项带刚性阈值的核验清单 |

## 第 1 章 · 云微服务流量与 AI 集合通信的根本反差：老鼠流统计复用 vs 大象流全员同步

把一套在百万核云原生微服务集群上稳定运行多年的 Leaf-Spine 以太网原封不动搬来跑千卡大模型训练，往往在第一个 `AllReduce` 同步步就会遭遇吞吐腰斩。根源在于两类工作负载的底层流量概率分布完全相反 [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[18]](https://dl.acm.org/doi/10.1145/3651890.3672265)。

### 1.1 传统云原生网络的基石假设：万级老鼠流、大数定律与超分收敛比

通用云数据中心（[NET-06](./06-clos-topology.md)、[NET-16](./16-gateway-service-mesh.md)）中的微服务 RPC、缓存与存储访问构成典型的**老鼠流（Mouse Flows）**：

1. **流数庞大且短命**：单机并发新建数千至 `10,000+` 条 TCP/QUIC 连接，载荷仅数 `KiB–MiB`，持续数毫秒。
2. **异步独立，统计复用成立**：海量请求随机到达，大数定律抹平峰值，ToR 交换机按 `3:1–4:1` 收敛比超分仍能平稳运行，缓冲需求缩减至 $`\text{BDP}/\sqrt{N}`$（见 [NET-09](./09-microburst-kernel-bypass.md)）。
3. **尾延迟影响局部化**：单条连接重传多等 `20 ms`，仅拖慢 **`1` 个端到端用户请求**，其余 `9,999` 条连接不受波及。

工作负载切换为大语言模型分布式训练或大规模推理后，三条前提同时失效 [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233)。

![AI 集合通信以低熵大象流与同步屏障击穿统计复用](assets/18-ai-collective-traffic/fig-02.svg)

如图 2 所示，AI 集合通信呈**周期性、确定性、低熵大象流（Elephant Flows）**特征：全集群按“前向计算 → 反向求导 → 集合通信 → 参数更新”锁步推进；进入通信窗的同一微秒，全场 GPU 同时喷射数百 `MiB` 至数 `GiB` 张量块，把 `400/800 Gbps` 网卡瞬间推至 `100%` 线速；计算窗到来时流量又齐刷刷归零，且五元组流熵几近枯竭。

### 1.2 低熵大象流击穿五元组 ECMP：为什么 `16` 路跑 `8` 流碰撞率高达 `87.92%`

标准 Spine-Leaf 网络中，Leaf 交换机按报文五元组哈希对上行等价路径数 $`m`$ 取模选路，以保障单流保序（见 [NET-02](./02-ip-routing-ecmp.md)、[NET-07](./07-dc-bgp-bfd.md)）。微服务 `10,000+` 条短流源端口高度离散，负载偏差低于 `5%`；而在 RoCEv2 集合通信下，NCCL 在跨机 GPU 对之间仅建 `1–4` 个持久队列对（QP，UDP 目的端口固定 `4791`）[[1]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[6]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html)。若一台 ToR 下挂 `8` 张 `400 Gbps` 网卡、上联 `16` 条 `400 Gbps` 等价链路，通信期 `8` 张卡各发 `1` 条 `400 Gbps` 大象流，只要 `≥2` 条流哈希到同一上行口，二者就只能平分带宽各降为 `200 Gbps`。

将 $`k`$ 条均匀随机流投向 $`m`$ 条等价路径，至少发生一次碰撞的概率服从生日问题公式：

$$
P(\text{collision}) = 1 - \prod_{i=0}^{k-1} \frac{m - i}{m}
$$

用 `tools/arith.py` 对三组路径规模复算：

```bash
$ python3 tools/arith.py ecmp 16 8
P(at least one ECMP collision) = 87.92%
$ python3 tools/arith.py ecmp 8 8
P(at least one ECMP collision) = 99.76%
$ python3 tools/arith.py ecmp 32 8
P(at least one ECMP collision) = 61.43%
```

在 `1:1` 无超分的 `8` 上行口上，`8` 条大象流静态哈希碰撞率高达 **`99.76%`**；路径翻倍至 `16` 条仍有 **`87.92%`** 碰撞率；扩至 `32` 条仍达 **`61.43%`**。Meta（SIGCOMM 2024）实测证实，低熵 RDMA 大象流使传统五元组 ECMP 剧烈极化，部分上行口长期 `100%` 拥塞触发 PFC 反压而邻口闲置，迫使其引入 QP 扩增（QP Scaling）与路由规划缓解碰撞 [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233)；阿里云 HPN（SIGCOMM 2024）亦指出五元组哈希在千卡大象流下可折损 `30%–50%` 吞吐，需在网卡与轨道拓扑层重构 [[18]](https://dl.acm.org/doi/10.1145/3651890.3672265)（详见 [NET-19](./19-rdma-rocev2-pfc.md)、[NET-20](./20-gpu-fabric-sre.md)）。

### 1.3 全员同步屏障（Synchronous Barrier）的木桶效应：`1` 条慢链路如何瘫痪 `16,384` 张卡

同步随机梯度下降（Synchronous SGD）下，第 $`t+1`$ 步前向传播严格依赖全集群在第 $`t`$ 步完成梯度全局归约，`N` 卡集群单步耗时 $`T_{\text{step}}`$ 取决于全场**最慢的那一张卡**：

$$
T_{\text{step}} = \max_{i \in \{0, \dots, N-1\}} \left( T_{\text{comp}, i} + T_{\text{comm}, i}^{\text{exposed}} \right)
$$

对照图 3 算例：设 `16,384` 张 H100 集群正常计算耗时 $`T_{\text{comp}} = 160\text{ ms}`$、暴露通信耗时 $`T_{\text{comm}} = 20\text{ ms}`$，理想步时为 `180 ms`。若慢节点 `GPU k` 因哈希碰撞、光模块误码重传或 PFC 反压，通信拖尾延长 `60 ms` 至 `80 ms`（`240 ms` 完结）：

![单卡通信拖尾 60 ms 会借同步屏障让全集群算力空转 25%](assets/18-ai-collective-traffic/fig-03.svg)

在 `180–240 ms` 窗口内，`GPU 0..16382` 共 **`16,383` 张健康 GPU** 被迫停在同步屏障前干等 `60 ms`，直至 `240 ms` 才全员解锁进入 `240–260 ms` 的下一轮（`Step+1`）：单步从 `180 ms` 拉长至 `240 ms`，有效算力跌至 $`180 / 240 = 75\%`$——**`1` 条慢链路拖尾 `60 ms`，直接蒸发全集群 `25%` 算力**！Meta Llama 3 `405B` 报告记录了单集群 **`16,384` 张 H100** 连续 `54` 天训练中的 `466` 次中断及隐性慢链路冲击：网卡高温降频或光模块 FEC 纠错率升高无需断链，即可借同步屏障显著拉低整座万卡集群的 MFU [[2]](https://arxiv.org/abs/2407.21783)。因此 AI 网络治理的核心指标从来不是均值，而是 **p999 尾延迟、`1:1` 无阻塞拓扑与慢节点秒级隔离**。

## 第 2 章 · 四大集合通信原语与并行策略的网络映射（TP / PP / DP / EP）

要算清一张 GPU 网络到底需要多少带宽、能容忍多少微秒延迟，必须先把上层深度学习框架（PyTorch Distributed、Megatron-LM、DeepSpeed）发出的通信请求，还原为底层通信库 **NCCL（NVIDIA Collective Communications Library）** 的四大集合通信原语 [[6]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html)。

> **单位口径约定**：遵循全书规范，链路线速采用比特率 `Gbps`（$`10^9\text{ bit/s}`$），而 PCIe、NVLink 与 NCCL 报告的算法带宽（`algbw`）/ 总线带宽（`busbw`）统一采用十进制字节带宽 **`GB/s`**（$`1\text{ GB/s} = 10^9\text{ B/s}`$，因此 `400 Gbps` 网卡的理论单向字节线速恰好为 `50 GB/s`）；显存张量与分桶体积采用二进制 **`MiB` / `GiB`**（$`1\text{ GiB} = 1024^3\text{ B} \approx 1.0737\text{ GB}`$）。

### 2.1 四大集合通信原语拆解：为什么 `AllReduce` 等价于 `ReduceScatter + AllGather`

假设通信组内共有 $`N`$ 张 GPU（编号 `Rank 0` 至 `Rank N-1`），每张卡持有一份字节数为 $`D`$（或均分为 $`N`$ 个大小为 $`D/N`$ 的分片）的张量：

1. **`ReduceScatter`（规约散播）**：每张卡输入完整长度 $`D`$ 的私有张量（如本地算出的梯度），跨 $`N`$ 张卡按位置逐元素求和（Sum）或取最大后，**每张卡仅保留属于自己的那 $`1/N`$ 分片结果**（大小 $`D/N`$）。
2. **`AllGather`（全收集）**：每张卡输入自己独有的长度 $`D/N`$ 分片（如 ZeRO-3 分片存储的模型参数），向全场广播收集后，**每张卡最终都拿到拼齐的完整长度 $`D`$ 张量**。
3. **`AllReduce`（全归约）**：每张卡输入长度 $`D`$ 的私有张量，跨全组求和后，**每张卡都拿到完整的长度 $`D`$ 全局求和结果**。在数学语义与最优工程实现上，一次长度 $`D`$ 的 `AllReduce` 严格等价于**先做一次 `ReduceScatter`（每卡拿到 $`1/N`$ 全局和），紧接着做一次 `AllGather`（把各卡的 $`1/N`$ 全局和广播拼齐）** [[3]](https://doi.org/10.1016/j.jpdc.2008.09.002) [[9]](https://arxiv.org/abs/1910.02054)。正是利用这一等价拆解，Microsoft ZeRO 与 PyTorch FSDP 不再让每张卡冗余保存完整参数与优化器状态，将原本一整块 `AllReduce` 拆解到前向传播前的按需 `AllGather` 与反向传播后的梯度 `ReduceScatter` 中，在总通信字节数分毫不增的前提下把单卡静态显存占用削减为原来的 $`1/N`$ [[9]](https://arxiv.org/abs/1910.02054) [[10]](https://arxiv.org/abs/2304.11277)。
4. **`All-to-All`（全交换 / 个性化全互发）**：每张卡将本地数据切成 $`N`$ 份**各不相同**的专属消息，将第 $`j`$ 份精准发送给 `Rank j`，同时从所有对端接收属于自己的第 $`i`$ 份。与 `AllGather` 广播同一份数据截然不同，`All-to-All` 是稀疏混合专家模型（MoE）跨卡分发（Dispatch）与合并（Combine）token 的唯一核心通道，在网络上瞬间形成 $`N \times (N-1)`$ 全网格并发流量矩阵 [[11]](https://arxiv.org/abs/2412.19437)。

### 2.2 Ring AllReduce 定量建模与 NCCL `algbw` / `busbw` 换算公式

为什么 `nccl-tests` 输出里会同时印出 `algbw`（Algorithm Bandwidth）和 `busbw`（Bus Bandwidth）两列数字，且二者相差近两倍？答案藏在 Patarasuk 与 Yuan（JPDC 2009）证明的 **Ring AllReduce（环形全归约）** 带宽最优算法里 [[3]](https://doi.org/10.1016/j.jpdc.2008.09.002)。

将 $`N`$ 张 GPU 首尾相连排成一条逻辑单向环（`Rank 0 → Rank 1 → … → Rank N-1 → Rank 0`），把每张卡上大小为 $`D`$ 的张量均分为 $`N`$ 个数据块（每块大小 $`D/N`$）：

- **第一阶段 `ReduceScatter`（共 $`N-1`$ 步）**：在每一步中，每张 GPU 同时向环上下游邻居发送 `1` 个数据块（$`D/N`$），并从上游邻居接收 `1` 个数据块累加到本地对应分片。经过整整 $`N-1`$ 步传递后，每张卡恰好持有一个汇聚了全部 $`N`$ 张卡贡献的完整求和分片。此阶段每张卡累计发送字节数为 $`\frac{N-1}{N}D`$。
- **第二阶段 `AllGather`（共 $`N-1`$ 步）**：每张卡以自己持有的那块最终求和分片为起点，沿环再做 $`N-1`$ 步接力转发（只覆盖写入、不再相加）。再经 $`N-1`$ 步后，所有 $`N`$ 张卡均集齐全部 $`N`$ 个分片。此阶段每张卡又发送了 $`\frac{N-1}{N}D`$。

两阶段相加，完成一次字节数为 $`D`$ 的 Ring AllReduce，每张 GPU 网卡（或 NVLink 端口）实际向链路上注入的物理字节总量 $`V_{\text{Ring}}`$ 与总串行步数 $`S_{\text{Ring}}`$ 分别为：

$$
V_{\text{Ring}} = 2 \cdot \frac{N - 1}{N} \cdot D, \qquad S_{\text{Ring}} = 2(N - 1)
$$

注意这个美妙的性质：当卡数 $`N \to \infty`$ 时，系数 $`2\frac{N-1}{N} \to 2`$，**单卡所需搬运的数据量收敛为恒定的 $`2D`$，完全不随 GPU 规模 $`N`$ 膨胀**！为了屏蔽不同卡数 $`N`$ 与不同原语对物理硬件吞吐评估的干扰，NCCL 官方性能规范定义了统一的换算口径 [[7]](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)：假设一次耗时为 $`t`$ 秒的集合通信输入张量为 $`D`$ 字节，则算法带宽 `algbw` 与折算到硬件瓶颈链路的**总线带宽 `busbw`** 为：

$$
\text{algbw} = \frac{D}{t}, \qquad \text{busbw}_{\text{AllReduce}} = \text{algbw} \times \frac{2(N - 1)}{N}
$$

对于单阶段原语 `ReduceScatter`、`AllGather` 与均匀路由 `All-to-All`，其每卡实际跨卡发送量为 $`\frac{N-1}{N}D`$，因此换算系数减半为 $`\text{busbw} = \text{algbw} \times \frac{N-1}{N}`$ [[7]](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)。**SRE 在验收硬件网络是否跑满规格时，永远只看 `busbw`**——它直接对应单卡 NVLink 或 RDMA 网卡实际跑出的物理字节吞吐率！

设单步跨跳基础延迟（含核函数同步、PCIe/RDMA 门铃与交换转发）为 $`\alpha`$，单卡可用总线带宽为 $`B`$（单位 `GB/s`），则 Ring AllReduce 的理想完成耗时遵循 Hockney $`\alpha`$-$`\beta`$ 模型：

$$
T_{\text{Ring}}(D, N) = 2(N - 1)\alpha + \frac{2(N - 1)}{N} \cdot \frac{D}{B}
$$

以单台 8 卡 H100 服务器机内同步 `1 GiB`（$`1,073,741,824\text{ B} \approx 1.0737\text{ GB}`$）梯度张量为例，设 NVLink 实测有效 `busbw` 为 `400 GB/s`，单步延迟 $`\alpha = 5\ \mu\text{s}`$，调用 `tools/arith.py` 验算：

```bash
# 1 GiB 张量，8 张 GPU，400 GB/s 总线带宽，5 us 单步延迟
$ python3 tools/arith.py allreduce 1 8 400 5
ring volume 1.750 GiB, ideal time 4.77 ms
```

逐步核对图 4 中的每一项数字：`1 GiB` 张量均分为 `8` 份，每块恰好 `128 MiB`；第一阶段 `ReduceScatter` 走 `7` 步搬运 `0.875 GiB`（`896 MiB`），第二阶段 `AllGather` 再走 `7` 步搬运 `0.875 GiB`；全程 `14` 步累计搬运 **`1.750 GiB`**（十进制 `1.879 GB`），带宽传输耗时 $`1.879\text{ GB} / 400\text{ GB/s} = 4.70\text{ ms}`$，加上 `14` 步延迟 $`14 \times 5\ \mu\text{s} = 0.07\text{ ms}`$，总耗时精准落在 **`4.77 ms`**，换算倍率 `busbw = 1.75 × algbw`。

![8 卡 Ring AllReduce 经 14 步搬运 1.750 GiB 耗时 4.77 ms](assets/18-ai-collective-traffic/fig-04.svg)

### 2.3 千卡规模的延迟墙：从 $`O(N)`$ 环形步进到 $`O(\log_2 N)`$ 双二叉树

Ring AllReduce 在单机或数十卡大张量下近乎理想，但扩至千卡以上时，公式第一项**线性步进延迟 $`2(N-1)\alpha`$** 会彻底失控 [[5]](https://developer.nvidia.com/blog/massively-scale-deep-learning-training-nccl-2-4/)。以 PyTorch DDP/FSDP 默认 **`64 MiB`** 梯度分桶（$`67.11\text{ MB}`$）、跨机 `400 Gbps` RDMA（理想满线速 `busbw = 50 GB/s`）、单跳步延迟 $`\alpha = 5\ \mu\text{s}`$ 为例：

- **`8` 卡**：Ring 走 `14` 步，步延迟 `0.07 ms`，传输 `2.35 ms`，合计 **`2.42 ms`**；
- **`64` 卡**：Ring 走 `126` 步，步延迟 `0.63 ms`，传输 `2.64 ms`，合计 **`3.27 ms`**；
- **`256` 卡**：Ring 走 `510` 步，步延迟 `2.55 ms` 已逼近传输项 `2.67 ms`，合计 **`5.22 ms`**；
- **`1,024` 卡**：Ring 串行 `2,046` 步，步延迟烧掉 **`10.23 ms`**，总耗时 **`12.91 ms`**（同步 `1 GiB` 时 `arith.py allreduce 1 1024 50 5` 搬运 `1.998 GiB` 总计 `53.14 ms`）；
- **`4,096` 卡**：Ring 串行 **`8,190` 步**，每块切碎至 `16 KiB`，仅步进延迟就暴涨至 **`40.95 ms`**，总耗时达 **`43.63 ms`**！

为破除千卡延迟墙，NCCL `2.4` 引入了 **双二叉树算法（Double Binary Tree AllReduce）** [[4]](https://doi.org/10.1016/j.parco.2009.09.001) [[5]](https://developer.nvidia.com/blog/massively-scale-deep-learning-training-nccl-2-4/)：单棵二叉树虽将深度压至 $`\log_2 N`$，但半数叶子节点只发不收浪费一半带宽；双二叉树同时构建角色互补的 `Tree A` 与 `Tree B`（在 `Tree A` 做内部节点的卡在 `Tree B` 做叶子节点），数据对半切分双树并发流水，既吃满全双工带宽 $`2D / B`$，又把串行步数压至对数级 $`2\log_2 N`$：

$$
T_{\text{Tree}}(D, N) \approx 2 \log_2(N)\alpha + \frac{2D}{B}
$$

代入同组 `64 MiB`、`50 GB/s`、`5 us` 参数，从 `8` 卡扩至 `64`、`256`、`1,024` 直至 **`4,096` 卡**，双二叉树步数仅从 `6` 步增至 **`24` 步**（步延迟 `0.03 ms` → **`0.12 ms`**），总耗时依次为 **`2.71 ms`**、**`2.74 ms`**、**`2.76 ms`**、**`2.78 ms`** 与 **`2.80 ms`**，在 `4,096` 卡下比 Ring 快出 **`15.6` 倍**（见图 6）。生产中 NCCL 按张量大小与拓扑自动在 `Ring`、`Tree` 及硬件多播 `NVLS` 间动态切换 [[6]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html)。

![千卡规模下 Ring 步数延迟失控，双二叉树稳压在 2.80 ms](assets/18-ai-collective-traffic/fig-06.svg)

### 2.4 四维并行策略（TP / PP / DP / EP）向物理网络的映射

千亿至万亿参数模型必须组合四维并行（4D Parallelism），不同并行维度的流量指纹直接锁定了其物理承载平面（见图 5）。

![TP 锁死超节点 NVLink，MoE EP 把跨机 All-to-All 推上瓶颈](assets/18-ai-collective-traffic/fig-05.svg)

#### 1. 张量并行（TP）：逐层阻塞同步，严禁跨出 Scale-Up 超节点

Megatron-LM 张量并行将层内 Attention 与 MLP 矩阵按列再按行切分 [[8]](https://arxiv.org/abs/1909.08053)。行切分输出局部和后必须当场执行阻塞式 `AllReduce`（开启序列并行时拆为等量 `ReduceScatter` + `AllGather`）：**每层前反向共触发 `2–4` 次不可隐藏同步通信**（`80` 层模型单微批次阻塞 `320` 次）。每次同步数十 `MiB` 在 H100 `NVLink` 上仅需约 `0.15 ms`，若跨机走 `400 Gbps` 以太网则膨胀近 `9` 倍至 `1.3 ms+`，故 **`TP` 必须严格限制在单机 `NVSwitch` 或整机柜 `NVL72` 超节点域内**。

#### 2. 流水线并行（PP）：跨阶段低频点对点，适配跨机柜链路

`PP` 按层深切分模型，仅在相邻阶段交界处通过 **`Send / Recv`** 传递微批次边界激活值（数 `MiB` 至数十 `MiB`），频次最低、体积最小，编排器总是将 **`PP` 边界置于跨机柜或跨 Pod 链路上** [[2]](https://arxiv.org/abs/2407.21783)。

#### 3. 数据并行（DP / FSDP / ZeRO）：分桶流水与计算重叠

标准 DDP 在反向求导中分桶异步 `AllReduce`；ZeRO-3 与 FSDP 则逐层异步预取 `AllGather` 并在反向后触发 `ReduceScatter` [[9]](https://arxiv.org/abs/1910.02054) [[10]](https://arxiv.org/abs/2304.11277)。其数百 `MiB` 至数 `GiB` 流量运行在独立 CUDA Stream 上，只要跨机 `400/800 Gbps` RDMA 持续 `busbw` 达标即可大部分隐藏在计算耗时内。

#### 4. 专家并行（EP）：同步 `All-to-All` 与路由倾斜把网络推向极限

DeepSeek-V3（`671B` 总参数、`256` 专家选 `top-8`）等稀疏 MoE 模型将专家分散在 **`EP=64` 张 GPU** 上，每个 MoE 层均需执行 **Dispatch（分发）** 与 **Combine（合并）** 两次全员同步 **`All-to-All`** [[11]](https://arxiv.org/abs/2412.19437)。设每卡单微批次 **`4,096` token**、隐藏表示 **`7,168 B`**（`FP8`）、激活 **`top-8`**、**`EP=64`**、网卡 **`400 Gbps`**，均匀路由下远端占比 $`63/64`$，往返通信量为：

$$
V_{\text{A2A}} = 2 \times N_{\text{tok}} \times k \times H_{\text{bytes}} \times \frac{\text{EP} - 1}{\text{EP}}
$$

调用 `tools/arith.py` 验算：

```bash
$ python3 tools/arith.py alltoall 4096 7168 8 64 400
dispatch+combine 441.00 MiB/GPU, ideal wire 9.25 ms
```

仅**单层 MoE** 前向传播，每卡即需收发 **`441.00 MiB/GPU`**（若 Combine 用 `BF16` 回传更达 `661.50 MiB/GPU`），在 `400 Gbps` 满线速下光串行发包就占 **`9.25 ms`**！一旦热门专家遭遇 `2` 倍路由倾斜，目标网卡瞬间承受 `63` 打 `1` 的 **Incast 拥塞**，单卡耗时翻倍至 `18.5 ms+` 并拖停全组 `64` 卡。这正是 DeepSeek-V3 设计 `DualPipe` 与 `IBGDA` 跨机直发核函数 [[11]](https://arxiv.org/abs/2412.19437)，以及 NVIDIA 推出整柜 `72` 卡 **GB200 NVL72** 将 `EP=64` 收拢进 `1800 GB/s` Scale-Up 域的根本动因 [[13]](https://www.nvidia.com/en-us/data-center/nvlink/)。

## 第 3 章 · 为什么 AI 服务器长出两张网（甚至三张网）：Scale-Up、Scale-Out 与前端存储/管理网

普通云宿主机只需插 `2` 张 `25 Gbps` 或 `100 Gbps` 网卡做主备绑定（Bonding），既走业务流量又走存储和管理；而走进一座大模型机房，每台标准 8 卡 GPU 服务器背后都密密麻麻插着 **`10` 张甚至 `12` 张高速网卡**，机箱内部还铺设着独立的交换背板。这种独特的“一机三网”物理形态（见图 7），正是第 2 章四维并行流量需求在硬件工程上的必然解。

![八卡节点靠 PCIe 交换机实现零拷贝，把存储与计算网彻底拆开](assets/18-ai-collective-traffic/fig-07.svg)

### 3.1 Scale-Up 超节点平面：从 PCIe Gen5 / NUMA 拓扑到 NVSwitch 整机柜铜缆背板

**Scale-Up（纵向扩展 / 超节点网）** 专职承载亚毫秒敏感的 `TP` 与高密 `EP`。主板现成的 **PCIe Gen5 x16**（`32.0 GT/s`、`128b/130b` 编码）理论**单向峰值仅 `64 GB/s`（双向 `128 GB/s`）** [[12]](https://pcisig.com/specifications/pciexpress/)，远不足以匹配 H100 `3,350 GB/s` 的显存带宽。且双路服务器内 `nvidia-smi topo -m` 呈现严格的五档拓扑距离：

- **`NV#`（如 `NV18`）**：经 `18` 条 **NVLink** 或 `NVSwitch` 全互联，完全旁路 PCIe 与 CPU；
- **`PIX`**：GPU 与配对 RDMA 网卡共挂在**同一颗专用 PCIe Switch** 下，是跨机 `GPUDirect RDMA` 零拷贝的黄金路径；
- **`PXB`**：穿越多级 PCIe Switch，未进入 CPU 根复合体；
- **`PHB` / `NODE`**：上绕同颗 CPU 插槽（`NUMA 0/1`）内的 **PCIe Root Complex**，x86 根复合体对跨端口 P2P 分片限制严苛，吞吐显著劣化 [[14]](https://docs.nvidia.com/cuda/gpudirect-rdma/index.html)；
- **`SYS`**：横跨双路 CPU 间的 **UPI / Infinity Fabric 插槽总线**，延迟激增且 `GPUDirect RDMA` 往往失效。

为此，NVIDIA 构建了独立的 **NVLink + NVSwitch** Scale-Up 交换平面 [[13]](https://www.nvidia.com/en-us/data-center/nvlink/)：8 卡 HGX H100 经 `18` 条 NVLink 4 与 `4` 颗 NVSwitch 提供每卡 **`450 GB/s` 单向 / `900 GB/s` 双向**无阻塞带宽；整机柜 **GB200 NVL72** 借 NVLink 5（每卡 **`900 GB/s` 单向 / `1800 GB/s`（`1.8 TB/s`）双向**）与 `5,000+` 根背部无源铜缆、`9` 台交换托盘将无阻塞 Scale-Up 域扩至 **`72` 张 GPU**（整柜双向 `130 TB/s`）。

### 3.2 Scale-Out 东西向计算平面：`1:1` 网卡配比与 `GPUDirect RDMA` 零拷贝直通

铜缆半径仅限柜内 `1–2 m`，跨柜扩展万卡依赖第二张专网——**Scale-Out（后端东西向计算网）**。图 8 对数坐标清晰标出了层间悬崖：B200 NVLink 5 单向达 **`900 GB/s`**，而跨机 **`400 Gbps` RDMA 网卡（ConnectX-7）** 单向线速仅 **`50 GB/s`**（最新 **`800 Gbps` ConnectX-8** 为 **`100 GB/s`**），**超节点内外存在 `9` 至 `18` 倍单向带宽断层** [[13]](https://www.nvidia.com/en-us/data-center/nvlink/) [[17]](https://www.nvidia.com/en-us/networking/ethernet-adapters/)！

![超节点与跨机网卡存在 18 倍单向带宽断层，ACS 误开再砍六成](assets/18-ai-collective-traffic/fig-08.svg)

为守住稀缺的跨机带宽，AI 节点遵循两条硬件准则：

1. **每张 GPU 按 `1:1` 独享一张 `400/800 Gbps` RDMA 网卡**：整机配齐 **`8` 张后端网卡**，每 `2` 张 GPU 与 `2` 张网卡共挂 `1` 颗 PCIe Gen5 Switch（整机 `4` 颗）构成纯净 **`PIX` 闭环** [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[17]](https://www.nvidia.com/en-us/networking/ethernet-adapters/)。
2. **启用 `GPUDirect RDMA` 显存零拷贝**：加载 **`nvidia-peermem`** 内核模块后，GPU 驱动将 HBM 显存的 PCIe `BAR1` 物理地址直接注册给 `ib_core` [[14]](https://docs.nvidia.com/cuda/gpudirect-rdma/index.html)，RDMA 网卡穿过同级 PCIe Switch（单向 `64 GB/s` 足以喂满 `400 Gbps` 的 `50 GB/s` 线速）直接读写 GPU HBM，实现 **`0` 次主机内存拷贝与 `0` CPU 干预**。

### 3.3 前端存储与管理平面：为什么绝不能让 Checkpoint 写盘混入后端计算网

除 `8` 张后端网卡外，AI 服务器还在宿主机 CPU Root Complex 下另插 **`2` 张 `100 Gbps`（单向 `12.5 GB/s`）或 `200 Gbps` 以太网卡** 组建**前端管理与存储网** [[1]](https://dl.acm.org/doi/10.1145/3651890.3672233) [[2]](https://arxiv.org/abs/2407.21783)：

- **隔离 TB 级 Checkpoint 刷盘突发**：大模型每 `10–30 min` 需将数 `TiB` 权重与优化器状态高速写入并行文件系统（Lustre、GPFS、3FS）[[2]](https://arxiv.org/abs/2407.21783)。若与 RoCEv2 共网，存储突发会瞬间撑满交换机浅缓冲触发 PFC 反压，借同步屏障卡死相邻训练任务。
- **控制面与裸金属 RDMA 隔离**：`kubelet`、镜像拉取、样本流读取与监控均走前端 Linux TCP/IP 栈；后端 `8` 张 RDMA 网卡直通训练容器独占、不配默认路由，杜绝杂散 TCP 包混入无损计算平面。

## 第 4 章 · 用 nccl-tests 建立集群网络验收基线：读懂 algbw、busbw 与拓扑降级

云原生集群可用 `iperf3` 验收，但在 AI 集群里，**`iperf3` 乃至 `ib_write_bw` 全绿的节点，跑分布式训练仍可能慢一倍以上**。因 `ib_write_bw` 默认只测“主机内存到主机内存”的单流 RDMA Verbs，绕过了显存 `BAR1` 映射、PCIe Switch P2P、NVLink 接力与多卡同步屏障。验收 AI 节点的黄金标准是 **`nccl-tests`**（`all_reduce_perf`、`alltoall_perf`、`reduce_scatter_perf`、`all_gather_perf`）[[7]](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)。

### 4.1 四级阶梯压测方法论：从单机 Scale-Up 到全集群 Scale-Out 二分定界

面对大批量新交付节点，直接拉起全集群压测一旦低分根本无法区分机内硬件还是交换网故障，必须按**“单机 → 双机 → 单机柜 → 全集群”四级阶梯**逐级定界（见图 9）：

![按单机、双机、跨插槽、跨机柜四级阶梯定位 busbw 降级根因](assets/18-ai-collective-traffic/fig-09.svg)

1. **第一级：单机 8 卡压测（检验 Scale-Up `NVLink` / `NVSwitch`）**  
   单机启动 `8` 进程（每进程绑 `1` 卡，贴合真实 DDP/FSDP 进程模型，不用单进程 `-g 8`），扫描 `8 MiB–8 GiB`：
   ```bash
   mpirun --allow-run-as-root -np 8 -x NCCL_DEBUG=WARN \
     ./build/all_reduce_perf -b 8M -e 8G -f 2 -g 1 -w 5 -n 20
   ```
   **量化基线**：8×H100（NVLink 4 单向 `450 GB/s`）在 `4–8 GiB` 段的 `busbw` 须达 **`360–400 GB/s`**（门禁 **`≥ 350 GB/s`**，`NVLS` 可达 `450–480 GB/s`）；8×B200（NVLink 5 单向 `900 GB/s`）门禁 **`≥ 700 GB/s`**，且 `#wrong = 0`。不达标直查 NVLink 掉线或 `nvidia-fabricmanager` 异常。

2. **第二级：相邻双机 16 卡配对压测（检验 `GPUDirect RDMA` 与网卡线速）**  
   将机柜内节点两两配对，锁定后端 `8` 张 `400 Gbps` RDMA 网卡与 RoCEv2 GID：
   ```bash
   mpirun --allow-run-as-root -np 16 -N 8 -H gpu-node01:8,gpu-node02:8 \
     -x NCCL_DEBUG=INFO -x NCCL_DEBUG_SUBSYS=INIT,NET \
     -x NCCL_IB_HCA=mlx5_0,mlx5_1,mlx5_2,mlx5_3,mlx5_4,mlx5_5,mlx5_6,mlx5_7 \
     -x NCCL_IB_GID_INDEX=3 -x NCCL_SOCKET_IFNAME=bond0 \
     ./build/all_reduce_perf -b 8M -e 8G -f 2 -g 1 -w 5 -n 20
   ```
   **量化基线**：扣除帧封装开销后，`400 Gbps`（`50 GB/s` 线速）环境下双机 `all_reduce_perf` 稳态 `busbw` 须达 **`45–48 GB/s`**（门禁 **`≥ 45 GB/s`**）；`alltoall_perf` 门禁 **`≥ 40 GB/s`**。

3. **第三级与第四级：单机柜（`32–64` 卡）与跨机柜全集群（`256–4,096+` 卡）扩模压测**  
   若双机配对均超 `45 GB/s`，扩至 `64` 或 `512` 卡时跌破 `30 GB/s`，则机内通路已证清白，根因 `100%` 落在外部交换网：**`87.92%` ECMP 哈希极化**、PFC 头阻塞或光模块闪断误码（转入 [NET-19](./19-rdma-rocev2-pfc.md) 与 [NET-20](./20-gpu-fabric-sre.md) 排查，即图 9 `NET-19/20` 分支）。

### 4.2 读懂 `NCCL_DEBUG=INFO` 关键日志：`NET/IB`、`GDRDMA` 与 `PXN` 跨轨代理

跑分异常时，首屏 `NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,NET,GRAPH` 日志直接给出底层路径证据 [[6]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html) [[15]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)：

```text
gpu-node01:1042:1042 [0] NCCL INFO Bootstrap : Using bond0:10.120.4.11<0>
gpu-node01:1042:1058 [0] NCCL INFO NET/IB : Using [0]mlx5_0:1/RoCE ... [7]mlx5_7:1/RoCE ; OOB bond0:10.120.4.11<0>
gpu-node01:1042:1058 [0] NCCL INFO Channel 00/16 : 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15
gpu-node01:1042:1058 [0] NCCL INFO Ring 00 : 7 -> 8 [send] via NET/IB/7/GDRDMA
```

重点核对三处信号：

1. **控制面与数据面插件分离**：`Bootstrap/OOB` 走前端 `bond0`，数据面必须命中 **`NET/IB`** 并认齐 `8` 张 `mlx5_0..7`。若退化为 `NET/Socket : Using [0]bond0`，说明容器漏挂 `/dev/infiniband/uverbs*` 或缺驱动，GPU 流量正挤在前端 `100 Gbps` TCP 网上裸跑。
2. **核验 `/GDRDMA` 后缀**：跨机行末尾带 **`/GDRDMA`** 证明显存经 PCIe Switch 零拷贝直通网卡；若变成无后缀的 `via NET/IB/7`，说明 P2P 被拒，已回退宿主机 CPU 内存弹跳缓冲。
3. **检查 `PXN`（PCI × NVLink）跨轨代理**：轨道优化拓扑下，本机 `GPU 0` 发包给远端 `Rail 3` 上的 `GPU 3` 时，NCCL `2.12+` 的 **`PXN`** 会先走机内 `900 GB/s` `NVLink` 借道本机 `GPU 3`，再从同级 `PIX` 的 `NIC 3` 直发 `Rail 3` ToR，免除跨轨上绕 Spine 与机内跨 `SYS` 总线 [[16]](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)。怀疑跨轨代理异常时，注入 `-x NCCL_PXN_DISABLE=1`（图 9 `PXN_DISABLE=1`）对比即可定界。

### 4.3 经典线上隐性降级复盘：BIOS 漏关 `PCIe ACS` 让 `400 Gbps` 吞吐跌超六成至 `18 GB/s`

某新交付批次 8×H100 节点（`8×400 Gbps` ConnectX-7），`ib_write_bw` 跑出 `392 Gbps`（`49 GB/s`），单机 `all_reduce_perf` 达 `382 GB/s`，唯独双机 16 卡 `all_reduce_perf` 的 `busbw` 卡死在 **`18 GB/s`**（暴跌 **`60%+`**），且宿主机内存带宽飙高 [[15]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)。

#### 根因与修复：PCIe ACS 重定向打断同级 Switch P2P

按 PCIe 5.0 规范 [[12]](https://pcisig.com/specifications/pciexpress/)，主板开启虚拟化隔离（`IOMMU` / `VT-d`）时默认置位 PCIe Switch 下游端口的 **ACS（访问控制服务）** 标志（`SrcValid+`、`ReqRedir+`、`CmpltRedir+`）。一旦 `ReqRedir+` 开启，**PCIe Switch 被禁止在下游端口间直接横向转发 `GPU 0 ↔ mlx5_0` 的 P2P TLP，必须强行上推至 CPU Root Complex 的 IOMMU 校验**（图 7 虚线路径）。内核与驱动探测到上游桥开启 ACS 后直接禁用 `GPUDirect RDMA`（`/GDRDMA` 消失），退回“GPU 显存 → Root Complex → 主机内存弹跳缓冲 → Root Complex → 网卡”双重拷贝 [[14]](https://docs.nvidia.com/cuda/gpudirect-rdma/index.html) [[15]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)，致使 `ib_write_bw` 看似满速而集合通信跌至 **`18 GB/s`**。

现场用 `lspci -vvv` 一眼取证：

```bash
$ sudo lspci -vvv | grep -E "^[0-9a-f]{2}:[0-9a-f]{2}\.|ACSCtl:"
16:00.0 PCI bridge: Broadcom / LSI PEX89104 PCIe Gen5 Switch
        ACSCtl: SrcValid+ TransBlk- ReqRedir+ CmpltRedir+ UpstreamFwd+ EgressCtrl- DirectTrans-
```

见 `ReqRedir+` 或 `SrcValid+` 带加号即确诊。裸金属训练节点应在 **BIOS 模板永久关闭 `ACS Control`（设为 `Disabled`）并配 `iommu=pt`**；应急验证可在无流量窗口执行 `setpci -v -s <BDF> ECAP_ACS+0x6.w=0000` 清零控制位，重跑双机压测可见 `/GDRDMA` 即刻恢复，`busbw` 从 `18 GB/s` 跃回 **`46.8 GB/s`** [[15]](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)。

## 第 5 章 · Runbook：AI 节点交付 PCIe/NVLink/RDMA 拓扑核验与 nccl-tests 压测门禁清单

任何新交付、更换过主板/GPU 模组/光模块或升级过内核与 BIOS 的 AI 计算节点，在打上 `schedulable` 标签并入 Kubernetes 或 Slurm 训练池前，必须逐项跑通以下 **12 项自动化准入门禁**（任一红灯即自动隔离拦截）：

- [ ] **1. 核验机内 `nvidia-smi topo -m` 亲和矩阵**：执行 `nvidia-smi topo -m`。**判据**：同节点 `8` 张 GPU 互连必须全为 `NV18`（H100/B200）；每张 GPU 与其配对的同号 RDMA 网卡（如 `GPU0` 对 `mlx5_0`）必须为 **`PIX`**（经单颗 PCIe Switch 直连），严禁出现跨插槽 `SYS` 或上绕根复合体的 `PHB`。
- [ ] **2. 核查 GPU 与 RDMA 网卡 PCIe Gen5 协商速率与通道宽度**：对全部 `8` 张 GPU 和 `8` 张后端网卡执行 `sudo lspci -s <BDF> -vvv | grep -E "LnkCap:|LnkSta:"`。**判据**：`LnkSta` 必须严格达成 **`Speed 32GT/s (ok), Width x16 (ok)`**（PCIe Gen5 x16 单向 `64 GB/s`），严禁因金手指接触不良或信号完整性降级为 `16GT/s`（Gen4）或 `Width x8`。
- [ ] **3. 审计 PCIe Switch `ACSCtl` 寄存器确认零重定向**：执行 `sudo lspci -vvv | grep ACSCtl:`。**判据**：承载 GPU 与后端 RDMA 网卡的所有 PCIe 桥接器必须显示 **`ReqRedir- CmpltRedir- SrcValid-`**（全减号），杜绝 P2P 事务被劫持回 CPU Root Complex。
- [ ] **4. 确认 `nvidia_peermem` 内核模块加载与 `BAR1` 注册**：执行 `lsmod | grep nvidia_peermem` 与 `cat /proc/driver/nvidia/params | grep PeerMapping`。**判据**：`nvidia_peermem` 处于已加载状态且引用计数正常，保障 `ib_core` 可直接对 GPU HBM 显存发起零拷贝 DMA。
- [ ] **5. 巡检 `NVLink` 全通道训练状态、误码计数与 `Fabric Manager`**：执行 `nvidia-smi nvlink -s`、`nvidia-smi nvlink -e` 与 `systemctl is-active nvidia-fabricmanager`。**判据**：每张 GPU 全部 `18` 条 NVLink 通道速率满额在线，CRC/Replay 硬件恢复误码计数增量为 `0`；含 `NVSwitch` 机型上 `nvidia-fabricmanager` 必须处于 `active (running)`。
- [ ] **6. 检查后端 `8` 张 RDMA 网卡物理链路、RoCEv2 GID 与巨帧 MTU**：执行 `ibstat`、`show_gids` 与 `ip link show`。**判据**：`8` 个端口全部处于 `State: Active`、`Physical state: LinkUp`，速率为 `400 Gb/sec (4X NDR)` 或 `800 Gb/sec (4X XDR)`；确认 IPv4 RoCEv2 对应的 `GID_INDEX`（通常为 `3`）一致，且接口 MTU 配置为 `4224`（IB 有效载荷 `4096 B`）。
- [ ] **7. 严格核验前后端三网路由隔离与环境变量绑定**：检查 `ip route show` 与容器注入模板。**判据**：默认路由（`default`）、K8s API 与存储挂载网段必须 `100%` 指向前端 `100/200 Gbps` 管理/存储网卡（如 `bond0`）；后端 `8` 张 RDMA 网卡仅配独立无网关子网或轨道主机路由，并通过 `NCCL_SOCKET_IFNAME=bond0` 与 `NCCL_IB_HCA=mlx5_0..7` 显式锁定。
- [ ] **8. 核查宿主机内存锁页上限、NUMA 自动平衡与 CPU 调频策略**：执行 `ulimit -l`、`cat /proc/sys/kernel/numa_balancing` 与 `cpupower frequency-info`。**判据**：容器与宿主机 `memlock` 必须设为 **`unlimited`**（否则 RDMA 注册固定内存报 `Cannot allocate memory`）；`kernel.numa_balancing` 设为 **`0`** 防止页迁移抖动；CPU 调频器设为 **`performance`**。
- [ ] **9. 执行第一级门禁：单机 8 卡 `all_reduce_perf` 与 `alltoall_perf` 压测**：单机 `8` 进程运行 `-b 8M -e 8G -f 2 -g 1`。**判据**：8×H100 节点大包 `all_reduce_perf` `busbw` **`≥ 350 GB/s`**（8×B200 **`≥ 700 GB/s`**），`#wrong` 错误数为 **`0`**，耗时曲线平滑无毛刺。
- [ ] **10. 执行第二级门禁：双机 16 卡配对压测并核对 `/GDRDMA` 日志**：相邻两节点 `16` 进程开 `NCCL_DEBUG=INFO` 跑 `all_reduce_perf` 与 `alltoall_perf`。**判据**：`400 Gbps` 环境下 `all_reduce_perf` `busbw` **`≥ 45 GB/s`**、`alltoall_perf` **`≥ 40 GB/s`**（若掉至 `18 GB/s` 立即回查第 3、4 项）；日志必须明确打印 **`via NET/IB/<n>/GDRDMA`**。
- [ ] **11. 执行第三/四级门禁：整机柜与跨机柜扩模比对及 `PXN` 验证**：在 `64` 卡至全集群规模加跑 `all_reduce_perf`（含 `64 MiB` 中包与 `4 GiB` 大包）与 `alltoall_perf`。**判据**：跨机柜 `busbw` 相对双机基线保持率 **`≥ 85%–90%`**；`64 MiB` 分桶耗时稳定在毫秒级（验证双二叉树算法正常生效），跨轨 `All-to-All` 开启 `PXN` 无异常降速。
- [ ] **12. 对不达标批次执行二分滑动窗口慢节点定位（Bisection Isolation）**：当多机联合压测低于门禁时，运行自动化二分法或步长 `1` 的双机滑动窗口扫描（`(N0,N1), (N1,N2), (N2,N3)...`）。**判据**：凡使相邻两对组合同时掉速的共同节点（如 `N1`），立即自动打污点（`kubectl cordon` + `NoSchedule` Taint）踢出训练池并转入硬件 RMA 或光模块更换流程。

## 延伸阅读

- 📎 [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：复习无阻塞 Clos 交换网端口规模公式、超分收敛比与五元组 ECMP 极化的拓扑根基。
- 📎 [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：顺承本篇 Scale-Out 流量特征，深入拆解 RDMA Verbs 零拷贝协议栈、PFC 水位计算、死锁预防、DCQCN 拥塞控制与 Rail-Optimized 轨道拓扑。
- 📎 [NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md)：进一步探讨如何用逐包喷洒（Packet Spraying）与超级以太网联盟（UEC）终结 `87.92%` ECMP 碰撞，以及推理 PD 分离 KV Cache 传输与万卡慢节点定位体系。
- 📎 [从 0 开始 GPU 优化｜第 11 篇：PCIe 拓扑、BAR 空间与 GPUDirect RDMA 硬件原理](https://zyaochen.github.io/zero-to-gpu/11-pcie-gdr/)：从 TLP 报文分片、Root Complex 仲裁到 `nvidia-peermem` 源码逐层拆解机内 PCIe 数据通路。
- 📎 [从 0 开始 GPU 优化｜第 13 篇：NVLink、NVSwitch 与多播硬件归约（NVLS）](https://zyaochen.github.io/zero-to-gpu/13-nvlink/)：深入 H100/B200 Scale-Up 链路层协议、NVSwitch 交叉矩阵与硬件级树归约加速机制。
- 📎 [从 0 开始 GPU 优化｜第 18 篇：NCCL 内部架构：Channel、Ring/Tree 图搜索与 LL/Simple 协议](https://zyaochen.github.io/zero-to-gpu/18-nccl/)：剖析 NCCL 如何占用 GPU SM 线程块驱动流水线收发，以及 `LL`、`LL128` 与 `Simple` 三种内部传输协议的延迟/带宽权衡。
- 📎 [从 0 开始 GPU 优化｜第 22 篇：MoE 专家并行与 DeepEP 高吞吐 All-to-All 通信核函数](https://zyaochen.github.io/zero-to-gpu/22-moe-ep/)：详解混合专家模型下 `IBGDA` 跨机直发、机内 NVLink 转发重叠与专家负载倾斜治理。

## 参考文献

[1] Adithya Gangidi, Rui Miao, Shengbao Zheng, et al. (Meta). RDMA over Ethernet for Distributed Training at Meta Scale (ACM SIGCOMM 2024) [https://dl.acm.org/doi/10.1145/3651890.3672233](https://dl.acm.org/doi/10.1145/3651890.3672233)

[2] Abhimanyu Dubey, Abhinav Jauhri, Abhinav Pandey, et al. (Meta Llama Team). The Llama 3 Herd of Models — 16,384 H100 GPU Cluster Infrastructure and Reliability (arXiv:2407.21783, 2024) [https://arxiv.org/abs/2407.21783](https://arxiv.org/abs/2407.21783)

[3] Pitch Patarasuk & Xin Yuan. Bandwidth Optimal All-reduce Algorithms for Clusters of Workstations (Journal of Parallel and Distributed Computing, 2009) [https://doi.org/10.1016/j.jpdc.2008.09.002](https://doi.org/10.1016/j.jpdc.2008.09.002)

[4] Peter Sanders, Jochen Speck, & Jesper Larsson Träff. Two-Tree Algorithms for Full Bandwidth Broadcast, Reduction and Scan (Parallel Computing, 2009) [https://doi.org/10.1016/j.parco.2009.09.001](https://doi.org/10.1016/j.parco.2009.09.001)

[5] Sylvain Jeaugey (NVIDIA). Massively Scale Your Deep Learning Training with NCCL 2.4 — Double Binary Trees (NVIDIA Technical Blog, 2019) [https://developer.nvidia.com/blog/massively-scale-deep-learning-training-nccl-2-4/](https://developer.nvidia.com/blog/massively-scale-deep-learning-training-nccl-2-4/)

[6] NVIDIA Corporation. NVIDIA Collective Communications Library (NCCL) User Guide and Environment Variables (2025) [https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/index.html)

[7] NVIDIA Corporation. nccl-tests Performance Documentation — Algorithm Bandwidth (algbw) and Bus Bandwidth (busbw) Formulas (2025) [https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md](https://github.com/NVIDIA/nccl-tests/blob/master/doc/PERFORMANCE.md)

[8] Mohammad Shoeybi, Mostofa Patwary, Raul Puri, et al. (NVIDIA). Megatron-LM: Training Multi-Billion Parameter Language Models Using Model Parallelism (arXiv:1909.08053, 2019) [https://arxiv.org/abs/1909.08053](https://arxiv.org/abs/1909.08053)

[9] Samyam Rajbhandari, Jeff Rasley, Olatunji Ruwase, & Yuxiong He (Microsoft). ZeRO: Memory Optimizations Toward Training Trillion Parameter Models (SC20, arXiv:1910.02054, 2020) [https://arxiv.org/abs/1910.02054](https://arxiv.org/abs/1910.02054)

[10] Yanli Zhao, Andrew Gu, Rohan Varma, et al. (Meta PyTorch Team). PyTorch FSDP: Experiences on Scaling Fully Sharded Data Parallel (PVLDB 2023, arXiv:2304.11277) [https://arxiv.org/abs/2304.11277](https://arxiv.org/abs/2304.11277)

[11] DeepSeek-AI. DeepSeek-V3 Technical Report — Multi-Node MoE Expert Parallelism, DualPipe and IBGDA All-to-All (arXiv:2412.19437, 2024) [https://arxiv.org/abs/2412.19437](https://arxiv.org/abs/2412.19437)

[12] PCI-SIG. PCI Express Base Specification Revision 5.0 — 32.0 GT/s Signaling and Access Control Services (ACS) (2019) [https://pcisig.com/specifications/pciexpress/](https://pcisig.com/specifications/pciexpress/)

[13] NVIDIA Corporation. NVIDIA NVLink and NVSwitch Architecture — HGX H100 and GB200 NVL72 Rack-Scale Interconnect (2024) [https://www.nvidia.com/en-us/data-center/nvlink/](https://www.nvidia.com/en-us/data-center/nvlink/)

[14] NVIDIA Corporation. GPUDirect RDMA Documentation — Peer-to-Peer DMA Architecture and nvidia-peermem Module (2025) [https://docs.nvidia.com/cuda/gpudirect-rdma/index.html](https://docs.nvidia.com/cuda/gpudirect-rdma/index.html)

[15] NVIDIA Corporation. NCCL Troubleshooting Guide — PCIe Access Control Services (ACS) and IOMMU Issues (2025) [https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/troubleshooting.html)

[16] NVIDIA Corporation. Doubling All2All Performance with NVIDIA Collective Communication Library 2.12 (PXN — PCI x NVLink) (NVIDIA Technical Blog, 2022) [https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/](https://developer.nvidia.com/blog/doubling-all2all-performance-with-nvidia-collective-communication-library-2-12/)

[17] NVIDIA Corporation. NVIDIA ConnectX-7 (400G) and ConnectX-8 (800G) SuperNIC Architecture Specifications (2024) [https://www.nvidia.com/en-us/networking/ethernet-adapters/](https://www.nvidia.com/en-us/networking/ethernet-adapters/)

[18] Kun Qian, Yongqing Xi, Jiamin Cao, et al. Alibaba HPN: A Data Center Network for Large Language Model Training (ACM SIGCOMM 2024) [https://dl.acm.org/doi/10.1145/3651890.3672265](https://dl.acm.org/doi/10.1145/3651890.3672265)

---

上一篇：[NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md) · [目录](./README.md) · 下一篇：[NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)


