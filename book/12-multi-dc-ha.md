# NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸

> **一句话**：多数据中心高可用的第一性原理写死在石英光纤群速度（$`v \approx 204,218\text{ km/s}`$，每 `1000 km` 单向 `4.90 ms`、往返 `9.79 ms`）与故障爆炸半径的耦合边界上：含 `20` 次串行 RPC/SQL 的请求在同可用区（`0.5 ms` RTT）仅耗费 `10 ms` 网络时间，跨 `1500 km` 异地专线（约 `15 ms` RTT）却暴涨至 `300 ms` 并拖垮连接池；同城多可用区靠 `< 2 ms` RTT 跑通 Raft 多数派与 `66.7%` 静态稳定水位，跨地域异地多活必须构建单元化（Cell-Based）本机房闭环，并在整机房逃逸时严守「核容 → 锁旧主 → 切归属 → 七层网关 `1–2 RTT` 秒级代转 → GSLB `150 s` 排空」的顺序。
>
> 🎯 **这篇文档解决什么问题**：推进双活与异地多活常踩五类深坑：一是应用无状态双中心部署、底层却跨 `15 ms` 专线读写远端单主库，平时尾延迟翻十倍，专线一抖连接池瞬间雪崩；二是同城 3 可用区稳态跑到 `80%` 水位，或任由负载均衡与 Kubernetes Service 默认跨可用区随机转发，既浪费跨区流量费，又在单可用区断电时因剩余两区过载连环崩溃；三是遭遇类似 GitHub 2018 年 `43 s` 光纤闪断或单向丢包灰障时，盲目自动切主酿成双主脑裂；四是整机房逃逸上来先改 DNS，忽视 `150 s` 缓存滞后与目标区冷启动引发二次雪崩；五是混合云双专线回退公网 IPsec 时败在去回程非对称丢包、MTU 黑洞或 `10.0.0.0/8` 地址冲突。本篇贯通光速算术、同城 Multi-AZ、异地单元化闭环、整机房有序逃逸与混合云双专线设计，给出可复算的多中心高可用手册。
>
> 使用方式：第 1 章从光纤折射率推演串行调用链放大效应，划清同步多数派、Spanner TrueTime 与异地单元化分界；第 2 章拆解同城 Multi-AZ、`66.7%` 静态稳定水位、跨 AZ 绕行及 GitHub `43 s` 闪断复盘；第 3 章落地单元化三层路由一致性与 W3C `baggage` 染色；第 4 章给出整机房逃逸五步时序与控制面零自依赖准则；第 5 章设计混合云双专线 + IPsec IKEv2 + BFD 回退与重叠私网解耦。演练或排障可直接翻至第 6 章执行 12 项 Runbook 清单。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **光纤群速度锁死了 `4.90 μs/km` 单向传播下限，「接入双活 + 异地单主库」在串行调用链面前必败**。ITU-T G.652 单模光纤群折射率约 `1.468` [[1]](https://www.itu.int/rec/T-REC-G.652)，`1500 km` 光纤往返下限达 **`14.69 ms`**（骨干实测约 **`15 ms`**）。含 **`20`** 次串行调用的接口在同可用区（`0.5 ms` RTT）仅耗 **`10 ms`**，跨 `15 ms` 专线查远端主库则暴涨至 **`300 ms`**，叠加 Little 定律将连接池占用放大十余倍；跨地域多活严禁跨区串行查库 [[6]](https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html) [[12]](https://netflixtechblog.com/active-active-for-multi-regional-resiliency-c47719f6685b)。
- **同城 3 可用区（Multi-AZ）稳态水位上限是 `66.7%`，且须防范单边灰障与跨区隐形绕行**。AWS 静态稳定性要求 `N` 个故障域稳态负载不超过 $`(N-1)/N`$，3-AZ 集群严禁高于 **`66.7%`** [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)；服务发现须开启同 AZ 拓扑亲和消除 `2/3` 跨区流量浪费 [[8]](https://kubernetes.io/docs/concepts/services-networking/topology-aware-routing/)。GitHub 2018 年 **`43 s`** 光纤闪断触发无隔离切主、耗费 **`24 小时 11 分钟`** 恢复的事故证明：未锁死旧主前严禁跨区晋升新主 [[7]](https://github.blog/news-insights/company-news/october-21-post-incident-analysis/)。
- **异地多活的标准工程解是单元化（Cell-Based）本机房闭环，靠三层路由对齐与 `baggage` 染色防穿回**。按 `uid_hash → cell_id` 切分用户与存储 [[5]](https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/) [[6]](https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html)，漫游跑偏请求在七层单元网关花 **`1–2 RTT`**（单次 `14.69 ms`）跨区代转归位，下游全程透传 W3C `baggage` 强制本机房 **`0.5 ms`** 闭环读写 [[9]](https://www.w3.org/TR/trace-context/) [[10]](https://www.w3.org/TR/baggage/) [[13]](https://www.uber.com/blog/schemaless-part-one-designing-schemaless/)。
- **整机房逃逸（Region Drain）严禁先切 DNS，须按「核容 → 锁旧主 → 切归属 → 网关代转 → GSLB 排空」推进**。权威 DNS 合规排空需 `30 s × 3 + 60 s TTL =` **`150 s`**（违例客户端达 **`600 s`**），Anycast 撤回约 **`15 s`**；逃逸主力是存活七层网关在 **`0.5 s`** 内生效 **`1–2 RTT`** 反向代转，且切流开关绝不能依赖故障 Region 内的控制面 API [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/) [[11]](https://aws.amazon.com/message/12721/)。
- **混合云互联需「异局向双专线 + 公网 IPsec IKEv2」，靠硬件 BFD 在 `150 ms` 内对称回退**。双云专线绑定 eBGP 与 BFD（`50 ms × 3 =` **`150 ms`**）[[15]](https://datatracker.ietf.org/doc/html/rfc5880)，全断时以 `Local_Preference` 配 `AS_PATH Prepend` 双向同步切入 IPsec VTI 并钳制 `TCP MSS` 至 **`1360 B`** [[14]](https://datatracker.ietf.org/doc/html/rfc7296) [[18]](https://docs.aws.amazon.com/directconnect/latest/UserGuide/high_resiliency.html)；重叠 `10.0.0.0/8` 私网由 PrivateLink 或 IPv6 ULA 解耦 [[16]](https://datatracker.ietf.org/doc/html/rfc1918) [[17]](https://datatracker.ietf.org/doc/html/rfc4193)。

本篇将全书四个核心维度落到跨机房与多活架构：**连通与寻址**解决 `uid_hash → cell_id` 三层路由一致性、七层网关跨区代转以及混合云重叠 RFC 1918 私网解耦；**容量与排队**核算串行调用链跨广域网时延放大、Little 定律连接池膨胀与 3-AZ `66.7%` 静态稳定冗余水位；**故障域与收敛**拆解单 AZ 灰障摘除、单元爆炸半径收敛（`1/N`）、`150 ms` BFD 专线回退与 `150 s` DNS 排空时间差；**可观测与护栏**建立跨区流量跑偏染色监控、控制面零自依赖铁律与 12 项断网演练前核查单。

![光速划定复制半径，单元闭环与有序逃逸守住多活](assets/12-multi-dc-ha/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与配置工具 |
|---|---|---|---|
| 第 1 章 · 光速边界与复制半径 | 为什么接入层双活配远端单主库一上线接口延迟就翻十倍？ | 光纤群速度 `204,218 km/s`、`20 × RTT` 串行放大、Raft 多数派与 TrueTime | `arith.py fiber`、`ss -ti`、分布式 Trace 瀑布图 |
| 第 2 章 · 同城 Multi-AZ 与灰障 | 3 个可用区平时最多跑多少水位？为什么 `43 s` 闪断会让全站降级一天？ | 静态稳定性 `66.7%`、跨 AZ 绕行损耗、单向灰障与双主脑裂 Fencing | `arith.py headroom`、K8s `topology-mode`、`mtr` |
| 第 3 章 · 异地单元化流量闭环 | 怎样让跨地域双活里的每一次数据库读写都留在 `0.5 ms` 本机房？ | `uid_hash` 单元分片、三层路由对齐、L7 网关代转、W3C `baggage` 染色 | Envoy Lua/Wasm 路由表、OpenTelemetry `baggage` |
| 第 4 章 · 整机房有序流量逃逸 | 整机房断网演练为什么绝对不能第一步先切 DNS？切流平台挂在同一区怎么办？ | 五步逃逸序、`dnswait 150 s` vs L7 代转 `0.5 s`、控制面独立与数据面静态稳定 | `arith.py dnswait`、`dig +trace`、全局独立开关 |
| 第 5–6 章 · 混合云双专线与 Runbook | 双云专线全断怎样 `150 ms` 无感回退公网 VPN？演练前必查哪 12 项？ | 异局向 DX + IPsec IKEv2 VTI、BFD `150 ms`、对称选路、PrivateLink | `vtysh show bfd`、`ip xfrm state`、12 项 Runbook |

---

## 第 1 章 · 光速是跨机房架构的第一条硬边界：1 毫秒只够跑 100 公里往返

带宽可以通过并行铺设 `96` 波 DWDM 光纤成百倍扩容，唯独传播时延被狭义相对论与石英材料折射率死死钉在地面上。任何试图在软件层「透明屏蔽机房物理距离」的分布式架构，最终都会撞上这堵物理硬墙。

### 1.1 真空光速 vs 石英光纤群速度：`4.90 μs/km` 单向与曲折系数

电磁波在真空中的传播速度为精确常数 $`c = 299,792.458\text{ km/s}`$（每毫秒前进约 `300 km`）。但在骨干通信普遍采用的 **ITU-T G.652 标准单模石英光纤**（`1310 nm` / `1550 nm` 窗口）中，光脉冲包络的传播速度由纤芯**群折射率（Group Refractive Index）** $`n_{\text{group}} \approx 1.468`$ 决定 [[1]](https://www.itu.int/rec/T-REC-G.652)：

$$v_{\text{fiber}} = \frac{c}{n_{\text{group}}} = \frac{299,792.458\text{ km/s}}{1.468} \approx 204,218.3\text{ km/s}$$

由此导出两个基础物理常数：
- **单向纯光纤传播时延**：**`4.90 μs/km`**（每 `100 km` 单向 **`0.49 ms`**，每 `1000 km` 单向 **`4.90 ms`**）；
- **往返纯光纤传播时延（RTT）**：**`9.79 μs/km`**——哪怕光缆笔直且交换机零排队，**`1 ms` 也只够光信号在光纤里跑约 `102 km` 往返**。

调用 `tools/arith.py` 复算四个工程距离档位：

```bash
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py fiber 50
one-way 0.24 ms, RTT 0.49 ms
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py fiber 1000
one-way 4.90 ms, RTT 9.79 ms
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py fiber 1500
one-way 7.35 ms, RTT 14.69 ms
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py fiber 10000
one-way 48.97 ms, RTT 97.93 ms
```

计入 [NET-10](./10-dci-backbone-srv6.md) 的**光缆路由曲折系数（`1.3`–`1.5` 倍）** 与光电转发开销后：球面相距 `1000`–`1100 km` 的两城（如京沪、弗吉尼亚至芝加哥）实际光缆约 **`1500 km`**，纯光单向 `7.35 ms`、往返 **`14.69 ms`**，**线上实测稳定 RTT 约 `15 ms`–`28 ms`**；跨太平洋海缆（约 **`10000 km`** 纤芯）单向 `48.97 ms`、物理极限 RTT 达 **`97.93 ms`**（实测 `110`–`150 ms`）。

### 1.2 串行调用链放大器：为什么 `20` 次查询会把 `15 ms` 专线放大成 `300 ms` 灾难

单看 `15 ms` 跨地域 Ping 值似乎不高，但现代微服务与 ORM 框架普遍存在**串行扇出与往返累加（Chatty Sequential Call Chains）**。一次下单接口常串联 Session 鉴权、两次风控查询、数据库事务（`BEGIN` → `SELECT ... FOR UPDATE` → `UPDATE` → `INSERT` → `COMMIT` 至少 `5` 步）及券与积分 RPC，核心路径串行排列 $`K = 20`$ 次网络往返（$`T_{\text{net}} = K \times \text{RTT}_{\text{link}}`$）：

- **同可用区（光纤 `≤ 2 km`，纯光 `0.01 ms`，含内核栈与交换约 `0.5 ms` RTT）**：`20` 次调用网络耗时仅 $`20 \times 0.5\text{ ms} =`$ **`10 ms`**；
- **同城多可用区（`50 km` 下限 `0.49 ms`，云 SLA `< 2 ms` RTT）**：`20` 次跨 AZ 调用升至 **`10–40 ms`**；
- **跨省邻近地域（`1000 km`，RTT 下限 `9.79 ms`）**：`20` 次串行纯光等待达 **`195.8 ms`**；
- **跨地域双中心（`1500 km` 下限 `14.69 ms`，实测 `15 ms` RTT）**：`20` 次调用纯网络空等飙至 **`300 ms`**；跨太平洋海缆（`10000 km`，`97.93 ms` RTT）更高达 **`1958.6 ms`**！

![20 次串行调用跨 15ms 专线将时延放大到 300ms](assets/12-multi-dc-ha/fig-02.svg)

更凶险的是**连接池级联崩溃**。按 **Little 定律** $`L = \lambda \times W`$，单实例承接 $`\lambda = 2,000\text{ QPS}`$ 时：同机房事务持连 $`W_1 = 5\text{ ms}`$ 仅需 $`L_1 = 10`$ 条活跃连接；跨 `15 ms` 专线执行 `5` 步 SQL 事务持连拉长至 $`W_2 = 80\text{ ms}`$，活跃连接暴涨 16 倍至 $`L_2 = 160`$ 条，行锁持有窗口同步拉长 16 倍。专线偶发 `1%` 丢包重传即可在 `3 s` 内打满上游连接池引发全站 `503`。

### 1.3 三种多中心架构的物理边界：从同步多数派、TrueTime 到异地单元化

光速约束直接决定了分布式存储共识协议（Raft / Paxos）的物理部署半径，也将业界常见的多机房形态划分为泾渭分明的三类：

![伪双活败在跨区串行查库，异地多活必须单元化闭环](assets/12-multi-dc-ha/fig-03.svg)

逐一审视上图三类架构在真实故障下的表现：
1. **同城 3-AZ 多活（`< 2 ms` 光纤圈）**：三个独立可用区分布在同城 `20`–`80 km` 范围内，基于 Raft 或 Multi-Paxos 构建 **3 副本同步多数派（Quorum = 2/3）** [[3]](https://www.usenix.org/conference/atc14/technical-sessions/presentation/ongaro)。每次事务仅需等待本 AZ 与一个同城邻近 AZ 落盘 WAL（共识 RTT `< 2 ms`），即可达成 **`RPO = 0`** 与 **`RTO < 5 s`**；但共享同一城市电网与地域级控制面，防不住城市级灾害或 Region 管控故障 [[11]](https://aws.amazon.com/message/12721/)。
2. **「接入层双活 + 远端单主库」伪双活反模式（跨区 `15 ms`）**：在 Region A 与 Region B 同时部署无状态容器承接流量（稳态各占 **`50%`**），底层却只在 Region A 放唯一主库，Region B 跨 `15 ms` 专线远程读写主库。平时备区承受 **`300 ms`** 串行延迟与主从缓存脏读；一旦主库所在 Region A 断电，全站照样**停写不可用**。
3. **异地跨区强一致 vs 异地单元化闭环（Cell-Based）**：若强求跨 `1500 km` 线性一致，须像 **Google Spanner** 引入 GPS + 原子钟 **TrueTime API**（将时钟不确定度 $`\epsilon`$ 压在 `1`–`7 ms` 内并等待 $`2\epsilon`$）且承受每次写事务 **`15`–`50 ms`** 跨区多数派时延 [[2]](https://www.usenix.org/conference/osdi12/technical-sessions/presentation/corbett)。对绝大多数高并发在线交易，标准解是**异地单元化多活** [[6]](https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html) [[13]](https://www.uber.com/blog/schemaless-part-one-designing-schemaless/)：按 `uid_hash` 将流量与主库切为 $`N`$ 个自包含单元（4 单元稳态上限 **`75.0%`**），本机房 **`0.5 ms`** 写入、**`10 ms`** 跑完 `20` 次串行调用，爆炸半径严格收敛至 **`1/N`** 单元。

---

## 第 2 章 · 同城多可用区（Multi-AZ）的网络拓扑与切流陷阱

在迈向跨千里异地单元化之前，90% 的云上与自建核心系统首先运行在**同城多可用区（Multi-AZ）** 底座上。表面上看，`< 2 ms` RTT 的城域光纤网让三个可用区宛如一个大机房；但在容量规划、东西向转发成本与局部灰障面前，同城 Multi-AZ 暗藏三座致命暗礁。

### 2.1 云可用区物理隔离准则与 `66.7%` 静态稳定性（Static Stability）容量红线

合格的同城多可用区（如 `ap-northeast-1a/1c/1d`）在物理距离与时延间严格折中 [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)：各 AZ 保持 `10`–`80 km` 间距，分属独立市政变电站、防洪高程与冷却水源，由至少两条正交管廊暗光纤组成全互联环网；按 `50 km` 光纤单向 **`0.24 ms`**、往返 **`0.49 ms`** 计，叠加波分与 Spine 交换后任意两 AZ 间 P99 RTT 硬卡在 **`< 2 ms`**（同 AZ 内约 `0.2`–`0.5 ms`）。

AWS **可用区静态稳定性（Static Stability）定律**要求 [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)：**当 1 个可用区突然断电时，系统必须零依赖控制面弹性扩容（不靠现场拉起新 EC2/Pod），仅凭幸存 $`N-1`$ 个可用区的存量算力直接扛住 `100%` 峰值流量**——因为大故障瞬间全区租户同时抢购算力与拉取镜像，控制面极易枯竭或伴随抖动 [[11]](https://aws.amazon.com/message/12721/)。用 `tools/arith.py headroom` 核算稳态利用率上限 $`U_{\max} = (N-1)/N`$：

```bash
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py headroom 3
max steady utilization 66.7%
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py headroom 4
max steady utilization 75.0%
```

- **2-AZ / 双中心（$`N=2`$）**：稳态峰值上限 **`50.0%`**；
- **标准 3-AZ（$`N=3`$）**：稳态峰值红线 **`66.7%`**（预留 **`1/3`** 接管余量，CPU 告警线常设 `55%`–`60%`）；
- **4-AZ 或 4 单元（$`N=4`$）**：稳态上限提至 **`75.0%`**。

### 2.2 隐形跨 AZ 绕行（Cross-AZ Hairpinning）：吃掉两倍延迟与巨额跨区流量费

在 3-AZ 集群中保留负载均衡与 `kube-proxy` 默认配置时，集群内所有健康 Pod 被混入同一扁平池随机挑选——每次调用命中本 AZ 的概率仅 $`1/3`$，**跨可用区穿行概率高达 $`2/3 \approx 66.7\%`$**！4 跳调用平均触发 `2.67` 次跨 AZ 折返，平添 `3`–`5 ms` P99 抖动，且主流公有云对跨 AZ 双向流量收取约 `$0.02/GB`，高吞吐 Kafka 或推荐服务的跨 AZ 流量费常反超算力云费用。

消除跨 AZ 绕行需全栈开启**拓扑感知就近路由** [[8]](https://kubernetes.io/docs/concepts/services-networking/topology-aware-routing/)（细节见 [NET-15](./15-k8s-service-ebpf.md) 与 [NET-16](./16-gateway-service-mesh.md)）：
- **四层/七层负载均衡**：在各 AZ 后端规模均衡时关闭 NLB/ALB 跨区混合转发，令本 AZ 节点只转本 AZ 实例；
- **Kubernetes Service**：启用注解 `service.kubernetes.io/topology-mode: Auto` [[8]](https://kubernetes.io/docs/concepts/services-networking/topology-aware-routing/) 自动注入 `forZones` 提示优先路由同 AZ 端点，并在单区健康副本偏离配比时自动熔断回退全集群池防热点打爆；
- **存储与消息队列**：Kafka 开启 `client.rack=<az-id>` 配合 `RackAwareReplicaSelector` 同 AZ 消费 Follower；数据库读池按 `topology.kubernetes.io/zone` 就近路由只读副本。

### 2.3 同城与跨区灰障陷阱：从单向丢包到 GitHub `43 s` 光纤闪断脑裂复盘

教科书里的容灾总是假设「某个机房干脆利落地彻底断电掉线（Fail-Stop）」。但真实生产网络最危险的永远是**灰障（Gray Failure）与非对称网络分区**——例如城域波分某块板卡劣化导致 `AZ-a → AZ-b` 丢包 `18%` 而反向 `0%` 正常，或者 `AZ-a` 与 `AZ-b` 之间断连但两者各自与 `AZ-c` 及公网完全畅通！

如果在没有完备**旧主隔离锁（Fencing / STONITH）** 的前提下配置激进的跨机房自动故障切换，几十秒的短暂网络抖动就能酿成灾难级数据污染。**2018 年 10 月 21 日 GitHub 持续 `24 小时 11 分钟` 的全球服务降级事故** [[7]](https://github.blog/news-insights/company-news/october-21-post-incident-analysis/) 就是多中心网络灰障引发脑裂的经典教科书案例：

![43 秒光纤闪断触发脑裂，导致 GitHub 降级 24 小时](assets/12-multi-dc-ha/fig-04.svg)

对照官方复盘报告还原这条因果链 [[7]](https://github.blog/news-insights/company-news/october-21-post-incident-analysis/)：
1. **`2018-10-21 22:52 UTC`（`43 s` 骨干闪断）**：运营商光传输维护失误，致美东与美西数据中心之间的 **`100G`** 跨区光路中断 **`43 s`**（**`43 秒`**）。此时美东机房公网入口完全健康，仍持续接收开发者代码推送与 Issue 写入。
2. **`22:53 UTC`（跨区仲裁自动切主）**：跨机房部署的协调器 Orchestrator 在美西侧握有多数派仲裁节点，探测不到美东心跳后于 **`22:53 UTC`** 自动将美西 MySQL 副本晋升为新主库。
3. **`22:54 UTC`（光纤恢复，陷入双主脑裂）**：`100G` 光纤在 **`22:54 UTC`** 恢复连通，但失联窗口内美东旧主库无租约自锁，已写入一批独占事务，美西新主也写入了新事务；两侧 Binlog 彻底分叉陷入**双主脑裂（Split-Brain）**。
4. **`23:07 UTC` 至次日 `23:03 UTC`（锁站重建，历时 `24 小时 11 分钟`）**：工程师于 **`23:07 UTC`** 冻结 Webhook 与构建止损，次日 **`06:51`** 从云端备份重建美东分片集群并跨区追平积压 Binlog，直至次日 **`23:03`** 恢复全站一致，总降级达 **`24 小时 11 分钟`**。

这 `43 秒` 换 `24 小时` 的事故立下三条铁律：① **异步跨地域主从严禁无隔离锁自动切主**；② **主库写入资格必须绑定多数派续租（Leader Lease）**，一旦本 AZ 沦为孤岛（如 `500 ms` 续租失败）必须自动退位拒写；③ **单 AZ 灰障走整区排空驱逐（AZ Eviction）** [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)，严禁局部组件各自乱切。

---

## 第 3 章 · 异地多活与单元化（Cell-Based）流量闭环：让请求和数据留在同一个机房

既然 `1500 km` 光纤的 `14.69 ms` 往返下限不可物理消除，跨地域异地多活的核心工程命题就变成了一句大白话：**怎样在切分全局状态的前提下，让任意一次用户请求所触发的全部 `20` 次微服务调用、缓存读写与数据库事务，统统留在同一个物理机房的 `0.5 ms` 局域网内闭环完成？**

### 3.1 单元化（Cell-Based）分片模型：从 `uid_hash` 泳道到不可分片数据的两类解法

AWS Builders' Library 与 Uber、Netflix 等大规模多地域实践将这种自包含架构统称为**单元化架构（Cell-Based Architecture）** [[5]](https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/) [[6]](https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html) [[12]](https://netflixtechblog.com/active-active-for-multi-regional-resiliency-c47719f6685b) [[13]](https://www.uber.com/blog/schemaless-part-one-designing-schemaless/)。每个单元（Cell）是从七层网关、微服务、本地 Redis、本地 Kafka 到关系型数据库分片的**全栈纵向切片**：

1. **虚拟桶映射（Virtual Bucket Mapping）**：严禁用 `user_id % N` 硬编码机房数。生产标准固定划分 **`10,000` 个虚拟哈希槽（Slot `0000`–`9999`）**，计算 $`\text{slot} = \text{MurmurHash3}(\text{user\_id}) \bmod 10000`$，由不足 `64 KiB` 的版本化**单元路由表**维护槽位到物理单元的映射（如 `0000–4999` 归华北 **`Cell-01`**，`5000–9999` 归华东 **`Cell-02`**）。多租户场景可叠加 **Shuffle-Sharding** [[5]](https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/)，将毒丸请求爆炸半径从 `1/N` 压至 $`1 / \binom{N}{2}`$。
2. **全局数据的三分类拆解**：
   - **单元核心域数据（占写流量 `90%+`）**：订单、购物车、余额流水严格按 `user_id` 归属唯一主写单元（如 `Cell-01`），跨机房仅走底层异步 Binlog / CDC 复制充当热备镜像；
   - **全局高频读、低频写配置表**：商品类目、商户公钥、规则表由单一中心写入，在 `1`–`3 s` 内异步广播复制到所有单元本地只读库与缓存，确保单元内 `0` 跨区读取；
   - **跨单元双边交互（如 `Cell-01` 买家向 `Cell-02` 卖家转账或下单）**：严禁跨 `15 ms` 广域网跑两阶段锁（2PC），改用**本地事务表 + 跨单元可靠消息（Outbox + Saga / TCC）**：买家先在 `Cell-01` 本地 `0.5 ms` 扣款落库发消息，再经跨区消息管道投递至 `Cell-02` 本地完成卖家收款入库。

### 3.2 三层路由一致性与「错路请求七层网关单次代转」机制

把数据按 `uid_hash` 切进 `Cell-01` 与 `Cell-02` 后，网络层立刻迎来最核心的调度挑战：**公网 DNS 解析器根本看不见加密 HTTPS 报文里的 `user_id`，当归属华北 `Cell-01` 的北京用户坐高铁出差到上海（华东），运营商 Local DNS 按就近接入原则把他的请求解析到了华东 `Region B 网关`，怎么办？**

如果放任华东 `Region B` 的微服务直接处理该请求，后续 `20` 次数据库读写就会一次次穿过 `14.69 ms` 广域专线打回华北 `Cell-01` 主库，重蹈第 1.2 节 **`300 ms`** 串行放大的覆辙！正确架构是建立**边缘调度、七层单元网关与存储拦截的三层路由一致性**，把跨区代价死死摁在七层入口的**单次反向代理转发**上：

![三层路由对齐分片，错路请求由七层网关单次代转归位](assets/12-multi-dc-ha/fig-05.svg)

顺着上图的实线与虚线，追踪正常命中与漫游跑偏两条数据路径：
1. **第一层：边缘 GSLB / Anycast 粗粒度就近调度（[NET-11](./11-internet-bgp-anycast.md)）**：权威 DNS 按 EDNS Client Subnet（ECS）引导 `85%`–`95%` 的常驻用户直接落入归属单元所在地域（实线：`GSLB → Region A 网关 → Cell-01 微服务 → Cell-01 主库/MQ`，全程机房内 **`0.5 ms`** 闭环）。移动端 App 还可缓存响应头下发的专属单元域名 `cell01.api.example.com` 从源头消除跑偏。
2. **第二层：七层单元网关提取分片键与 `14.69 ms` 单次跨区代转**：当 `5%`–`15%` 漫游跑偏的 `Cell-01` 请求落入华东 `Region B 网关`（虚线）时，Envoy 终结 TLS 后从 JWT、`X-User-Id` 或 Cookie 提取 `user_id` 查内存路由表，确认归属华北 `Cell-01`，立即通过长保活 BBR 跨区专线 mTLS HTTP/2 连接池将请求**一次性反向代理至华北 `Region A 网关`**。全链路仅付出 **`1` 次跨区往返（`14.69 ms`）**，抵达 `Cell-01` 后的 `20` 次调用仍在同机房 `0.5 ms` 内完成，总耗时从 `315 ms` 压至 **`14.69 ms + 10 ms ≈ 25 ms`**。
3. **第三层：存储与消息队列的「本单元写入门禁（Write-Local Fencing）」**：数据访问层 SDK 执行写操作前强制核验单元令牌——若实例环境变量 `CELL_ID=cell-02` 却试图写归属 `cell-01` 的槽位，立即在本地抛出异常阻断脏写。

下面给出七层 Envoy 网关基于 Lua 过滤器校验 `X-User-Id` 分片槽位并执行本单元放行或跨区专线代转的生产级核心逻辑示例：

```yaml
# Envoy HTTP Filter: 解析分片键并按内存单元路由表决定本区直达或跨区专线代转
http_filters:
  - name: envoy.filters.http.lua
    typed_config:
      "@type": type.googleapis.com/envoy.extensions.filters.http.lua.v3.Lua
      default_source_code:
        inline_string: |
          local LOCAL_CELL = "cell-01"
          function envoy_on_request(handle)
            -- 防环护栏：已被对端网关代转过一次的请求严禁二次跨区弹球！
            if handle:headers():get("x-cell-proxied") == "1" then
              return
            end
            local uid = handle:headers():get("x-user-id")
            if uid ~= nil then
              local slot = tonumber(uid) % 10000
              local target_cell = (slot < 5000) and "cell-01" or "cell-02"
              -- 注入 W3C 标准 baggage 头，锁定下游全链路单元归属
              handle:headers():replace("baggage", "cell=" .. target_cell .. ",failover=false")
              if target_cell ~= LOCAL_CELL then
                handle:headers():add("x-cell-proxied", "1")
                handle:headers():replace("x-envoy-upstream-cluster", "dci_proxy_" .. target_cell)
              end
            end
          end
```

注意代码中极其关键的第 9 行 **`x-cell-proxied == "1"` 防环护栏（Anti-Loop Guard）**：在跨机房切流过渡期，若两端网关的单元路由表存在几百毫秒的版本不一致（Region B 认为槽位归 Region A，而 Region A 刚拿到新表认为槽位已切给 Region B），没有防环标记的请求会在 `15 ms` 专线上以每秒数十次的频率来回「打乒乓球」直至打爆网关文件描述符！限制最多代转 `1` 次是单元网关的保命底线。

### 3.3 全链路流量染色与上下文透传：堵死异步线程「跨区穿回」漏洞

即便南北向入口网关分流到了 `Cell-01`，东西向微服务仍潜伏着**上下文丢失引发的跨区流量穿回（Cross-Region Leakage）**：订单服务在 `Cell-01` 落库后若用裸 `new Thread()` 或未封装上下文传递器的 Go `go func()` 异步调积分服务，线程内单元标识丢失，RPC 客户端回退读取全局注册中心，就会把半数请求打到 `1500 km` 外的华东 `Cell-02` 节点。

根治跨区穿回需**标准协议染色 + 网络层出向围栏**双管齐下：
1. **W3C Trace Context 与 W3C Baggage 全链路透传** [[9]](https://www.w3.org/TR/trace-context/) [[10]](https://www.w3.org/TR/baggage/)：在网关统一注入 `traceparent` 与 `baggage`（如 **`baggage: cell=01,region=cn-north,failover=false`** 或 **`baggage: cell=02`**），由 OpenTelemetry SDK 与服务网格在 HTTP、gRPC 及 Kafka Header 间自动继承，强制负载均衡器仅挑选同 `cell` 实例；
2. **网络出向（Egress）围栏审计**：稳态下异地单元间仅有三条合法跨区通道（① 七层网关代转池、② 数据库异步 Binlog/WAL 复制流、③ 跨单元可靠消息总线）。在宿主机 eBPF（Cilium Hubble）或边界防火墙审计其余源 IP 直连异地 `3306`/`5432`/`6379` 端口的包数，平时须严格等于 **`0`**。

---

## 第 4 章 · 整机房流量逃逸（Region Drain）的顺序与容量防线

搭建好异地单元化只算走完上半场；当某城遭遇主干光缆全断、变电站火灾或存储集群瘫痪时，值班指挥官执行**整机房流量逃逸（Region Drain / Cell Failover）** 的先后顺序直接决定生死。

### 4.1 为什么「出事先切 DNS」会直接引爆二次级联雪崩？

缺乏演练的应急现场常犯致命误操作：「华北 `Cell-01` 超时，快把华北 VIP 的 DNS 权重改 `0` 全切华东！」这在生产环境必引爆**全站二次雪崩**：
1. **连接池冷启动与空缓存击穿（Cache Stampede）**：接管区未做容量核验与热点缓存预热时，双倍峰值瞬间穿透缓存打垮华东数据库；
2. **新旧双主并发脏写（Split-Brain Writes）**：改完权威 DNS 后长达 **`150 s`–`600 s`** 的缓存排空期内，持有旧 IP 的客户端仍持续写华北旧库；若华东备库已开放写入而旧库未封禁，两侧余额与库存立即冲突；
3. **跨区回源死锁**：若单元路由表未同步切换，华东网关收到原属 `Cell-01` 的请求后，会按旧表经专线反向代转回正在故障的华北机房。

### 4.2 五步严格逃逸序列与亚秒级收敛窗口复算

一次零脏写、零过载雪崩的整单元/整机房逃逸，必须严格遵循**自底向上（先核容量与锁状态、再切内部路由、最后排空外网 DNS）** 的五步标准序列：

![整机房逃逸禁先切 DNS，须按核容、切主、代转推进](assets/12-multi-dc-ha/fig-06.svg)

结合上图拆解五步逃逸的量化动作：
- **第 1 步：核验目标余量与预热（水位 `≤ 66.7%`）**：读取接管区 CPU、带宽与数据库连接池水位，确认 3 区互备下 **`≤ 66.7%`**（双区互备 `≤ 50%`）；超标时先自动触发非核心边缘接口降级腾出槽位。
- **第 2 步：冻结故障区旧主写入（`0` 脏写）**：将旧主 MySQL 置为 `super_read_only = ON` 并递增全局 **Fencing Epoch**；若故障区已断网失联，旧主在租约窗口（`< 2 s`）到期后自动锁死拒写，确保 **`0`** 条脑裂脏写。
- **第 3 步：切换数据所有权与路由表版本（`< 5 s`）**：计划演练等 Binlog 追平（`RPO = 0`）晋升备库；灾难断网按预案晋升新主（或强一致账户短暂切只读/延迟结算兜底），并向全网存活网关原子推送新版本单元路由表，全程 **`< 5 s`**。
- **第 4 步：存活七层网关 `1–2 RTT` 秒级反向代转**：线上八成机房故障中入口网关仍存活，收到新路由表后 **`0.5 s`** 内即将残余请求经专线反向代转至新主单元，客户端免重解析、仅增 **`1–2 RTT`** 即恢复读写。
- **第 5 步：收敛外网 GSLB / BGP 排空入口（`150 s` 标准窗口）**：最后将故障区权威 DNS VIP 权重置零或撤回 Anycast 前缀。

用 `tools/arith.py` 复算六层故障收敛窗口并拉到同一对数坐标轴对比：

```bash
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py bfd 50 3
BFD detection 150 ms
$ python3 /Users/bytedance/aiops/work/gh/series/sre-network/tools/arith.py dnswait 30 3 60
compliant failover 150 s (2.50 min)
```

![DNS 切流需 150 秒，网关代转与 BFD 将收敛压至亚秒级](assets/12-multi-dc-ha/fig-07.svg)

以 **`1 s`** 亚秒防线为界：① **光层与专线路由**（SRv6 TI-LFA **`0.035 s` / `35 ms`**，双专线 eBGP + 硬件 BFD **`50 ms × 3 = 0.15 s`**）及 ② **七层单元网关代转（`0.5 s`）** 均在亚秒内完成；③ **Anycast / NLB 健康撤回**（**`3`** 次探测）约 **`15 s`**；④ **权威 DNS 合规解析器**需 **`30 s × 3 + 60 s = 150 s`**；⑤ **违例长缓存客户端**（忽略 TTL 的旧版 JVM 或 HTTP/2 长连接池）残留高达 **`600 s`**，须靠网关代转配合主动下发 HTTP/2 `GOAWAY` 帧强制重连。

### 4.3 控制面与数据面解耦铁律：逃逸开关绝不能部署在故障区内部

整机房逃逸架构有一条血泪铁律：**负责执行流量逃逸的开关与数据面通道，绝不能对任何单点核心 Region 的控制面产生运行时依赖。** **2021 年 12 月 7 日 AWS 美东（`us-east-1`）中断事故** [[11]](https://aws.amazon.com/message/12721/) 中，大批完成双地域部署的企业之所以切不走流量，正是因为自建切流后台部署在 `us-east-1` 集群内，或切流脚本依赖托管于 `us-east-1` 的全局 DNS 管理面 API。

遵循 AWS 静态稳定性规范 [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/) 与 Netflix 多地域容灾经验 [[12]](https://netflixtechblog.com/active-active-for-multi-regional-resiliency-c47719f6685b)，逃逸控制面须满足三项硬指标：
- **切流开关走多区仲裁「数据面协议」**：如 AWS Route 53 ARC 将路由控制状态分布在 **5 个独立地理区域的数据面集群**上，直连任一存活区即可通过 Quorum 翻转开关 [[4]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)；自建体系须用跨 **3 个独立地域**的轻量 Etcd/Raft 集群承载 `64 KiB` 单元路由表；
- **演练前预置全部资源**：逃逸期间严禁现场调用 IAM 签发证书、创建负载均衡监听器或跨公网拉取容器镜像；
- **配备离线 Break-Glass 盲切脚本**：当图形化运维平台与 SSO 随主 Region 不可用时，SRE 凭本机离线私钥执行独立 CLI 脚本即可直推存活地域网关与权威 DNS。

---

## 第 5 章 · 多云互联与混合云专线（VPN over Internet vs 冗余双专线 BGP）的网络设计

除自建双中心与单云多地域外，大量金融、制造与出海企业运行在「线下自建数据中心（IDC）+ 一至两朵公有云」的混合云与多云架构之上。连接本地机房与云端 VPC 的网络桥梁一旦设计不当，轻则因非对称选路引发诡异断流，重则在并购扩建时撞上私网 IP 段大面积冲突的死胡同。

### 5.1 异局向冗余双专线 + 公网 IPsec IKEv2 三平面逃生拓扑

单条云专线（AWS Direct Connect、Google Cloud Interconnect 或 Azure ExpressRoute）SLA 通常仅 `99.9%`，接入点（PoP）仍需例行割接。按云厂商最高弹性规范 [[18]](https://docs.aws.amazon.com/directconnect/latest/UserGuide/high_resiliency.html)，生产混合云须构建「**两路异局向物理专线 + 一路公网 IPsec 隧道**」三平面：
1. **第一、二平面（异局向双物理专线）**：两条专线分别落地在**两个地理位置独立的云专线接入点**，经不同运营商异路由光纤接入自建机房两台独立核心路由器（如 `AS 65001`），稳态承载 **`MTU 9000`** 巨型帧低时延流量；
2. **第三平面（公网 IPsec IKEv2 逃生备路）**：双专线全断时，预建在互联网上的 **IPsec Site-to-Site VPN（RFC 7296 IKEv2 + AES-256-GCM 虚拟隧道接口 VTI）** [[14]](https://datatracker.ietf.org/doc/html/rfc7296) 自动接管核心信令与在线交易。

### 5.2 动态 BGP + 硬件 BFD `150 ms` 收敛与「去回程非对称防火墙黑洞」

混合云动态路由最易踩中**BGP 秒级慢收敛**与**去回程非对称触发状态防火墙丢包**两大陷阱：

![双专线中断 150ms 内由 BFD 触发 BGP 回退公网 IPsec](assets/12-multi-dc-ha/fig-08.svg)

对照上图从 **`t=0 ms`** 断纤到 **`t=150 ms`** 无损回退的三项配置铁律：
1. **eBGP 绑定硬件 BFD 压至 `150 ms`**：取代默认 `90`–`180 s` BGP Hold Timer，开启 **RFC 5880 BFD**（**`50 ms × 3 = 150 ms`**）[[15]](https://datatracker.ietf.org/doc/html/rfc5880)，`t=0 ms` 断纤后路由引擎于 **`t=150 ms`** 准时撤回专线前缀。
2. **去程 `Local_Preference` 与回程 `AS_PATH Prepend` 双向对称**：若只在自建机房（**`AS 65001`**）设专线 **`LP=200`**、IPsec **`LP=100`**，而未约束云端 VPC（**`AS 64512`**）回程选路，一旦去程走专线而回程 `SYN-ACK` 误入开启 `nf_conntrack` 的 IPsec 防火墙，报文即因缺失正向握手状态被判 `INVALID` 丢弃。通过 IPsec BGP 向云端宣告本地前缀时必须同步追加 **`AS_PATH Prepend: 65001 65001 65001`**（或低优 Community）[[18]](https://docs.aws.amazon.com/directconnect/latest/UserGuide/high_resiliency.html)，保证去回程严格同进同出。
3. **公网 IPsec VTI 强制钳制 `TCP MSS 1360 B`**：物理专线跑 `MTU 9000` 或 `1500 B`，而公网 IPsec 叠加外层 IP、NAT-T UDP 与 ESP/ICV 头尾后安全内层 MTU 约 `1400 B`；必须在 VTI 口预置双向 **`TCP MSS 1360 B`** 钳制，防止切入 VPN 后小包 `ping` 通、大包 TLS 与 SQL 卡死。

下面给出自建机房边界路由器（FRRouting `vtysh` + Linux `nftables`）落地双专线优先、BFD `150 ms` 联动与 IPsec VTI 对称回退及 MSS 钳制的完整配置片段：

```nginx
# 1. FRRouting (/etc/frr/frr.conf): 双专线 LP=200 + BFD 150ms，公网 IPsec VTI LP=100 + Prepend
router bgp 65001
 bgp router-id 192.0.2.10
 ! 物理云专线邻居（DX-1 / DX-2），绑定 50ms x 3 硬件 BFD
 neighbor 169.254.10.1 remote-as 64512
 neighbor 169.254.10.1 bfd 3 50 50
 neighbor 169.254.10.1 route-map RM_DX_IN in
 ! 公网 IPsec IKEv2 路由模式 VTI 邻居，低优托底
 neighbor 169.254.20.1 remote-as 64512
 neighbor 169.254.20.1 bfd 3 100 100
 neighbor 169.254.20.1 route-map RM_VPN_IN in
 neighbor 169.254.20.1 route-map RM_VPN_OUT out
!
route-map RM_DX_IN permit 10
 set local-preference 200
!
route-map RM_VPN_IN permit 10
 set local-preference 100
!
route-map RM_VPN_OUT permit 10
 set as-path prepend 65001 65001 65001
```

```bash
# 2. Linux nftables: 在公网 IPsec 虚拟隧道口 vti0 上双向钳制 TCP MSS 为 1360 B，消除切流后大包黑洞
sudo nft add table inet vpn_clamp
sudo nft 'add chain inet vpn_clamp forward { type filter hook forward priority mangle; policy accept; }'
sudo nft 'add rule inet vpn_clamp forward iifname "vti0" tcp flags syn tcp option maxseg size set 1360'
sudo nft 'add rule inet vpn_clamp forward oifname "vti0" tcp flags syn tcp option maxseg size set 1360'
```

### 5.3 重叠私网地址危机（`10.0.0.0/8` CIDR 撞车）的四类无痛解耦方案

在企业并购整合、集团多子公司互通或多云演进中，网络团队十有八九会撞上一场噩梦：**待打通的云 VPC 与线下自建机房当年都图省事，不约而同把核心生产网段划在了 RFC 1918 私网空间 [[16]](https://datatracker.ietf.org/doc/html/rfc1918) 的 `10.0.0.0/16` 或 `192.168.0.0/16`！** 三层路由表无法把同一个目标前缀同时指给本地接口和远端专线，强行重编线上数千台存量数据库与中间件的 IP 又动辄耗时半年。

针对不同业务耦合度，四类架构方案可无痛解耦重叠私网地址：
1. **单向服务级投影：PrivateLink / Private Service Connect（首选）**：跨云互访大多只需消费方单向调用提供方某项服务。借助 **AWS PrivateLink**（底层 Geneve 封装）或 **GCP Private Service Connect**，提供方将服务挂在内部 NLB 后发布为 Endpoint Service，消费方在本 VPC `10.0.0.0/16` 子网内生成本地弹性网卡 IP（如 `10.0.5.88`）直接访问，**两端即便 100% 撞在同一块 `10.0.0.0/16` 网段也完全解耦，且禁止提供方反向扫描消费方私网**。
2. **双向三层互通：Transit Gateway / Cloud WAN 私网双向 NAT（Double-NAT）**：遗留系统需按 IP 双向建连时，在互联枢纽用非重叠影子网段（如 `100.64.0.0/10` CGNAT 空间）执行 `SNAT + DNAT` 映射。
3. **七层代理网格：Service Mesh 东西向网关（East-West Gateway）**：由绑定独立中转地址的 Envoy 网关终结连接，按 mTLS SNI 主机名（如 `order.cell02.internal`）七层路由。
4. **治本之道：IPv6 双栈演进（GUA 或 RFC 4193 ULA）**：全面启用 IPv6 全球单播地址（GUA），或在私网按 **RFC 4193 唯一本地地址（ULA，`fd00::/8`）** [[17]](https://datatracker.ietf.org/doc/html/rfc4193) 随机生成 `40 bit` Global ID（两个 `/48` 前缀碰撞概率低于 $`10^{-12}`$），彻底终结地址冲突。

---

## 第 6 章 · Runbook：跨可用区/跨地域演练前核查与整机房断网切流清单

无论是每季度例行的同城单可用区断网演练、跨地域单元逃逸实战，还是线上突发跨机房延迟抖动，值班 SRE 均可对照下图四路定界决策树与 **12 项可量化核查清单** 逐条执行，杜绝盲目切流诱发二次事故：

![跨区异常先辨单边灰障与全断，再择机走局部摘除或逃逸](assets/12-multi-dc-ha/fig-09.svg)

- [ ] **1. 复算跨机房光纤时延基线与接口串行调用跳数**：执行 `python3 tools/arith.py fiber <里程km>` 与 `mtr -r -w -c 100 <对端IP>` 校准 RTT 基线，并在分布式 Trace 瀑布图中抽检核心写接口的 RPC+SQL 串行往返数 $`K`$。**判据**：跨地域（RTT `≥ 10 ms`）严禁跨区串行查远端主库（防 `20` 次调用放大至 **`300 ms`**），单请求跨区代转 **`≤ 1 RTT`**。
- [ ] **2. 审计同城 Multi-AZ 与异地单元的静态稳定水位（`66.7%` 红线）**：拉取近 7 天晚高峰各 AZ/单元 CPU、带宽与连接池水位，用 `python3 tools/arith.py headroom <N>` 复核。**判据**：3-AZ 集群峰值稳态 **`≤ 66.7%`**（告警线 `≤ 60%`），双中心互备 **`≤ 50%`**，4 单元 **`≤ 75.0%`**；超标且无自动降级预案前禁做真切流演练。
- [ ] **3. 核查负载均衡与 Kubernetes 同可用区拓扑感知路由**：执行 `kubectl get svc -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,TOPO:.metadata.annotations."service\.kubernetes\.io/topology-mode"` 与 `kubectl get endpointslices -n <ns> -l kubernetes.io/service-name=<svc> -o yaml | grep -A 3 hints`。**判据**：对称高吞吐服务已启用 `Auto` 且生成 `forZones` 提示，跨 AZ 流量占比下降 `60%` 以上。
- [ ] **4. 双向拨测识别单可用区「非对称丢包灰障」并整区驱逐**：三可用区交叉执行 `mtr -u -c 200 -i 0.05 <目标IP>`。**判据**：若单 AZ 单向丢包 `> 1%` 或存储 P99 达其余两区 `5` 倍以上，立即从入口 LB 摘除该 AZ 并迁出 Raft Leader，严禁误触发跨地域切主。
- [ ] **5. 验证存储旧主隔离锁（Fencing / Leader Lease 防脑裂）**：演练中用 `tc netem loss 100%` 阻断主库区与仲裁区心跳（保留客户端入口），执行 `mysql -e "SHOW GLOBAL VARIABLES LIKE '%read_only%';"`。**判据**：同城 Raft Leader 在租约超时（`< 2 s`）内自动退位拒写；异地切流第 2 步确认旧主 `super_read_only = ON` 或 Fencing Epoch 递增，确保 **`0`** 脏写。
- [ ] **6. 对齐单元路由表版本并测试 `x-cell-proxied` 防环护栏**：巡检各区网关 `curl -s http://127.0.0.1:9901/stats | grep cell_routing_version`，并构造错路请求 `curl -i -H "X-User-Id: 1001" https://<异地网关>/healthz`。**判据**：全球网关路由表版本一致；带 `x-cell-proxied: 1` 的请求绝不二次跨区转发。
- [ ] **7. 巡检 W3C `baggage` 单元染色与异常跨区直连连接**：执行 `ss -tn state established '( dport = :3306 or dport = :6379 or dport = :9092 )'` 过滤目标为异地私网段的连接，或审计 Cilium Hubble 流日志。**判据**：业务节点直连异地存储的活跃连接数严格等于 **`0`**。
- [ ] **8. 验证切流控制面零自依赖与 Break-Glass 盲切脚本**：预演屏蔽主 Region（如华北或 `us-east-1`）全部管控 API 后运行离线逃逸 CLI。**判据**：路由表托管于 `≥ 3` 地域数据面集群，单 Region 全断下离线脚本仍在 **`< 5 s`** 内推送新表至全部存活网关。
- [ ] **9. 按五步逃逸序执行 Region Drain 并监控 `GOAWAY` 排空**：依序执行「① 核容 `≤ 66.7%` → ② 锁旧主 → ③ 切归属晋升新主 → ④ 存活网关 **`0.5 s`** 开启 `1–2 RTT` 代转 → ⑤ 摘除 GSLB 权重」，配合 `dig +short @8.8.8.8 <域名>` 观测。**判据**：第 4 步后 `2 s` 内成功率恢复 `99.99%`；GSLB 合规流量 **`150 s`** 排空，超 **`600 s`** 顽固长连接由源网关发 HTTP/2 `GOAWAY` 强制重连。
- [ ] **10. 验收混合云双专线异局向冗余与 `150 ms` 硬件 BFD**：执行 `vtysh -c "show bfd peers"` 与 `vtysh -c "show ip bgp summary"` 并核对专线接入点编码。**判据**：双专线落地两个独立物理 PoP，BFD 状态 `Up` 且检测窗口达 `50 ms × 3 =` **`150 ms`**（或 `300 ms`）。
- [ ] **11. 演练双专线全断回退公网 IPsec 对称性与 `MSS 1360 B` 钳制**：维护窗挂起双专线 BGP，执行 `ip -s xfrm state`、`nft list ruleset | grep maxseg` 及 `ping -M do -s 1340 <云端IP>`。**判据**：去回程同步走 VTI 口（防火墙 `invalid` 丢包增量为 `0`），SYN 包 MSS 钳制为 **`1360 B`**，大包请求零卡死。
- [ ] **12. 回切（Failback）前核验反向复制追平与缓存预热**：故障区修复后先建立新主到修复区的反向复制，确认 `Seconds_Behind_Source == 0`、核心表校验一致且热点缓存预热完毕，再按五步序逆向切回。**判据**：回切全程 `RPO = 0`、错误率 `< 0.01%`。

## 延伸阅读

- 📎 [NET-10｜多数据中心｜跨机房互联与骨干网：光层 DWDM、专线、MPLS TE 与 SRv6](./10-dci-backbone-srv6.md)：深入物理光层 SRLG 同沟管道风险审计、`596.05 MiB` 长肥管道深缓冲路由器以及 Google B4 / SRv6 跨地域流量工程底座。
- 📎 [NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md)：拆解多活架构最外层的公网 BGP 多线接入、Anycast 任播路由收敛特性以及权威 DNS GSLB 的 ECS 精准调度原理。
- 📎 [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：探讨多数据中心入口遭遇 Tbps 级 DDoS 攻击时的 Anycast 清洗牵引，以及如何为全网路由与配置推送建立防级联瘫痪的变更护栏。
- 📎 [NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)：详解本篇第 2 章与第 3 章涉及的 Envoy 七层单元代转网关、拓扑感知路由以及服务网格流量染色在 Kubernetes 中的落地细节。
- 📎 系列外联动参考：应用层单元化数据拆分改造与全链路压测可参阅 [SRE-RunBook 第 12 篇：异地多活与单元化架构](https://zyaochen.github.io/sre-runbook/12-multi-active-cells/)；跨团队应急指挥与整机房断网切换演练剧本可对照 [SRE-RunBook 第 13 篇：流量调度与故障切流实战](https://zyaochen.github.io/sre-runbook/13-traffic-failover/)。

## 参考文献

[1] ITU-T. Characteristics of a single-mode optical fibre and cable. Recommendation G.652 (2016) [https://www.itu.int/rec/T-REC-G.652](https://www.itu.int/rec/T-REC-G.652)

[2] James C. Corbett et al. Spanner: Google's Globally-Distributed Database (USENIX OSDI, 2012) [https://www.usenix.org/conference/osdi12/technical-sessions/presentation/corbett](https://www.usenix.org/conference/osdi12/technical-sessions/presentation/corbett)

[3] Diego Ongaro & John Ousterhout. In Search of an Understandable Consensus Algorithm (Extended Version) (USENIX ATC, 2014) [https://www.usenix.org/conference/atc14/technical-sessions/presentation/ongaro](https://www.usenix.org/conference/atc14/technical-sessions/presentation/ongaro)

[4] Becky Weiss & Mike Furr. Static Stability Using Availability Zones (AWS Builders' Library, 2019) [https://aws.amazon.com/builders-library/static-stability-using-availability-zones/](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)

[5] Colm MacCárthaigh. Workload Isolation Using Shuffle-Sharding (AWS Builders' Library, 2019) [https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/](https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/)

[6] AWS Architecture Center. Guidance for Cell-Based Architectures — Reducing Fault Scope with Cell-Based Architectures (2023) [https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html](https://docs.aws.amazon.com/wellarchitected/latest/reducing-fault-scope-with-cell-based-architectures/reducing-fault-scope-with-cell-based-architectures.html)

[7] Jason Warner. October 21 Post-Incident Analysis (GitHub Engineering Blog, 2018) [https://github.blog/news-insights/company-news/october-21-post-incident-analysis/](https://github.blog/news-insights/company-news/october-21-post-incident-analysis/)

[8] Kubernetes Documentation. Topology Aware Routing (2024) [https://kubernetes.io/docs/concepts/services-networking/topology-aware-routing/](https://kubernetes.io/docs/concepts/services-networking/topology-aware-routing/)

[9] W3C Recommendation. Trace Context Level 1 (2021) [https://www.w3.org/TR/trace-context/](https://www.w3.org/TR/trace-context/)

[10] W3C Recommendation. Propagation Format for Distributed Context: Baggage (2024) [https://www.w3.org/TR/baggage/](https://www.w3.org/TR/baggage/)

[11] AWS Post-Event Summary. Summary of the AWS Service Event in the Northern Virginia (US-EAST-1) Region (2021) [https://aws.amazon.com/message/12721/](https://aws.amazon.com/message/12721/)

[12] Adrian Cockcroft et al. Active-Active for Multi-Regional Resiliency (Netflix Technology Blog, 2013) [https://netflixtechblog.com/active-active-for-multi-regional-resiliency-c47719f6685b](https://netflixtechblog.com/active-active-for-multi-regional-resiliency-c47719f6685b)

[13] Uber Engineering. Designing Schemaless, Uber Engineering's Scalable Datastore (2021) [https://www.uber.com/blog/schemaless-part-one-designing-schemaless/](https://www.uber.com/blog/schemaless-part-one-designing-schemaless/)

[14] Charlie Kaufman, Paul Hoffman, Yoav Nir, Pasi Eronen & Tero Kivinen. Internet Key Exchange Protocol Version 2 (IKEv2). RFC 7296 (2014) [https://datatracker.ietf.org/doc/html/rfc7296](https://datatracker.ietf.org/doc/html/rfc7296)

[15] Dave Katz & Dave Ward. Bidirectional Forwarding Detection (BFD). RFC 5880 (2010) [https://datatracker.ietf.org/doc/html/rfc5880](https://datatracker.ietf.org/doc/html/rfc5880)

[16] Yakov Rekhter, Bob Moskowitz, Daniel Karrenberg, Geert Jan de Groot & Eliot Lear. Address Allocation for Private Internets. RFC 1918 (1996) [https://datatracker.ietf.org/doc/html/rfc1918](https://datatracker.ietf.org/doc/html/rfc1918)

[17] Robert M. Hinden & Brian E. Carpenter. Unique Local IPv6 Unicast Addresses. RFC 4193 (2005) [https://datatracker.ietf.org/doc/html/rfc4193](https://datatracker.ietf.org/doc/html/rfc4193)

[18] AWS Documentation. AWS Direct Connect Resiliency Recommendations (2024) [https://docs.aws.amazon.com/directconnect/latest/UserGuide/high_resiliency.html](https://docs.aws.amazon.com/directconnect/latest/UserGuide/high_resiliency.html)

---

上一篇：[NET-11｜多数据中心｜互联网边界与全局调度：自治系统、Peering、BGP 劫持泄露、Anycast 与 GSLB](./11-internet-bgp-anycast.md) · [目录](./README.md) · 下一篇：[NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)


