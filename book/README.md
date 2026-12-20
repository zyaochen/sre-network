# NET-00｜索引｜SRE-Network：地图、篇目与阅读路径

> 🎯 **这本书解决什么问题**：SRE 遇到的网络问题横跨五个世代——单机网卡丢包与 MTU 黑洞、机房 Spine-Leaf 的 ECMP 碰撞与微突发、跨洋专线与公网 BGP 劫持、Kubernetes 里的 `conntrack` 竞态与网格 503，以及万卡 GPU 集群里的 PFC 暂停风暴与光模块闪断。零散看全是孤立协议和命令；放在一起看，所有网络排障与架构设计都在处理同样的四个问题。这本书把五层网络串成一套完整体系，每篇配齐协议机制、定量算例、公开故障复盘和一份能直接照做的排障清单。
>
> 使用方式：想打通底层逻辑，从 NET-01 按顺序读；带着线上故障或架构评审问题来的，直接按下面的症状路径跳读，或先翻 NET-21（排障清单与事故总表）和 NET-22（公式速查与复算脚本）。文中公开数据核对于 2026 年 12 月。

## 一句话主张

从一根网线到跨洋骨干、再到万卡 GPU 集群，网络形态换了五轮，SRE 解决网络问题始终守住四个核心维度：查连通与寻址（包按什么规则走到哪）、算容量与排队（带宽时延积、缓冲与突发何时撑爆）、控故障域与收敛（断的时候影响多大范围、几毫秒切走且不引发全局连带受波及）、建可观测与保护机制（在网卡、内核和交换机抓到丢包现场，不让一行路由配置撤掉全网）。

![网络形态换了五轮，SRE 始终守住四个核心维度](assets/00-overview/fig-01.svg)

| 维度 | 回答的核心问题 | 典型指标与工具 | 首次重点展开 |
|---|---|---|---|
| 连通与寻址 | 二层帧、三层路由、隧道封装、容器与 RDMA 地址怎样把包送到对端 | ARP/NDP、FIB 最长前缀匹配、MTU/MSS、VNI、GID/QPN、`ip route get` | NET-01、NET-02、NET-08、NET-14 |
| 容量与排队 | 链路何时跑不满、缓冲何时溢出、重传和反压怎样把微秒抖动放大成秒级超时 | BDP、Mathis 吞吐上限、Ring/Socket 队列、浅缓冲微突发、PFC XOFF 水线 | NET-03、NET-05、NET-09、NET-19 |
| 故障域与收敛 | 一根光纤、一台 ToR、一个可用区坏掉影响谁，控制面多久收敛且不触发次生雪崩 | Clos 收敛比、ECMP 碰撞率、BFD（150 ms）、Anycast/GSLB、单元化逃逸、包喷洒 | NET-06、NET-07、NET-11、NET-12、NET-20 |
| 可观测与保护机制 | 静默丢包落在哪一层，高危路由与安全策略变更怎样防自锁 | `ss`/`ethtool`/`nstat`、eBPF（`pwru`/Hubble）、光模块 DOM/FEC、路由变更校验 | NET-05、NET-13、NET-17、NET-20 |

## 篇目

全书共 24 篇（22 篇正文分基础、数据中心、多数据中心、云原生、AI 基础设施五层，外加 NET-21、NET-22 两篇索引卷），合计约 82 万字符、216 张配图（本文统计，含总览 2 张与各篇 8–9 张）。每篇末尾附一份可检验的 Runbook 清单，24 篇共 291 项检查（其中正文 22 篇为 267 项）；NET-21 按使用时机重排清单并汇总公开事故案例库；NET-22 收录七组核心网络工程算术公式，配套标准库脚本 `tools/arith.py` 与 `calc/NN.py` 可逐条复算。

| # | 层 | 篇目 | 图 | 字符 |
|---|---|---|---|---|
| 01 | 基础 | [二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md) | 9 | 2.6 万 |
| 02 | 基础 | [IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md) | 9 | 2.8 万 |
| 03 | 基础 | [TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md) | 9 | 3.9 万 |
| 04 | 基础 | [UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md) | 9 | 3.3 万 |
| 05 | 基础 | [Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md) | 9 | 4.3 万 |
| 06 | 数据中心 | [数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md) | 9 | 3.1 万 |
| 07 | 数据中心 | [数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md) | 9 | 3.2 万 |
| 08 | 数据中心 | [网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md) | 9 | 3.2 万 |
| 09 | 数据中心 | [微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md) | 9 | 4.3 万 |
| 10 | 多数据中心 | [跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md) | 9 | 3.4 万 |
| 11 | 多数据中心 | [互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md) | 9 | 3.1 万 |
| 12 | 多数据中心 | [多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md) | 9 | 3.2 万 |
| 13 | 多数据中心 | [边界防护与变更保护机制：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md) | 9 | 3.0 万 |
| 14 | 云原生 | [容器网络基础设施：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md) | 9 | 3.6 万 |
| 15 | 云原生 | [Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md) | 9 | 3.6 万 |
| 16 | 云原生 | [南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md) | 9 | 3.6 万 |
| 17 | 云原生 | [云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md) | 9 | 3.3 万 |
| 18 | AI 基础设施 | [AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md) | 9 | 3.3 万 |
| 19 | AI 基础设施 | [RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md) | 9 | 3.5 万 |
| 20 | AI 基础设施 | [万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md) | 9 | 3.2 万 |
| 23 | 云原生 | [大规模集群内部 DNS 与 Envoy xDS 风暴：ndots 放大、conntrack 竞态与控制面收敛](./23-cluster-dns-xds-storms.md) | 8 | 3.8 万 |
| 24 | 云原生 | [超大规模集群 IPv6-only、双栈迁移与 NAT64/DNS64 排障](./24-ipv6-dual-stack-nat64-sre.md) | 8 | 3.5 万 |
| 21 | 索引 | [网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md) | 9 | 4.2 万 |
| 22 | 索引 | [网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md) | 9 | 3.3 万 |

## 阅读路径

![按线上症状五分钟定位到对应篇目与排障清单](assets/00-overview/fig-02.svg)

| 你手上的问题 | 先读 | 再读 |
|---|---|---|
| `ping` 小包全通，一发大请求或做 TLS 握手就卡死 | NET-01、NET-08 | NET-14 |
| 专线带宽买了 10G，单连接只能跑出几十 Mbps | NET-03、NET-10 | NET-22 第 1–2 章 |
| 监控看网卡和交换机分钟级利用率不到 20%，线上却频繁重传、p99 毛刺 | NET-05、NET-09 | NET-03 |
| 要评审新机房网络架构（Clos 规模、收敛比、eBGP vs OSPF、Overlay） | NET-06、NET-07 | NET-08、NET-22 第 4 章 |
| 做同城双活、异地多活或跨云专线，想算清时延底线和切流顺序 | NET-10、NET-12 | NET-11、NET-13 |
| 某地区用户报连不上，或遭遇 DDoS 洪泛、BGP 路由异常 | NET-11、NET-13 | NET-21 第 3–5 章 |
| Kubernetes 里 Pod 滚动发布偶发 502/503，或 DNS 偶发 5 秒超时、CoreDNS/Istiod 推送打满 CPU | NET-23、NET-15 | NET-16、NET-17 |
| 集群私有 IPv4 枯竭、双栈迁移遇到 P99 涨 250 ms、NDP 溢出、ICMPv6 PTB 黑洞或 NAT64 端口打满 | NET-24、NET-01 | NET-14、NET-23 |
| 在选 CNI（VXLAN / BGP / 云 ENI）或评估要不要从 Sidecar 切 Ambient Mesh | NET-14、NET-16 | NET-15 |
| 接手 GPU 训推集群，遇到 `nccl-tests` 带宽腰斩、PFC 风暴、光模块闪断或 PD 分离改造 | NET-18、NET-19 | NET-20、NET-22 第 7 章 |
| 值班被叫醒要快速定界，或者想给团队出网络混沌演练题 | NET-21 | 对应篇目的最后一章 |

## 与我其他系列的分工

| 主题 | 在这里 | 在别处 |
|---|---|---|
| 可靠性目标、度量、事故、变更与 Agent 完整链路 | 只写网络层的收敛、切流、灰度校验与排障动作 | [SRE-RunBook](https://zyaochen.github.io/sre-runbook/) |
| Linux 内核、NUMA/KVM 虚拟化、容器运行时、K8s 混部与 AI 节点系统 | NET-05、NET-08、NET-14 只讲内核收发包栈、DPU 网络卸载与 Netns 数据面 | [SRE-System](https://zyaochen.github.io/sre-system/) |
| B+Tree/LSM 引擎、Raft/etcd 共识、数据库多活、缓存/流存储与 AI 数据基础设施 | NET-12 只算跨地域光速时延下限与网络切流，不展开存储复制与多写冲突 | [SRE-Data](https://zyaochen.github.io/sre-data/) |
| PKI/mTLS 证书防雪崩、零信任与 KMS/Vault、内核 eBPF 安全、供应链与 GPU 机密计算 | NET-04、NET-13、NET-16、NET-17 只讲 TLS 握手时延、DDoS 清洗、网格数据面与 NetworkPolicy 转发 | [SRE-Security](https://zyaochen.github.io/sre-security/) |
| 直方图与 OTel 采集背压、TSDB 高基数治理、列式日志/尾部采样、持续剖析与 FinOps | NET-05、NET-17、NET-20 只讲网卡/内核计数器、eBPF 丢包追踪与光模块 DOM/FEC 遥测 | [SRE-Observability](https://zyaochen.github.io/sre-observability/) |
| 限流、弃载、重试、熔断、自动扩缩、配置推送、渐进发布、功率封顶与全局切流的运行时控制 | NET-11、NET-13 只讲全局调度与网络变更保护机制，限流、重试、熔断与切流控制器本身外链 | [SRE-Control](https://zyaochen.github.io/sre-control/) |
| 供电链、UPS 与柴发、制冷与热余量、物理故障域、硬件故障率与维修完整链路 | NET-06、NET-10 只讲机房网络拓扑与光缆路由的故障域，供电、制冷与选址外链 | [SRE-Facility](https://zyaochen.github.io/sre-facility/) |
| GPU 算力池化、万卡训练编排、在线推理显存、模型网关与 Agent 平台运维 | NET-18–20 只讲 GPU Fabric 拓扑与 RoCEv2/IB 拥塞，训练调度与推理控制面外链 | [SRE-AI Infra](https://zyaochen.github.io/sre-ai-infra/) |
| JVM/Go/Python/Node.js 内存与 GC、应用侧 HTTP/gRPC/DNS/TLS 客户端 SDK 与进程内并发 | NET-03、NET-04、NET-16 聚焦协议机制与服务端网关，应用客户端连接池与编解码外链 | [SRE-Runtime](https://zyaochen.github.io/sre-runtime/) |
| IaC 状态管理、CI/CD 自依赖、GitOps 多集群、容量压测与区域级冷启动 | NET-11、NET-13 只讲网络切流与路由变更保护机制，全栈交付平台与冷启动自举外链 | [SRE-Platform](https://zyaochen.github.io/sre-platform/) |
| 全球多 CDN 调度、HTTP 缓存与源站防线、V8/Wasm 边缘计算、移动端弱网与离线同步、95 计费 FinOps | NET-11 讲骨干 BGP 与 Anycast 网络基础设施，上层边缘内容分发、多 CDN 切流与端侧韧性外链 | [SRE-Edge](https://zyaochen.github.io/sre-edge/) |
| PCIe / NVLink 硬件细节、CUDA 内核、NCCL 源码与 GPU 硬件可靠性 | NET-18 至 NET-20 聚焦集群网络拓扑、RoCEv2/IB、包喷洒与网络侧排障 | [从 0 开始 GPU 优化](https://zyaochen.github.io/zero-to-gpu/) 第 11、13、17、18、20 章 |
| PD 分离推理调度器、NIXL / Mooncake 引擎内部实现 | NET-20 算清 KV Cache 跨网传输带宽与时延需求 | [从 0 开始 vLLM](https://zyaochen.github.io/zero-to-vllm/) 第 14、15 章，[LLM 系列](https://zyaochen.github.io/llm-atlas/) LLM-71 |
| nginx 四层/七层代理配置与源码实现 | NET-04、NET-16 讲协议层与云原生 Gateway API 选型 | [nginx 运维、开发与云原生](https://zyaochen.github.io/nginx-devops/) |
| 分布式算法演进史、22 起跨层大停机逐分钟解剖、50 道开放架构推演题与 TLA+/DES 形式化仿真 | 本书聚焦一线值班排障、定量算术与 Runbook，协议理论、跨层全栈事故、评审推演与形式化仿真外链五卷编外体系 | [分布式算法演进录](https://zyaochen.github.io/distributed-algorithms/)、[世界级生产事故解剖录](https://zyaochen.github.io/outage-anatomy/)、[SRE 架构评审与故障推演](https://zyaochen.github.io/sre-review-drills/)、[可靠性形式化验证与故障仿真](https://zyaochen.github.io/reliability-verification/)、[生产故障现场取证与排障实录](https://zyaochen.github.io/sre-debugging-labs/) |

## 限制

- **事实与数字全部来自公开资料**：IETF RFC、IEEE / ITU-T / IBTA / UEC 标准、SIGCOMM / NSDI / OSDI / FAST 论文、Linux 内核文档，以及各家公开发布的故障复盘报告；正文每个事实带内联引用，可直接点开核对。
- **算例是示意与理论上下界**：没有公开出处的参数均标明「示意」或「本文推算」，可用仓库内的 `tools/arith.py` 逐条复算，不代表特定生产集群的实测读数。
- **命令与阈值需先在测试环境核验**：各篇末尾的 Runbook 清单提供定界顺序和量化判据，涉及内核 `sysctl`、路由撤销、防火墙与交换机水线的写操作，上线前需按具体内核版本与交换机芯片型号演练验证。
