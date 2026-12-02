# NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域

> **一句话**：机房东西向流量占比跃升至 `70%`–`85%` 以上后，依赖生成树阻塞 `50%` 上联、靠框式核心层层收敛（`8:1` 至 `20:1`）的传统三层树沦为延迟与单点故障放大器；现代数据中心用固定端口商用交换芯片拼出折叠 Clos 横向多平面织网——用 $`k^2/2`$ 与 $`k^3/4`$ 算准无阻塞规模，用 $`(M-1)/M`$ 卡死单平面宕机不拥塞的稳态水位，再把二层广播域封在机架顶置交换机（ToR）之内。
>
> 🎯 **这篇文档解决什么问题**：走出单机内核协议栈（见 [NET-05](./05-linux-netstack.md)）后，SRE 管机房网络常遇到三类追问：「同样是 `64` 口交换机，两层 Leaf-Spine 与三层 Pod 能无阻塞接多少台主机？」「通用计算的 `3:1` 收敛比搬到存储或 AI 训练集群为何立刻引爆尾延迟？」「为什么配了双上联 MLAG 的机柜会在升级中整柜双杀、拖垮 `3` 副本 etcd 仲裁？」本篇从东西向流量特征出发，推导 Clos 端口算术、收敛比与多平面降级余量、机架与 Pod 故障域边界，以及带外管理网（OOB）与 BGP `GSHUT` 无损摘流规程。
>
> 使用方式：第 1 章拆解东西向流量如何击穿传统三层树、STP 冗余浪费与框式核心爆炸半径；第 2 章推导 Clos 无阻塞条件、两层 $`k^2/2`$ 与三层 $`k^3/4`$ 端口算术及一分四（Breakout）拆口效应；第 3 章核算 `1:1`、`2:1`、`3:1` 收敛比取舍与多平面优雅降级水位（如 `4` 平面 `75.0%` 上限）；第 4 章对比单 ToR、双 ToR MLAG 与纯三层双归属（BGP to the Host），给出 Raft 反亲和排布与光模块失效率治理；第 5 章梳理带外物理隔离铁律与 RFC 8326 `65535:0` 摘流闭环。容量评估或变更评审可直接跳至第 6 章执行 `12` 项 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **东西向流量反超南北向（占总量 `70%`–`85%` 以上）是传统三层树退场的根本原因**。微服务扇出、三副本存储复制与集合通信把单次外部请求放大为数十至数百次跨机架交互 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/) [[9]](https://dl.acm.org/doi/10.1145/2785956.2787472)；传统树形拓扑靠生成树协议（STP）阻塞 `50%` 上联防环，在汇聚与核心层叠加 `8:1` 至 `20:1` 收敛 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)，跨区流量在发卡弯路径上排队丢包，双框核心主控脑裂更会波及全机房。
- **端口基数 $`k`$ 的商用交换芯片按幂律放大无阻塞规模：两层 $`k^2/2`$、三层 $`k^3/4`$**。沿用 Charles Clos（1953）多级无阻塞交换定理 [[1]](https://ieeexplore.ieee.org/document/6770468)，`64` 口交换机在 `1:1` 配比下（`32` 下联 + `32` 上联），两层 Leaf-Spine 可接 **`2,048`** 个端口，三层 Pod + Super-Spine 可接 **`65,536`** 个无阻塞端口 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)；将 `32×400G` 经 `4×100G` Breakout 拆为有效基数 $`k = 128`$，三层规模跃升至 **`524,288`** 个 `100G` 口。
- **收敛比用光模块成本置换突发尾延迟，多平面 Spine 必须预留 $`1/M`$ 降级余量**。通用无状态计算采用 `2:1`–`3:1` 收敛比可省去过半上联光模块，分布式存储与 AI 训练必须坚守 `1:1` [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)；$`M`$ 个并行 Spine 平面单台退出损失 $`1/M`$ 截面带宽，故 `4` 平面稳态峰值严禁越过 **`75.0%`**（`8` 平面 **`87.5%`**、`16` 平面 **`93.8%`**），远优于双框核心 `50.0%` 的容量断崖。
- **机架（Rack/ToR）是天然物理故障域，应规避 MLAG 控制面耦合并强制共识副本跨域反亲和**。双 ToR MLAG 靠私有 Peer-Link 同步状态，升级异常或脑裂易致整柜双杀 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)；大规模机房宜选「单 ToR + 应用跨柜容错」或零耦合「纯三层双归属（BGP to the Host）」，并强制 `3` 副本 etcd/Raft 分散在 `3` 个独立机架或 Pod 以保住 `2/3` 多数派仲裁 [[13]](https://raft.github.io/raft.pdf)。
- **带外管理网（OOB）严禁借道业务网，交换机维护须先发 RFC 8326 `GSHUT`（`65535:0`）排空流量**。OOB 交换机、串口服务器与 BMC 必须具备独立物理链路、双路供电与本地应急鉴权，防止主网中断锁死修复通道 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)；重启 Leaf/Spine 前先通告 `65535:0` 让上下游将 `LOCAL_PREF` 降为 `0` 切走 ECMP 流量，待端口速率归零再操作，实现零丢包维护 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。

本文把全书四个核心维度落到数据中心拓扑：**连通与寻址**厘清二层广播域收敛于 ToR、上联全三层 ECMP 的边界重构；**容量与排队**用闭合公式核算 Clos 端口规模、`1:1` 至 `3:1` 收敛比与多平面安全余量；**故障域与收敛**量化光模块、机架、Pod 与 MLAG 四级爆炸半径及共识反亲和准则；**可观测与护栏**建立 LLDP 连线核验、光衰/误码巡检、OOB 独立审计与 `GSHUT` 摘流门禁。

![三级折叠 Clos 用横向多平面取代框式单点核心](assets/06-clos-topology/fig-01.svg)

| 章节 | 回答的架构与运维问题 | 核心拓扑机制与算术 | 首选核查工具与标准 |
|---|---|---|---|
| 第 1 章 · 三层树的崩塌 | 为何东西向占优后，STP + 双框核心频发拥塞与全局停摆？ | 发卡弯路径、STP `50%` 阻塞、`20:1` 收敛 | IEEE 802.1D、流量矩阵 |
| 第 2 章 · Clos 端口算术 | `32` 或 `64` 口盒式交换机怎样无阻塞拼出数万节点集群？ | 折叠 Clos、$`k^2/2`$、$`k^3/4`$、`4×100G` 拆口 | `tools/arith.py clos` |
| 第 3 章 · 收敛比与降级余量 | 何时选 `1:1` 或 `3:1`？`4` 台 Spine 稳态最多跑到多少？ | 收敛比、截面带宽、$`(M-1)/M`$ 余量 | `tools/arith.py headroom` |
| 第 4 章 · 故障域与双归属 | 单上联、MLAG 与三层 BGP 主机怎么选？`3` 副本怎么摆？ | MLAG Peer-Link、BGP 主机、反亲和排布 | RFC 7938、IEEE 802.3ad |
| 第 5–6 章 · OOB、摘流与 Runbook | 怎样防带外锁死？升级 Spine 如何做到业务零丢包？ | 独立 OOB、RFC 8326 `65535:0`、`12` 项门禁 | `lldpctl`、`vtysh`、`ethtool -m` |

## 第 1 章 · 东西向流量压垮传统三层树（Core-Aggregation-Access）

单体应用时代，企业机房普遍采用**核心层（Core）— 汇聚层（Aggregation）— 接入层（Access）**三层树形拓扑。彼时约 `80%` 流量发生在公网客户端与单台服务器之间（**南北向，North-South**），服务器间横向交互不足 `20%`。进入云原生、分布式存储与 AI 训练时代后，流量比例彻底倒置，传统三层树的设计假设逐一崩塌 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)。

### 1.1 流量流向反转：从南北向 80/20 到东西向 70%–85% 以上

现代机房内，一次公网 `2 KiB` 请求会在后台触发密集的横向数据交换（**东西向，East-West**）：

1. **微服务调用扇出**：入口网关剥离 TLS（见 [NET-04](./04-udp-quic-dns-tls.md)）后，单次请求常扇出调用 `20`–`100` 个鉴权、召回、排序与缓存实例，内部 RPC 流量远超入口南北向流量 [[9]](https://dl.acm.org/doi/10.1145/2785956.2787472)。
2. **分布式存储多副本同步与重构**：写入 `1 MiB` 数据块需同步复制至跨机架的另外 `2` 个副本；节点离线触发后台重平衡时，数十个机架间会拉起高吞吐并发恢复流 [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)。
3. **大数据 Shuffle 与 AI 集合通信**：Spark 全量混洗与 GPU 训练的 AllReduce 梯度同步（见 [NET-18](./18-ai-collective-traffic.md)）近 `100%` 消耗在计算节点之间。

Roy 等人（SIGCOMM 2015）对 Meta 生产机房的实测表明，跨机架东西向流量占总流量的 **`70%`–`85%` 以上**，且流量均匀散布在大量机架间，并不存在「大部分流量留在同柜内」的局部性 [[9]](https://dl.acm.org/doi/10.1145/2785956.2787472)。Google *Jupiter Rising*（SIGCOMM 2015）与 Meta F4/F16 架构报告同样指出，任意节点间的**无差别截面带宽（Any-to-Any Bisection Bandwidth）**已成为算力交付的首要瓶颈 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 1.2 二层生成树（STP）阻塞一半上联与大二层广播泛洪

早期机房为支持虚拟机跨柜迁移不换 IP，常把二层 VLAN 从接入层拉通至汇聚层，拼成上千台主机的「大二层」域。由于以太网二层帧缺少 TTL 字段（见 [NET-01](./01-l2-l3-mtu.md)），接入交换机双上联至两台汇聚交换机形成的物理环路必须靠 **IEEE 802.1D 生成树协议（STP / RSTP）** 破环，将一半冗余上联置为 **`Blocking`（阻塞）态** [[10]](https://standards.ieee.org/ieee/802.1D/3305/)：

- **冗余带宽腰斩**：插满双上联光模块与跳线，平时却有 **`50%` 上联处于阻塞闲置态**；主上联断开触发 RSTP 拓扑变更（TCN）刷空 MAC 表时，还会引发全网未知单播泛洪毛刺 [[10]](https://standards.ieee.org/ieee/802.1D/3305/)。
- **广播风暴全域传染**：ARP/DHCP 广播或异常网卡发包会被无差别复制至域内所有机架；一旦单向链路故障导致 BPDU 丢失、阻塞口误转发，几秒内的二层环路就能把双汇聚控制面 CPU 打满 `100%`。
- **子网死绑物理位置**：即便把网关下沉到汇聚组，VLAN 子网仍绑定在固定机架群上，导致空闲机器因跨区带宽不足与 IP 割裂无法借调，造成算力孤岛 [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)。

### 1.3 8:1 到 20:1 收敛漏斗与框式双核心爆炸半径

传统三层树更致命的缺陷是**层层带宽收敛与纵向框式核心（Chassis Switch）单点耦合** [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)。假设源机架接入交换机下联 `40` 台 `10G` 主机（满载 `400 Gbps`），有效上联 `50 Gbps` 进汇聚层，首站即产生 **`8:1`** 收敛；汇聚层汇总数千台主机后再经有限高速口上联至顶端两台框式核心，跨汇聚区收敛比进一步恶化至 **`20:1`** [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)。

![传统三层树在东西向发卡弯路径上层层收敛丢包](assets/06-clos-topology/fig-02.svg)

跨汇聚区的东西向报文被迫走完「源接入 → 源汇聚（`8:1`）→ 框式核心（`20:1`）→ 目的汇聚 → 目的接入」发卡弯路径：全机房对半切开的截面带宽仅占主机总接入带宽的 `5%`，一次存储重构即可打爆核心下行队列，令在线业务 **P99** RTT 飙升数十倍（见 [NET-03](./03-tcp-congestion.md)）。同时全网命系 **`2` 台巨型框式核心**：单台升级或背板故障即损失 **`50.0%`** 核心容量；若两台框式核心启用私有集群虚拟化（VSS / IRF）合并控制面，主控软件死锁或心跳脑裂将直接导致 **`100%` 全机房瘫痪** [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

## 第 2 章 · Clos 网络与两层 Leaf-Spine 的端口算术

突破框式核心瓶颈的唯一出路，是用大批量固定端口、单芯片**商用盒式交换机（Merchant Silicon Switch）**横向拼出无阻塞交换矩阵。其数学基础源自贝尔实验室 **Charles Clos** 在 **1953 年**提出的无阻塞多级交换理论 [[1]](https://ieeexplore.ieee.org/document/6770468)。

### 2.1 Charles Clos（1953）定理与折叠胖树映射

Clos 研究了如何用小端口开关分输入级、中间级、输出级级联替代巨型单级开关：设输入级每台开关接 $`n`$ 个输入，中间级设 $`m`$ 台开关且与输入/输出级每台开关各连 `1` 条链路。当 $`m \ge 2n - 1`$ 时电路呼叫严格无阻塞；当 **`m ≥ n`**（对称配比取 $`m = n`$）时满足可重排无阻塞，总输入容量精确等于中间级转发总容量 [[1]](https://ieeexplore.ieee.org/document/6770468)。在分组交换以太网中，借助三层 **ECMP**（见 [NET-02](./02-ip-routing-ecmp.md)）按五元组哈希将海量并发流均摊到 $`m = n`$ 台中间级交换机上，即可在统计意义上逼近全线速无阻塞转发 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)。

Al-Fares 等人在 **SIGCOMM 2008** Fat-Tree 论文中利用以太网跳线的**全双工**特性，将三级单向 Clos 沿中间级对折（Folded Clos）[[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)：输入级与输出级合并为机架顶置接入交换机 **Leaf（ToR）**，中间级展开为横向并行的脊交换机 **Spine**，仅凭 `32`、`48`、`64`、`128` 口商用单芯片盒式设备便取代了天价框式核心 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 2.2 折叠两层 Leaf-Spine 的无阻塞端口算术（$`k^2/2`$）

设同构盒式交换机的等速全双工端口基数（Radix）为偶数 $`k`$，在 **`1:1` 无阻塞**约束下推导两层 Leaf-Spine 的最大规模 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)：

1. **Leaf 端口对半切分**：每台 Leaf 用 **$`k/2`$ 个下联口**接本柜服务器，**$`k/2`$ 个上联口**一对一连向不同 Spine（全部跑三层点对点路由，零端口阻塞）。
2. **Spine 与 Leaf 台数上限**：Leaf 有 $`k/2`$ 个上联口，故最多部署 **$`N_{\text{spine}} = k/2`$ 台 Spine**；每台 Spine 有 $`k`$ 个端口各连一台 Leaf，故全网最多挂载 **$`N_{\text{leaf}} = k`$ 台 Leaf**。
3. **两层无阻塞主机端口总数**：$`k`$ 台 Leaf 各出 $`k/2`$ 个主机口，总规模为：

$$N_{\text{host, 2-tier}} = N_{\text{leaf}} \times \frac{k}{2} = \frac{k^2}{2}$$

全网共需交换机 $`\frac{3}{2}k`$ 台。任意跨柜通信（如 `Leaf #1` 到 `Leaf #63` 或 `Leaf #64`）均严格只经 **1 台 Spine**（`32` 路 ECMP 选 1，固定 2 跳跨交换机延迟），完全等距。代入主流 **`k = 64` 口交换机**（`64×100G` 或 `64×400G`）：`64` 台 Leaf（`32` 下联 + `32` 上联）配 `32` 台 Spine（`Spine #1`..`#32`），共 `96` 台盒式交换机无阻塞交付 **`2,048`** 个主机端口；若取 **`k = 32`**（`32×400G`），则交付 **`512`** 个无阻塞端口。

![k 口商用交换机折叠为两层全活 ECMP 无阻塞矩阵](assets/06-clos-topology/fig-03.svg)

### 2.3 三层 Pod / Super-Spine 扩展算术（$`k^3/4`$）与 Breakout 拆口

当单集群超过 `2,048` 台节点时，将两层单元封装为模块化 **Pod**，上方再加一层 **Super-Spine** 构成**三层折叠 Clos** [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)：

1. **单 Pod 容量**：每个 Pod 含 $`k/2`$ 台 ToR Leaf 与 $`k/2`$ 台 Pod Spine；每台 Leaf 下联 $`k/2`$ 台主机、上联连满本 Pod 的 $`k/2`$ 台 Pod Spine，单 Pod 容纳 **$`k^2/4`$ 个主机口**。
2. **跨 Pod 互联**：每台 Pod Spine 剩余 $`k/2`$ 个上联口朝上连向 Super-Spine，每个 Pod 共伸出 $`k^2/4`$ 条上联，对应部署 **$`N_{\text{super-spine}} = k^2/4`$ 台 Super-Spine**；每台 Super-Spine 的 $`k`$ 个口各连 `1` 个 Pod，全网最多平铺 **$`N_{\text{pod}} = k`$ 个 Pod**。
3. **三层无阻塞主机端口总数**：按 $`k`$ 的立方律扩展（共耗用 $`\frac{5}{4}k^2`$ 台交换机）：

$$N_{\text{host, 3-tier}} = N_{\text{pod}} \times \frac{k^2}{4} = \frac{k^3}{4}$$

调用 `tools/arith.py clos` 对基数 `32`、`48`、`64`、`128` 确定性复算（公式汇总见 [NET-22](./22-network-arithmetic.md)）：

```bash
$ python3 tools/arith.py clos 32
2-tier Leaf-Spine 512 ports, 3-tier Clos 8,192 ports (1:1 non-blocking)
$ python3 tools/arith.py clos 48
2-tier Leaf-Spine 1,152 ports, 3-tier Clos 27,648 ports (1:1 non-blocking)
$ python3 tools/arith.py clos 64
2-tier Leaf-Spine 2,048 ports, 3-tier Clos 65,536 ports (1:1 non-blocking)
$ python3 tools/arith.py clos 128
2-tier Leaf-Spine 8,192 ports, 3-tier Clos 524,288 ports (1:1 non-blocking)
```

立方律解释了**一分四拆口线缆（Breakout Cable，如 `400G → 4×100G`）**的巨大威力 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)：单芯片 `12.8 Tbps` 交换机按原生 **`32×400G`**（$`k = 32`$）组网，两层仅接 **`512`** 口、三层 **`8,192`** 口；若用并行光模块或分支线缆把每个 `400G` 口拆成 **`4×100G`**，有效基数翻 `4` 倍至 **`k = 128`**，仅靠两层 Leaf-Spine 即可无阻塞接入 **`8,192`** 台 `100G` 主机（直接省去整层 Super-Spine 与两跳光模块！），铺满三层更高达 **`524,288`** 口。Google Jupiter 与 Meta F16（`128×100G` Minipack）均借此大幅压低了层数、跳数与光电成本 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/) [[15]](https://dl.acm.org/doi/10.1145/3544216.3544265)。

![交换芯片端口基数 k 按立方律放大三层 Clos 规模](assets/06-clos-topology/fig-04.svg)

## 第 3 章 · 收敛比（Oversubscription Ratio）与多平面降级余量

算清 `1:1` 无阻塞上限后，工程落地必须在资本开支（CAPEX）与突发尾延迟之间精确取舍：在 `100G`/`400G` 织网中，光模块与主干光纤常占网络总成本的 `50%` 以上 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[15]](https://dl.acm.org/doi/10.1145/3544216.3544265)；但若把收敛比压得过狠，或让 `4` 台 Spine 日常越过 `75.0%` 水位，一次微突发或单台维护重启就会触发全网丢包。

### 3.1 ToR 与 Pod 边界收敛比：1:1、2:1 与 3:1 的负载分界

任一交换层的**收敛比（Oversubscription Ratio）**定义为**下联总接入带宽**与**上联总转发带宽**之比：

$$R_{\text{os}} = \frac{\sum BW_{\text{downlink}}}{\sum BW_{\text{uplink}}}$$

若 ToR 层收敛比为 $`R_{\text{tor}}`$、Pod 边界收敛比为 $`R_{\text{pod}}`$，跨 Pod 端到端最坏收敛比为 $`R_{\text{tor}} \times R_{\text{pod}}`$。以典型 `1U` ToR Leaf（下联 **`48` 台 `25 Gbps` 主机**，满载注入 $`48 \times 25\text{ Gbps} = \mathbf{1,200\text{ Gbps}}`$）对比三种 `100 Gbps` 上联配比：

1. **`1:1` 无收敛**：配 **`12` 个 `100 Gbps` 上联口**（共 `1,200 Gbps`）。`48` 台主机同时线速外发也不受带宽漏斗限制（ECMP 哈希极化问题见 [NET-07](./07-dc-bgp-bfd.md)）。**适用场景**：分布式块存储（Ceph / NVMe-oF 复制网）、RDMA/RoCEv2 无损计算网与 AI 大模型训练（见 [NET-19](./19-rdma-rocev2-pfc.md)）——同步屏障下全体节点同毫秒打满网卡，大于 `1:1` 即刻转化为缓冲溢出与训练停等。
2. **`2:1` 轻度收敛**：配 **`6` 个 `100 Gbps` 上联口**（共 `600 Gbps`），上联光模块、主干光纤与 Spine 端口直接**节省 `50%`**，允许整柜均速跑 `12.5 Gbps`（或 `24` 台满速并发）。**适用场景**：高吞吐在线微服务与混合容器池 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。
3. **`3:1` 经济收敛**：配 **`4` 个 `100 Gbps` 上联口**（共 `400 Gbps`），上联侧硬件开销较 `1:1` **锐减 `66.7%`**。但在多对一扇入（Incast）或镜像批量拉取窗口内，下联 `1,200 Gbps` 涌向 `400 Gbps` 出口会产生每秒 `800 Gbps`（每毫秒 `100 MB`）的队列积压，极易打穿商用浅缓冲芯片（`32 MiB`–`132 MiB` 共享缓冲，见 [NET-09](./09-microburst-kernel-bypass.md)）并拉爆 P99 尾延迟。**适用场景**：主机网卡均值利用率低于 `10%` 的无状态业务与通用虚拟机池。

三层 Pod 架构常实施**分层收敛**：Pod 内百米短距多模链路保持 **`1:1`** 保障高吞吐局部性，跨楼宇长距单模光模块的 **Pod Spine ↔ Super-Spine 边界**按业务等级设 **`1:1` 至 `3:1`** [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 3.2 多平面 Spine 优雅降级余量：为什么 4 平面稳态严禁越过 75.0%

Clos 将纵向核心拆散为 **$`M`$ 个物理独立、零控制面耦合的横向转发平面（Spine Planes）** [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/) [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。当其中 **`1` 台 Spine 掉电损坏或例行维护摘流**时，全网截面带宽损失 **$`1/M`$**，存活的 **`M - 1` 台 Spine** 必须无拥塞承接全量业务。因此故障前 Spine 层的**最高允许稳态利用率 $`U_{\max}`$** 为：

$$U_{\max}(M) = \frac{M - 1}{M} = 1 - \frac{1}{M}$$

用 `tools/arith.py headroom` 复算不同平面数 $`M`$ 的安全稳态水位：

```bash
$ python3 tools/arith.py headroom 2
max steady utilization 50.0%
$ python3 tools/arith.py headroom 4
max steady utilization 75.0%
$ python3 tools/arith.py headroom 8
max steady utilization 87.5%
$ python3 tools/arith.py headroom 16
max steady utilization 93.8%
```

- **双框核心（$`M = 2`$）**：挂掉 `1` 台瞬间损失 **`50.0%`** 容量；平时若跑到 `55%`，单台离线后存活核心飙至 `110%` 持续丢包，迫使日常稳态死卡在 **`50.0%`** 以下。
- **`4` 平面 Spine（$`M = 4`$）**：单台 Spine 退出仅损失 **`25.0%`** 容量，剩余 `3` 台承接流量，将最高稳态水位提升至 **`75.0%`**！对 SRE 而言，**`75.0%` 是 `4` 平面机房的容量红线**（扣除微突发后日常告警线常设在 `60%`–`65%`），一旦越线即丧失热摘流单台 Spine 维护的余量。
- **`8` 与 `16` 平面 Spine（$`M = 8, 16`$）**：单平面退出分别仅损 **`12.5%`** 与 **`6.25%`** 容量，稳态上限升至 **`87.5%`** 与 **`93.8%`**（精确值 `93.75%`），平面越细、单点故障水花越小。

![四平面 Spine 允许 75.0% 稳态负载下容忍单台宕机](assets/06-clos-topology/fig-05.svg)

### 3.3 工业界多平面实例：从 Meta F4 / F16 到 Google Jupiter

- **Meta F4 到 F16**：2014 年第一代 **F4** 每个 Pod 配 `4` 台汇聚交换机连入 **`4` 个 `40 Gbps` Spine 平面** [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)；2019 年第二代 **F16** 改用自研单芯片 `12.8 Tbps`（`128×100G`）Minipack 盒式交换机，将每个 Pod 拆细为 **`16` 台汇聚交换机**对应 **`16` 个独立 `100G` Spine 平面**，整楼截面带宽翻 `4` 倍，单平面停机维护仅影响 `6.25%` 容量 [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。
- **Google Jupiter**：第五代 Jupiter 用高基数商用交换芯片拼出超 **`1.3 Pbps`** 截面带宽支持十万台 `10G`–`40G` 服务器互通 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)；2022 年 *Jupiter Evolving* 引入光路交换机（OCS）动态互连聚合块，削减 `41%` 功耗与 `30%` 资本开支 [[15]](https://dl.acm.org/doi/10.1145/3544216.3544265)。

## 第 4 章 · 机架（Rack/ToR）与 Pod 故障域：MLAG 双上联与纯三层双归属的取舍

Spine-Leaf 之间全跑三层路由已无争议，但在最后一跳——**宿主机如何接入机架顶置交换机（ToR）**——架构取舍直接决定了机柜爆炸半径与升级风险。

### 4.1 宿主机接入 ToR 的三种形态：为什么 MLAG 易演变为整柜双杀

围绕单机是否容忍单台 ToR 故障，主流机房存在三种接入形态 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)：

1. **方案 ① 单 ToR 单上联**：每柜仅设 **`1` 台 ToR**，柜内 **`32`–`48` 台主机**各用 **`1` 口**直连 ToR，二层终结于柜顶 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。ToR 故障会让整柜离线，但机柜本身就共享供电支路（PDU），只要上层分布式应用具备跨机架容错，省去一半接入交换机与零状态耦合反而令运维最简单可控（Meta 与 Google 主力机架广泛采用）[[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。
2. **方案 ② 双 ToR 跨框聚合（MLAG / vPC / CLAG）**：柜顶设 `2` 台 ToR，主机双网口跑标准 **IEEE 802.1AX（原 IEEE 802.3ad）LACP**（`bonding mode=4`）分连双 ToR [[11]](https://standards.ieee.org/ieee/802.1AX/7188/)，双 ToR 之间靠私有 **Peer-Link** 与心跳线同步 MAC/ARP 表伪装成单台二层交换机 [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。主机侧核查命令如下：

```bash
$ cat /proc/net/bonding/bond0 | grep -E 'Bonding Mode|Hash Policy|Aggregator ID|Actor Churn'
Bonding Mode: IEEE 802.3ad Dynamic link aggregation
Transmit Hash Policy: layer3+4 (1)
Aggregator ID: 1
Actor Churn State: none
```

   MLAG 的致命隐患在于**共享控制面命运**：① 同步进程内存泄漏或状态机 Bug 会顺着 Peer-Link 传染对端，造成双 ToR 同时停摆；② Peer-Link 断链触发防脑裂逻辑强关副 ToR 全部下联口，若心跳同断则双主脑裂引发严重乱序黑洞；③ IEEE 802.3ad 未标准化跨框同步协议，同组无法混插异构厂商设备，跨版本升级（ISSU）极易因协议不兼容双杀整柜 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。（仅需主备容灾时，主机 `bonding mode=1 active-backup` 直连无 Peer-Link 的独立双 ToR 反而更稳妥。）
3. **方案 ③ 纯三层双归属（BGP to the Host）**：把三层路由直推到宿主机内核！双 ToR 之间**零 Peer-Link、零二层互通**；宿主机运行 **FRRouting（FRR）** 或 BIRD [[17]](https://docs.frrouting.org/en/latest/bgp.html)，双网口各自与两台独立 ToR 建立点对点 eBGP + BFD 会话（详见 [NET-07](./07-dc-bgp-bfd.md)），同时宣告绑定在 `lo` 上的 `/32` 或 `/128` 业务 IP。平时走 `2` 路 ECMP 双活转发；任一 ToR 掉电或重装 NOS，百毫秒内无感切至存活 ToR，兼得硬件双冗余、控制面零耦合与多厂商混搭自由 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

![纯三层双归属消除 MLAG 共享控制面脑裂风险](assets/06-clos-topology/fig-06.svg)

### 4.2 四级物理故障域与共识集群（etcd / Raft）反亲和红线

SRE 编排服务时须将数据中心切分为四级物理故障域（系统级容灾对照见 [SRE-RunBook 第 03 篇](https://zyaochen.github.io/sre-runbook/03-failure-domains/)）：**单端口/光模块**（`25G`–`400G` 单链路，ECMP 无感吸收）→ **机架级（ToR / Rack）**（单柜 **`32`–`48` 台服务器**）→ **汇聚单元级（Pod）**（单 Pod **`512`–`2,048` 台节点** [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)）→ **带外与可用区级（OOB / AZ）**。

对依赖 **Raft / Paxos 多数派仲裁**的有状态组件（Kubernetes **etcd**、ZooKeeper、存储元数据集群），$`N`$ 副本集群至少需 $`Q = \lfloor N/2 \rfloor + 1`$ 个副本存活才能提交写入 [[13]](https://raft.github.io/raft.pdf)。最常见的 **`3` 副本**集群法定仲裁数为 **`2`（`2/3` 存活）**，最多容忍 **`1` 个副本**离线！若只配宿主机反亲和而漏配机架标签，使 **`2` 个 etcd 副本落在同一 ToR 机架内**，一次例行 ToR 重启就会瞬间打掉 `2/3` 副本，令上千节点的控制面当场只读瘫痪。因此核心共识组必须通过 LLDP 自动采集注入 `topology.kubernetes.io/rack` 与 `pod` 标签，用硬性反亲和（`DoNotSchedule`）确保同机架最多放 **`1` 个副本**，大型集群进一步跨 **`3` 个独立 Pod** 排布。

![共识副本必须跨故障域分散才能保住多数派仲裁](assets/06-clos-topology/fig-07.svg)

### 4.3 大规模织网的物理层真相：光模块高频失效与闪断治理

横向 Clos 的代价是光模块基数爆炸。Gill 等人（**SIGCOMM 2011**）对数十座数据中心全年故障统计表明：盒式 ToR 单机年失效率仅约 `5%`，但高冗余光链路频繁发生瞬态闪断（Link Flap），协议收敛缺陷下冗余仅将故障中位数流量损失压低约 `40%` [[8]](https://dl.acm.org/doi/10.1145/2018436.2018477)。在 `k = 64` 的三层 `1:1` Clos（`65,536` 主机口）中，三层跳线共计 `196,608` 条链路、插满 **`393,216` 只光模块**；即便年化失效率低至 `0.5%`，全年仍会发生 **`1,966` 起损坏（日均超 `5.3` 只）**！

比彻底断光（Hard Down）更凶险的是**灰故障与高频抖动**（详见 [NET-20](./20-gpu-fabric-sre.md)）：光纤端面微尘或弯曲半径过小使接收光功率跌至 `-10 dBm` 以下临界区，端口维持 `UP` 持续黑洞 `1/32` 的 ECMP 流量并制造间歇性 `rx_crc_errors`，将经过该链路的 TCP 吞吐砸垮 `90%`（见 [NET-03](./03-tcp-congestion.md)）；激光器老化每几秒 `UP/DOWN` 翻动则会引发全网 BGP 震荡。生产环境必须部署 **DOM 光功率巡检 + 纠错前误码率（Pre-FEC BER）预警 + 5 分钟闪断 ≥ 3 次自动隔离（Auto-Drain）**闭环 [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/) [[15]](https://dl.acm.org/doi/10.1145/3544216.3544265)。

## 第 5 章 · 带外管理网（OOB）与排水（Drain）运维闭环

Clos 数据面之上，保障极端故障可救回与日常变更零丢包的最后两道护栏，是**物理独立的带外管理网（OOB）**与**标准化 BGP 无损摘流（Drain）**。

### 5.1 带外管理网（OOB）隔离铁律：Meta 2021 远程锁死教训

OOB 承载服务器 BMC/IPMI、交换机 `mgmt` 管理口与机柜**串口终端服务器（Serial Console Server）**。**2021 年 10 月 4 日 Meta 全球断网 6 小时事故**（详见 [NET-13](./13-edge-ddos-outages.md)）暴露了带外耦合的致命后果 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)：骨干 BGP 误撤路由切断内部连通性后，工程师发现远程 OOB 控制台的寻址、DNS、鉴权乃至机房联网门禁全都依赖刚瘫痪的生产网，远程修复被彻底锁死，只能派人赴现场插串口线抢修 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。

合格 OOB 必须死守三条红线：① **转发面零借道**，独立 `1G` OOB 交换机经异构运营商专线或 4G/5G 应急通道直连堡垒机，严禁穿过业务 Spine-Leaf；② **鉴权与寻址零循环依赖**，堡垒机维护纯 IP 静态表，交换机与串口服务器配置 TACACS+ 超时 `3 秒` 自动回退本地应急账号；③ **供电异源**，OOB 交换机与串口服务器接双路 A/B PDU，绝不与业务 ToR 共用单路电源。

### 5.2 交换机无损热维护：RFC 8326 BGP Graceful Shutdown（`65535:0`）

直接在 `Spine #1` 上敲 `reboot` 或拔电，在上下游 `64` 台 Leaf 完成 BFD/BGP 收敛刷新硬件 ECMP 表前的 **`50 ms` 至数百毫秒窗口内**（未开 BFD 靠 `180 s` Hold Timer 更达分钟级），哈希到 `Spine #1` 的在途报文会整批黑洞丢弃 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。

遵循 **IETF RFC 8326** 执行「先降权排空、后停机维护（Make-Before-Break）」可彻底消除维护丢包 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)：

1. **余量预检**：例如 `4` 平面摘除 `Spine #1` 前，通过 OOB 核实其余 `3` 台 `Spine #2..4` 稳态负载均低于 **`75.0%`** 红线。
2. **通告 `GSHUT`（`65535:0`）**：在 `Spine #1` 开启优雅关闭（转发芯片照常转发在途包），向全体 `ToR Leaf` 发送携带公认团体属性 **`GRACEFUL_SHUTDOWN`（`65535:0`）** 的 `BGP UPDATE` [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。
3. **对端降权切流**：全体 `ToR Leaf` 入向 `route-map` 匹配 `65535:0` 后将该路径 **`LOCAL_PREF` 降为 `0`** [[12]](https://datatracker.ietf.org/doc/html/rfc8326) [[17]](https://docs.frrouting.org/en/latest/bgp.html)，ECMP 平滑切向 `Spine #2..4`（`LOCAL_PREF = 100`），全程零丢包（IS-IS 网络等价机制为置位 Overload Bit）。
4. **速率归零后重启**：确认 `Spine #1` 各业务端口速率降至控制面保活底噪后安全升级重启。
5. **5 分钟烤机回切**：重启后保持 `GSHUT` 持久化隔离，经 **IEEE 802.1AB LLDP** [[16]](https://standards.ieee.org/ieee/802.1AB/6047/) 核对连线、确认光功率达标且连续 **`5` 分钟**零 CRC/FEC 误码后，再撤销 `GSHUT` 恢复引流。

![交换机维护先通告 GSHUT 排空流量再执行重启](assets/06-clos-topology/fig-08.svg)

SONiC / FRR 交换机标准配置如下 [[17]](https://docs.frrouting.org/en/latest/bgp.html)：

```text
! 1. 全体对端预先识别标准 GSHUT 团体 65535:0 并降权至 0
bgp community-list standard GSHUT seq 5 permit graceful-shutdown
route-map FROM_FABRIC permit 10
 match community GSHUT
 set local-preference 0
route-map FROM_FABRIC permit 20

! 2. 待维护 Spine #1 排空摘流（写入启动配置防重启抢吸流量）
Spine-01(config)# bgp graceful-shutdown
Spine-01(config)# do write memory

! 3. 升级后观察 5 分钟零误码，恢复 ECMP 承载
Spine-01(config)# no bgp graceful-shutdown
Spine-01(config)# do write memory
```

### 5.3 生产故障复盘：拓扑耦合与野蛮变更

#### 案例一：双 ToR MLAG 升级触发 Peer-Link 死锁，双杀同柜 2 个 etcd 副本

- **现象**：某可用区凌晨升级第 `07` 机柜双 ToR（运行二层 MLAG）。副机 `ToR-07B` 重连 Peer-Link 瞬间，主机 `ToR-07A` 同步停止转发，Kubernetes API Server 报 `etcdserver: request timed out`，控制面中断 `18 分钟`。
- **定位**：串口日志显示新旧版本私有 MLAG 同步进程存在 MAC 校验和兼容缺陷，`ToR-07B` 回连触发 `ToR-07A` 崩溃自锁，整柜 `40` 台主机断网。而 `3` 节点 etcd 仅配主机名反亲和，`etcd-0` 与 `etcd-2` 同处第 `07` 机柜，`3` 副本瞬间失联 `2` 个，跌破 `2/3` 仲裁线。
- **处置**：串口断开 Peer-Link 强制单台 `ToR-07A` 恢复转发；随后采集 `lldpctl` 机柜标签对共识组件设硬反亲和，并在新集群以纯三层 BGP to the Host 替代 MLAG。

#### 案例二：越过 `75.0%` 余量红线且跳过 `GSHUT` 冷重启 Spine 引发雪崩

- **现象**：某 `4` 平面 Spine 推荐集群晚高峰前，`Spine #1` 报风扇故障。值班人员未查负载、未发 `GSHUT` 冷重启，随后 `25 分钟` 跨柜 RPC 超时率飙至 `14.6%`，P99 破 `800 ms`。
- **定位**：① 未发 `65535:0` 直接断电致 BFD 收敛前约 `150 ms` 黑洞丢包；② 集群扩容后 `4` 台 Spine 稳态已达 **`78.5%`**（越过 `75.0%` 红线），`Spine #1` 离线期间剩余 `3` 台顶到 **`104.7%`** 持续尾丢包。
- **处置**：将 `4` 平面稳态 `63%` 设为冻结维护并触发扩容门禁，在变更平台把 `bgp graceful-shutdown` + 速率归零设为重启强阻塞步骤。

## 第 6 章 · Runbook：Clos 机房容量评估、故障域审计与交换机无损摘流清单

在新建机房验收、容量摸底或交换机变更窗口开启前，沿四条审计分支逐项核验 `12` 条量化门禁：

![Clos 机房变更与验收按四条分支逐层守住护栏](assets/06-clos-topology/fig-09.svg)

- [ ] **1. 校验物理连线对称性与 LLDP 邻居矩阵**：在全体 Leaf（或宿主机）执行 `lldpctl -f json`（SONiC 执行 `show lldp table`）比对布线表。**判据**：每台 ToR Leaf 上联必须一对一均匀连齐全部目标 Spine，严禁双线重连同台 Spine 或跨 Pod 串线。
- [ ] **2. 巡检光模块光功率（DOM）与误码计数清零**：执行 `ethtool -m eth0` 与间隔 `5` 秒两次 `ethtool -S eth0 | grep -E 'crc|fcs|symbol|fec'`。**判据**：`Rx power` 处于标称窗口且留有 `≥ 3 dB` 余量；`rx_crc_errors` 与不可纠 FEC 增量必须为 **`0`**。
- [ ] **3. 复核交换机基数与两层/三层无阻塞规模**：按有效端口基数 $`k`$（含 `400G → 4×100G` Breakout 拆口）执行 `python3 tools/arith.py clos <k>`。**判据**：规划主机总口数不超过两层 $`k^2/2`$（`k=64` 为 `2,048`）或三层 $`k^3/4`$（`k=64` 为 `65,536`）。
- [ ] **4. 按负载类型审计 ToR 与 Pod 边界收敛比**：核算 $`\sum BW_{\text{downlink}} : \sum BW_{\text{uplink}}`$。**判据**：RDMA/RoCEv2 AI 训练与分布式块存储严格满足 **`1:1`**；通用在线微服务控制在 **`≤ 3:1`**，严禁混布同步集合通信作业。
- [ ] **5. 核算多平面 Spine 单故障降级稳态水位**：执行 `python3 tools/arith.py headroom <M>` 核对近 `7 天` 晚高峰 p99 利用率。**判据**：`4` 平面稳态严禁超 **`75.0%`**（扩容警戒线 `≤ 63%`），`8` 平面不超 **`87.5%`**，`16` 平面不超 **`93.8%`**；越线前冻结非紧急摘流维护。
- [ ] **6. 审计双归属接入模式与规避高危 MLAG**：执行 `ip -d link show`、查 `/proc/net/bonding/bond0` 或 `vtysh -c "show bgp summary"`。**判据**：新建集群优先纯三层双归属（BGP to the Host）或单 ToR 跨柜容错；存量 `802.3ad` MLAG 确认哈希策略为 `layer3+4` 且严禁高峰期跨版本升级。
- [ ] **7. 审计共识集群（etcd / Raft）跨故障域反亲和**：核对 `3` 或 `5` 副本组件所在节点的 `topology.kubernetes.io/rack` 与 `pod` 标签（`kubectl get pods -o wide`）。**判据**：同一 ToR 机架（或 MLAG 对）最多承载 **`1` 个**同组副本，确保单柜掉电仍保有 **`≥ 2/3`** 存活仲裁。
- [ ] **8. 验证带外管理网（OOB）独立性与应急鉴权**：模拟阻断生产上联与内部 DNS/TACACS+，从应急堡垒机直连串口与 BMC。**判据**：OOB 零业务 Spine-Leaf 依赖、具备双路供电，且远端鉴权不可达时 `3 秒` 内回退本地账号登录成功。
- [ ] **9. 预埋全网 RFC 8326 `GSHUT`（`65535:0`）降权策略**：执行 `vtysh -c "show route-map"` 核查入向策略。**判据**：全体 BGP 邻居入向均识别团体 `65535:0` 并自动将 `LOCAL_PREF` 置为 **`0`**。
- [ ] **10. 变更前执行 `bgp graceful-shutdown` 排空并持久化**：在待维护交换机下发 `bgp graceful-shutdown` 并保存配置。**判据**：上下游 `vtysh -c "show ip bgp <prefix>"` 确认经该设备的路径 `LocPrf` 已降为 `0` 且退出最优 ECMP 集合。
- [ ] **11. 确认业务端口速率归零后再重启或拔插**：连续采样 `15 秒` 待维护设备各端口 `rx_bps / tx_bps` 与 `pps`。**判据**：确认所有业务口回落至控制面底噪（`< 1 Mbps`）后方可升级重启或拔插光模块。
- [ ] **12. 回切引流前执行 5 分钟无误码烤机门禁**：设备重启上线后维持 `GSHUT` 隔离连续观察 **`5` 分钟**。**判据**：确认 `lldpctl` 邻居对称、光功率达标、CRC/FEC 误码增量为 **`0`**、BGP 会话无翻动后，再执行 `no bgp graceful-shutdown` 恢复承载。

## 延伸阅读

- 📎 [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：二层缺少 TTL 引发环路风暴的成因及广播域终结于 ToR 的必要性。
- 📎 [NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)：Clos 织网上的 ASN 编号、BGP Unnumbered、防多层 ECMP 哈希极化与百毫秒 BFD 收敛。
- 📎 [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：`2:1`/`3:1` 收敛比与扇入微突发下的浅缓冲排队及 ECN 水位控制。
- 📎 [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：Meta 2021-10-04 骨干撤路与带外锁死事故完整复盘及变更护栏。
- 📎 [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：万卡 GPU 训练如何将通用 Clos 演进为轨道优化（Rail-Optimized）`1:1` 无损织网。
- 📎 [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：Clos 端口算术与多平面降级余量公式汇总及 `tools/arith.py` 复算说明。
- 📎 [SRE-RunBook 第 03 篇：故障域隔离与爆炸半径控制](https://zyaochen.github.io/sre-runbook/03-failure-domains/)：从机架、Pod 到可用区的全栈故障域切分与共识副本防雪崩设计。

## 参考文献

[1] Charles Clos. A Study of Non-Blocking Switching Networks (Bell System Technical Journal, Vol. 32, No. 2, 1953) [https://ieeexplore.ieee.org/document/6770468](https://ieeexplore.ieee.org/document/6770468)

[2] Mohammad Al-Fares, Alexander Loukissas & Amin Vahdat. A Scalable, Commodity Data Center Network Architecture (ACM SIGCOMM, 2008) [https://dl.acm.org/doi/10.1145/1402958.1402967](https://dl.acm.org/doi/10.1145/1402958.1402967)

[3] Albert Greenberg, James R. Hamilton, Navendu Jain, Srikanth Kandula, Changhoon Kim, Parantap Lahiri, David A. Maltz, Parveen Patel & Sudipta Sengupta. VL2: A Scalable and Flexible Data Center Network (ACM SIGCOMM, 2009) [https://dl.acm.org/doi/10.1145/1592568.1592576](https://dl.acm.org/doi/10.1145/1592568.1592576)

[4] Arjun Singh, Joon Ong, Amit Agarwal, Glen Anderson, Ashby Armistead et al. Jupiter Rising: A Decade of Clos Topologies and Centralized Control in Google's Datacenter Network (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787508](https://dl.acm.org/doi/10.1145/2785956.2787508)

[5] Alexey Andreyev. Introducing Data Center Fabric, the Next-Generation Facebook Data Center Network (Meta Engineering Blog, 2014) [https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)

[6] Alexey Andreyev, Xu Wang, Alex Eckert & Petr Lapukhov. Reinventing Facebook's Data Center Network (F16) (Meta Engineering Blog, 2019) [https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)

[7] Petr Lapukhov, Ariff Premji & Jon Mitchell. Use of BGP for Routing in Large-Scale Data Centers. IETF RFC 7938 (2016) [https://datatracker.ietf.org/doc/html/rfc7938](https://datatracker.ietf.org/doc/html/rfc7938)

[8] Phillipa Gill, Navendu Jain & Nachiket Nagappan. Understanding Network Failures in Data Centers: Measurement, Analysis, and Implications (ACM SIGCOMM, 2011) [https://dl.acm.org/doi/10.1145/2018436.2018477](https://dl.acm.org/doi/10.1145/2018436.2018477)

[9] Arjun Roy, Hongyi Zeng, Jasmeet Bagga, George Porter & Alex C. Snoeren. Inside the Social Network's (Datacenter) Network (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787472](https://dl.acm.org/doi/10.1145/2785956.2787472)

[10] IEEE. IEEE Standard for Local and Metropolitan Area Networks: Media Access Control (MAC) Bridges (Spanning Tree Protocol). IEEE 802.1D-2004 (2004) [https://standards.ieee.org/ieee/802.1D/3305/](https://standards.ieee.org/ieee/802.1D/3305/)

[11] IEEE. IEEE Standard for Local and Metropolitan Area Networks — Link Aggregation (LACP, formerly IEEE 802.3ad). IEEE 802.1AX-2020 (2020) [https://standards.ieee.org/ieee/802.1AX/7188/](https://standards.ieee.org/ieee/802.1AX/7188/)

[12] Bruno Decraene, Pierre Francois, Cristel Pelsser, Zubair Ahmad, Alejandro Elizondo Armengol & Thomas Takeda. Graceful BGP Session Shutdown. IETF RFC 8326 (2018) [https://datatracker.ietf.org/doc/html/rfc8326](https://datatracker.ietf.org/doc/html/rfc8326)

[13] Diego Ongaro & John Ousterhout. In Search of an Understandable Consensus Algorithm (Extended Version) (USENIX ATC, 2014) [https://raft.github.io/raft.pdf](https://raft.github.io/raft.pdf)

[14] Santosh Janardhan. More Details About the October 4 Outage (Meta Engineering Blog, 2021) [https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

[15] Leon Poutievski, Omid Mashayekhi, Joon Ong, Arjun Singh et al. Jupiter Evolving: Transforming Google's Datacenter Network via Optical Circuit Switches and Software-Defined Networking (ACM SIGCOMM, 2022) [https://dl.acm.org/doi/10.1145/3544216.3544265](https://dl.acm.org/doi/10.1145/3544216.3544265)

[16] IEEE. IEEE Standard for Local and Metropolitan Area Networks — Station and Media Access Control Connectivity Discovery (LLDP). IEEE 802.1AB-2016 (2016) [https://standards.ieee.org/ieee/802.1AB/6047/](https://standards.ieee.org/ieee/802.1AB/6047/)

[17] FRRouting Project. FRRouting BGP User Guide — Graceful Shutdown & Data Center BGP (2025) [https://docs.frrouting.org/en/latest/bgp.html](https://docs.frrouting.org/en/latest/bgp.html)

[18] Dinesh G. Dutt. BGP in the Data Center (O'Reilly Media, 2017) [https://www.oreilly.com/library/view/bgp-in-the/9781491983416/](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)

---

上一篇：[NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md) · [目录](./README.md) · 下一篇：[NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)

