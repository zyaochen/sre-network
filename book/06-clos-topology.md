# NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域

> 机房跨机架流量占比升到八成以上后，依赖生成树阻塞 `50%` 上联、靠框式核心层层收敛（`8:1` 至 `20:1`）的传统三层树成为延迟与单点故障放大器。现代数据中心改用固定端口商用交换芯片搭建折叠 Clos 横向多平面网络：用 $`k^2/2`$ 与 $`k^3/4`$ 算准无阻塞规模，用 $`(M-1)/M`$ 控制单平面宕机不拥塞的稳态水位，再把二层广播域封在机架顶置交换机（ToR）之内。
>
> 本篇从东西向流量特征出发，推导 Clos 端口算术、收敛比与多平面降级余量、机架与 Pod 故障域边界，以及带外管理网（OOB）与 BGP `GSHUT` 无损摘流流程，不展开机房内部 eBGP 会话参数与 Overlay 封装协议细节。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **东西向流量远超南北向（实测跨机架流量占八成以上）是传统三层树退场的根本原因**。分布式服务协同、多副本存储复制与集合通信推高了跨机架交互：Meta 2014 报告指出机器间流量比出入公网流量高出数个数量级 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)，Roy 等人实测跨机架流量达 `87.1%` [[9]](https://dl.acm.org/doi/10.1145/2785956.2787472)，Google Jupiter 亦以全楼无差别截面带宽为核心目标 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)。传统树形拓扑靠生成树（STP）阻塞 `50%` 上联防环，在汇聚与核心层叠加 `8:1` 至 `20:1` 收敛 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)，跨区流量容易排队丢包，双框核心控制面故障还会波及全机房。
- **端口基数 $`k`$ 的商用交换芯片按幂律放大无阻塞规模：两层 $`k^2/2`$、三层 $`k^3/4`$**。按 Charles Clos（1953）多级无阻塞交换定理 [[1]](https://ieeexplore.ieee.org/document/6770468)，`64` 口交换机在 `1:1` 配比下（`32` 下联 + `32` 上联），两层 Leaf-Spine 可接 `2,048` 端口，三层 Pod + Super-Spine 可接 `65,536` 个无阻塞端口 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)。将 `32×400G` 经 `4×100G` Breakout 拆为有效基数 $`k = 128`$ 后，三层规模升至 `524,288` 个 `100G` 口。
- **收敛比用光模块成本置换突发尾延迟；多平面 Spine 预留 $`1/M`$ 降级余量以承接单平面故障**。通用无状态计算常采用 `2:1`–`3:1` 收敛比省去过半上联光模块，分布式存储与 AI 训练多采用 `1:1`；Meta F4 即支持从收敛状态平滑扩容至 `2:1` 直至 `1:1` 无阻塞 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。$`M`$ 个并行 Spine 平面单台退出损失 $`1/M`$ 截面带宽，因此 `4` 平面稳态峰值不超过 `75.0%`（`8` 平面 `87.5%`、`16` 平面 `93.8%`），优于双框核心 `50.0%` 的单机降级上限。
- **机架（Rack/ToR）是物理故障域边界，应规避 MLAG 控制面耦合并强制共识副本跨域反亲和**。双 ToR MLAG 通过私有 Peer-Link 同步状态，升级缺陷或脑裂可能导致整柜断网 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。大规模机房宜选「单 ToR + 应用跨柜容错」或零耦合「纯三层双归属（BGP to the Host）」，并强制 `3` 副本 etcd/Raft 分散在 `3` 个独立机架或 Pod 以保住 `2/3` 多数派仲裁 [[13]](https://raft.github.io/raft.pdf)。
- **带外管理网（OOB）须物理独立于业务网，交换机维护前先发 RFC 8326 `GSHUT`（`65535:0`）排空流量**。OOB 交换机、串口服务器与 BMC 需配备独立链路、双路供电与本地应急鉴权，防止主网中断锁死恢复通道 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。重启 Leaf/Spine 前先通告 `65535:0` 让上下游将 `LOCAL_PREF` 降为 `0` 切走 ECMP 流量，待端口速率归零再重启，避免维护期丢包 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。

本文按四个网络运维维度剖析数据中心拓扑。连通与寻址厘清二层广播域终结于 ToR、上联全三层 ECMP 的边界；容量与排队用公式核算 Clos 端口规模、`1:1` 至 `3:1` 收敛比与多平面余量；故障域与收敛量化光模块、机架、Pod 与 MLAG 四级故障范围及共识反亲和准则；可观测与防护建立 LLDP 连线核验、光衰与误码巡检、OOB 独立审计与 `GSHUT` 摘流门禁。

![三级折叠 Clos 用横向多平面取代框式单点核心](assets/06-clos-topology/fig-01.svg)

| 章节 | 回答的架构与运维问题 | 核心拓扑机制与算术 | 首选核查工具与标准 |
|---|---|---|---|
| 第 1 章 · 三层树的局限 | 为何东西向占优后，STP + 双框核心频发拥塞与全局停摆？ | 发卡弯路径、STP `50%` 阻塞、`20:1` 收敛 | IEEE 802.1D、流量矩阵 |
| 第 2 章 · Clos 端口算术 | `32` 或 `64` 口盒式交换机怎样无阻塞拼出数万节点集群？ | 折叠 Clos、$`k^2/2`$、$`k^3/4`$、`4×100G` 拆口 | `tools/arith.py clos` |
| 第 3 章 · 收敛比与降级余量 | 何时选 `1:1` 或 `3:1`？`4` 台 Spine 稳态最多跑到多少？ | 收敛比、截面带宽、$`(M-1)/M`$ 余量 | `tools/arith.py headroom` |
| 第 4 章 · 故障域与双归属 | 单上联、MLAG 与三层 BGP 主机怎么选？`3` 副本怎么摆？ | MLAG Peer-Link、BGP 主机、反亲和排布 | RFC 7938、IEEE 802.3ad |
| 第 5–6 章 · OOB、摘流与 Runbook | 怎样防带外锁死？升级 Spine 如何做到业务零丢包？ | 独立 OOB、RFC 8326 `65535:0`、`12` 项门禁 | `lldpctl`、`vtysh`、`ethtool -m` |

## 第 1 章 · 东西向流量成为主导后传统三层树（Core-Aggregation-Access）的局限

单体应用时代，企业机房普遍采用核心层（Core）、汇聚层（Aggregation）与接入层（Access）三层树形拓扑。彼时约 `80%` 流量发生在公网客户端与单台服务器之间（南北向），服务器间横向交互不足 `20%`。进入云原生、分布式存储与 AI 训练时代后，流量比例倒置，传统三层树的设计假设不再适用 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)。

### 1.1 流量流向反转：从南北向 80/20 到跨机架流量八成以上

现代机房内，一次公网 `2 KiB` 请求会在后台触发密集的横向数据交换（东西向，East-West）：

1. **微服务调用扇出**：入口网关剥离 TLS（见 [NET-04](./04-udp-quic-dns-tls.md)）后，单次请求往往扇出调用数十个鉴权、召回、排序与缓存实例，机器间流量比出入公网流量高出数个数量级 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。
2. **分布式存储多副本同步与重构**：写入数据块通常需同步复制至跨机架的另外 `2` 个副本；节点离线触发后台重平衡时，数十个机架间会拉起高吞吐并发恢复流。
3. **大数据 Shuffle 与 AI 集合通信**：Spark 全量混洗与 GPU 训练的 AllReduce 梯度同步（见 [NET-18](./18-ai-collective-traffic.md)）近 `100%` 消耗在计算节点之间。

Roy 等人（SIGCOMM 2015）对 Facebook 生产机房的实测表明，仅 `12.9%` 流量留在同机架内，跨机架流量合计 `87.1%`：其中同集群跨机架占 `57.5%`、同机房跨集群占 `11.9%`、跨机房占 `17.7%` [[9]](https://dl.acm.org/doi/10.1145/2785956.2787472)。论文同时指出流量既非严格机架局部、也非均匀全互联，局部性因业务类型而异，推翻了早期「大部分流量留在同柜内」的假设。Google *Jupiter Rising*（SIGCOMM 2015）与 Meta F4/F16 报告同样指出，任意节点间的无差别截面带宽（Any-to-Any Bisection Bandwidth）已成为算力交付的首要瓶颈 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 1.2 二层生成树（STP）阻塞一半上联与大二层广播泛洪

早期机房为支持虚拟机跨柜迁移不换 IP，常把二层 VLAN 从接入层拉通至汇聚层，形成覆盖上千台主机的大二层域。由于以太网二层帧缺少 TTL 字段（见 [NET-01](./01-l2-l3-mtu.md)），接入交换机双上联至两台汇聚交换机形成的物理环路需靠 IEEE 802.1D 生成树协议（STP / RSTP）破环，将一半冗余上联置为 `Blocking`（阻塞）态 [[10]](https://standards.ieee.org/ieee/802.1D/3387/)：

- **冗余带宽减半**：插满双上联光模块与跳线，平时却有 `50%` 上联处于阻塞闲置态。主上联断开、备口切换为转发态触发拓扑变更（STP TCN / RSTP TC）刷新 MAC 表时，还会引发全网未知单播泛洪毛刺 [[10]](https://standards.ieee.org/ieee/802.1D/3387/)。
- **广播风暴全域扩散**：ARP/DHCP 广播或异常网卡发包会被无差别复制至域内所有机架。一旦单向链路故障导致 BPDU 丢失、阻塞口误转发，几秒内的二层环路就会把双汇聚控制面 CPU 打满 `100%`。
- **子网绑定物理位置**：即便把网关下沉到汇聚组，VLAN 子网仍绑定在固定机架群上，空闲机器因跨区带宽不足与 IP 割裂无法借调，形成算力孤岛 [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)。

### 1.3 8:1 到 20:1 收敛漏斗与框式双核心故障范围

传统三层树的关键缺陷是层层带宽收敛与纵向框式核心（Chassis Switch）单点耦合 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)。假设源机架接入交换机下联 `40` 台 `10G` 主机（满载 `400 Gbps`），有效上联 `50 Gbps` 进汇聚层，首站即产生 `8:1` 收敛；汇聚层汇总数千台主机后再经有限高速口上联至顶端两台框式核心，跨汇聚区收敛比往往恶化至 `20:1` 甚至更高。Al-Fares 等人指出典型树形设计为 `2.5:1` 至 `8:1` [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)；VL2 实测传统树形 ToR 上联为 `5:1` 至 `20:1`，经由最高核心层可达 `80:1` 至 `240:1` [[3]](https://dl.acm.org/doi/10.1145/1592568.1592576)。

![传统三层树在东西向发卡弯路径上层层收敛丢包](assets/06-clos-topology/fig-02.svg)

跨汇聚区的东西向报文必须走完「源接入 → 源汇聚（`8:1`）→ 框式核心（`20:1`）→ 目的汇聚 → 目的接入」发卡弯路径。全机房对半切开的截面带宽仅占主机总接入带宽的 `5%`，一次存储重构就可能塞满核心下行队列，使在线业务 P99 RTT 上升数十倍（见 [NET-03](./03-tcp-congestion.md)）。同时全网依赖 `2` 台大型框式核心：单台升级或背板故障即损失 `50.0%` 核心容量；若两台核心启用私有集群虚拟化（VSS / IRF）合并控制面，主控软件死锁或心跳脑裂则可能波及整个机房的跨区转发。

## 第 2 章 · Clos 网络与两层 Leaf-Spine 的端口算术

突破框式核心瓶颈的主流做法，是用大批量固定端口、单芯片商用盒式交换机（Merchant Silicon Switch）横向搭建无阻塞交换网络。其数学基础源自贝尔实验室 Charles Clos 在 1953 年提出的无阻塞多级交换理论 [[1]](https://ieeexplore.ieee.org/document/6770468)。

### 2.1 Charles Clos（1953）定理与折叠胖树映射

Clos 研究了如何用小端口开关分输入级、中间级、输出级级联替代巨型单级开关：设输入级每台开关接 $`n`$ 个输入，中间级设 $`m`$ 台开关且与输入/输出级每台开关各连 `1` 条链路。当 $`m \ge 2n - 1`$ 时电路呼叫严格无阻塞；当 `m ≥ n`（对称配比取 $`m = n`$）时满足可重排无阻塞，总输入容量精确等于中间级转发总容量 [[1]](https://ieeexplore.ieee.org/document/6770468)。在分组交换以太网中，借助三层 ECMP（见 [NET-02](./02-ip-routing-ecmp.md)）按五元组哈希将众多并发流均摊到 $`m = n`$ 台中间级交换机上，即可在统计意义上逼近全线速无阻塞转发 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)。

Al-Fares 等人在 SIGCOMM 2008 Fat-Tree 论文中利用以太网跳线的全双工特性，将三级单向 Clos 沿中间级对折（Folded Clos）[[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)：输入级与输出级合并为机架顶置接入交换机 Leaf（ToR），中间级展开为横向并行的脊交换机 Spine，仅凭 `32`、`48`、`64`、`128` 口商用单芯片盒式设备便取代了天价框式核心 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 2.2 折叠两层 Leaf-Spine 的无阻塞端口算术（$`k^2/2`$）

设同构盒式交换机的等速全双工端口基数（Radix）为偶数 $`k`$，在 `1:1` 无阻塞约束下推导两层 Leaf-Spine 的最大规模 [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967)：

1. **Leaf 端口对半切分**：每台 Leaf 用 $`k/2`$ 个下联口接本柜服务器，$`k/2`$ 个上联口一对一连向不同 Spine（全部跑三层点对点路由，零端口阻塞）。
2. **Spine 与 Leaf 台数上限**：Leaf 有 $`k/2`$ 个上联口，故最多部署 $`N_{\text{spine}} = k/2`$ 台 Spine；每台 Spine 有 $`k`$ 个端口各连一台 Leaf，故全网最多挂载 $`N_{\text{leaf}} = k`$ 台 Leaf。
3. **两层无阻塞主机端口总数**：$`k`$ 台 Leaf 各出 $`k/2`$ 个主机口，总规模为：

$$N_{\text{host, 2-tier}} = N_{\text{leaf}} \times \frac{k}{2} = \frac{k^2}{2}$$

全网共需交换机 $`\frac{3}{2}k`$ 台。任意跨柜通信（如 `Leaf #1` 到 `Leaf #63` 或 `Leaf #64`）均严格只经 1 台 Spine（`32` 路 ECMP 选 1，固定 2 跳跨交换机延迟），完全等距。代入主流 `k = 64` 口交换机（`64×100G` 或 `64×400G`）：`64` 台 Leaf（`32` 下联 + `32` 上联）配 `32` 台 Spine（`Spine #1`..`#32`），共 `96` 台盒式交换机无阻塞交付 `2,048` 个主机端口；若取 `k = 32`（`32×400G`），则交付 `512` 个无阻塞端口。

![k 口商用交换机折叠为两层全活 ECMP 无阻塞矩阵](assets/06-clos-topology/fig-03.svg)

### 2.3 三层 Pod / Super-Spine 扩展算术（$`k^3/4`$）与 Breakout 拆口

当单集群超过 `2,048` 台节点时，将两层单元封装为模块化 Pod，上方再加一层 Super-Spine 构成三层折叠 Clos [[2]](https://dl.acm.org/doi/10.1145/1402958.1402967) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)：

1. **单 Pod 容量**：每个 Pod 含 $`k/2`$ 台 ToR Leaf 与 $`k/2`$ 台 Pod Spine；每台 Leaf 下联 $`k/2`$ 台主机、上联连满本 Pod 的 $`k/2`$ 台 Pod Spine，单 Pod 容纳 $`k^2/4`$ 个主机口。
2. **跨 Pod 互联**：每台 Pod Spine 剩余 $`k/2`$ 个上联口朝上连向 Super-Spine，每个 Pod 共伸出 $`k^2/4`$ 条上联，对应部署 $`N_{\text{super-spine}} = k^2/4`$ 台 Super-Spine；每台 Super-Spine 的 $`k`$ 个口各连 `1` 个 Pod，全网最多平铺 $`N_{\text{pod}} = k`$ 个 Pod。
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

立方律解释了一分四拆口线缆（Breakout Cable，如 `400G → 4×100G`）的价值 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。单芯片 `12.8 Tbps` 交换机按原生 `32×400G`（$`k = 32`$）组网时，两层仅接 `512` 口、三层仅 `8,192` 口；若用并行光模块或分支线缆把每个 `400G` 口拆成 `4×100G`，有效基数翻 `4` 倍至 `k = 128`，仅靠两层 Leaf-Spine 即可无阻塞接入 `8,192` 台 `100G` 主机，省去整层 Super-Spine 与两跳光模块，铺满三层更高达 `524,288` 口。等带宽降速的高基数配置具有同等效果：Google Jupiter 早期将 `16×40G` 芯片按 `4×10G` 模式提高端口基数 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)；Meta F16 在同一颗 `12.8 Tbps` Broadcom TH3 芯片上舍弃 `32×400G`，借助接口板反向变速箱（Reverse Gearbox）直接引出 `128×100G` 原生端口（Minipack），以高基数压低层级并沿用成熟 `100G` 光模块 [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。

![交换芯片端口基数 k 按立方律放大三层 Clos 规模](assets/06-clos-topology/fig-04.svg)

## 第 3 章 · 收敛比（Oversubscription Ratio）与多平面降级余量

算清 `1:1` 无阻塞上限后，工程落地需在资本开支（CAPEX）与突发尾延迟之间权衡。在高速 Clos 网络中，光模块与主干光纤往往构成主要建设成本 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)；但若收敛比过高，或 `4` 台 Spine 日常越过 `75.0%` 水位，微突发或单台维护重启就会触发大面积丢包。

### 3.1 ToR 与 Pod 边界收敛比：1:1、2:1 与 3:1 的负载分界

任一交换层的收敛比（Oversubscription Ratio）定义为下联总接入带宽与上联总转发带宽之比：

$$R_{\text{os}} = \frac{\sum BW_{\text{downlink}}}{\sum BW_{\text{uplink}}}$$

若 ToR 层收敛比为 $`R_{\text{tor}}`$、Pod 边界收敛比为 $`R_{\text{pod}}`$，跨 Pod 最坏收敛比为 $`R_{\text{tor}} \times R_{\text{pod}}`$。以典型 `1U` ToR Leaf（下联 `48` 台 `25 Gbps` 主机，满载注入 $`48 \times 25\text{ Gbps} = \mathbf{1,200\text{ Gbps}}`$）对比三种 `100 Gbps` 上联配比：

1. **`1:1` 无收敛**：配 `12` 个 `100 Gbps` 上联口（共 `1,200 Gbps`）。`48` 台主机同时线速外发也不受带宽收敛限制（ECMP 哈希极化见 [NET-07](./07-dc-bgp-bfd.md)）。适用于分布式块存储（Ceph / NVMe-oF 复制网）、RDMA/RoCEv2 无损计算网与 AI 训练（见 [NET-19](./19-rdma-rocev2-pfc.md)），同步屏障下全体节点同毫秒打满网卡，高于 `1:1` 就会直接转为缓冲溢出与训练停等。
2. **`2:1` 轻度收敛**：配 `6` 个 `100 Gbps` 上联口（共 `600 Gbps`），上联光模块、主干光纤与 Spine 端口节省 `50%`，允许整柜均速跑 `12.5 Gbps` 或 `24` 台满速并发。适用于高吞吐在线微服务与混合容器池 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。
3. **`3:1` 经济收敛**：配 `4` 个 `100 Gbps` 上联口（共 `400 Gbps`），上联硬件开销较 `1:1` 降低 `66.7%`。但在多对一扇入（Incast）或镜像批量拉取窗口内，下联 `1,200 Gbps` 涌向 `400 Gbps` 出口会产生每秒 `800 Gbps`（每毫秒 `100 MB`）的队列积压，极易溢出商用浅缓冲芯片（`32 MiB`–`132 MiB` 共享缓冲，见 [NET-09](./09-microburst-kernel-bypass.md)）并抬高 P99 尾延迟。适用于主机网卡均值利用率低于 `10%` 的无状态业务与通用虚拟机池。

三层 Pod 架构常实施分层收敛：Pod 内短距链路尽量保持低收敛或 `1:1`，Pod Spine 与上层 Spine / Super-Spine 边界则可按业务负载分阶段从高收敛平滑扩容至 `2:1` 或 `1:1` [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。

### 3.2 多平面 Spine 优雅降级余量：为什么 4 平面稳态不超过 75.0%

Clos 将纵向核心拆散为 $`M`$ 个物理独立、零控制面耦合的横向转发平面（Spine Planes） [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/) [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。当其中 `1` 台 Spine 掉电损坏或例行维护摘流时，全网截面带宽损失 $`1/M`$；存活的 `M - 1` 台 Spine 需无拥塞承接全量业务。因此故障前 Spine 层的最高允许稳态利用率 $`U_{\max}`$ 为：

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

- **双框核心（$`M = 2`$）**：单台故障会立刻损失 `50.0%` 容量。若日常负载达到 `55%`，单台离线后存活核心负载将升至 `110%` 并持续丢包，日常稳态只能限制在 `50.0%` 以下。
- **`4` 平面 Spine（$`M = 4`$）**：单台 Spine 退出仅损失 `25.0%` 容量，剩余 `3` 台承接流量，最高稳态水位升至 `75.0%`。`75.0%` 是 `4` 平面机房的容量上限（扣除微突发后日常告警线常设在 `60%`–`65%`），越线即丧失热摘流单台 Spine 维护的余量。
- **`8` 与 `16` 平面 Spine（$`M = 8, 16`$）**：单平面退出分别仅损 `12.5%` 与 `6.25%` 容量，稳态上限升至 `87.5%` 与 `93.8%`（精确值 `93.75%`），平面越细，单点故障影响越小。

![四平面 Spine 允许 75.0% 稳态负载下容忍单台宕机](assets/06-clos-topology/fig-05.svg)

### 3.3 工业界多平面实例：从 Meta F4 / F16 到 Google Jupiter

- **Meta F4 到 F16**：2014 年第一代 F4 每个 Pod 配 `4` 台汇聚交换机连入 `4` 个 `40 Gbps` Spine 平面 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。2019 年第二代 F16 改用自研单芯片 `12.8 Tbps`（`128×100G`）Minipack 模块化交换机（配 `8` 块可插拔 PIM 接口板），将每个 Pod 拆细为 `16` 台汇聚交换机对应 `16` 个独立 `100G` Spine 平面，整楼截面带宽翻 `4` 倍，单平面停机维护仅影响 `6.25%` 容量 [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)。
- **Google Jupiter**：第五代 Jupiter 用商用交换芯片拼出最大 `1.3 Pbps` 截面带宽，支撑数据中心内数万端口级别的 `10G`/`40G` 服务器互通 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508)。2022 年 *Jupiter Evolving* 引入光路交换机（OCS）动态互连聚合块，削减 `41%` 功耗与 `30%` 资本开支 [[15]](https://dl.acm.org/doi/10.1145/3544216.3544265)。

## 第 4 章 · 机架（Rack/ToR）与 Pod 故障域：MLAG 双上联与纯三层双归属的取舍

Spine-Leaf 之间采用全三层路由已成共识，但在宿主机接入机架顶置交换机（ToR）这最后一跳上，架构取舍直接决定了机柜故障范围与升级风险。

### 4.1 宿主机接入 ToR 的三种形态：为什么 MLAG 易引发整柜双机故障

围绕单机是否容忍单台 ToR 故障，主流机房存在三种接入形态 [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)：

1. **方案 ① 单 ToR 单上联**：每柜仅设 `1` 台 ToR，柜内 `32`–`48` 台主机各用 `1` 口直连 ToR，二层终结于柜顶 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。ToR 故障会让整柜离线，但机柜本身共享供电支路（PDU）；只要上层分布式应用具备跨机架容错，省去一半接入交换机并消除状态耦合反而最易于运维，Meta 与 Google 主力机架均采用此模式 [[4]](https://dl.acm.org/doi/10.1145/2785956.2787508) [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)。
2. **方案 ② 双 ToR 跨框聚合（MLAG / vPC / CLAG）**：柜顶设 `2` 台 ToR，主机双网口跑标准 IEEE 802.1AX（原 IEEE 802.3ad）LACP（`bonding mode=4`）分连双 ToR [[11]](https://standards.ieee.org/ieee/802.1AX/6768/)，双 ToR 之间通过私有 Peer-Link 与心跳线同步 MAC/ARP 表，对外呈现为单台二层交换机 [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。主机侧核查命令如下：

```bash
$ cat /proc/net/bonding/bond0 | grep -E 'Bonding Mode|Hash Policy|Aggregator ID|Actor Churn'
Bonding Mode: IEEE 802.3ad Dynamic link aggregation
Transmit Hash Policy: layer3+4 (1)
Aggregator ID: 1
Actor Churn State: none
```

   MLAG 的隐患在于共享控制面命运。第一，同步进程内存泄漏或状态机缺陷会经 Peer-Link 波及对端，造成双 ToR 同时停摆。第二，Peer-Link 断链会触发防脑裂逻辑强关副 ToR 下联口，若心跳同断则会双主脑裂导致严重乱序黑洞。第三，IEEE 802.3ad 未标准化跨框同步协议，同组无法混插异构厂商设备，跨版本升级（ISSU）也易因协议不兼容令整柜双机断网 [[7]](https://datatracker.ietf.org/doc/html/rfc7938) [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。若仅需主备容灾，主机用 `bonding mode=1 active-backup` 直连无 Peer-Link 的独立双 ToR 反而更稳妥。
3. **方案 ③ 纯三层双归属（BGP to the Host）**：把三层路由直推到宿主机内核。双 ToR 之间无 Peer-Link、无二层互通；宿主机运行 FRRouting（FRR）或 BIRD [[17]](https://docs.frrouting.org/en/latest/bgp.html)，双网口各自与两台独立 ToR 建立点对点 eBGP + BFD 会话（见 [NET-07](./07-dc-bgp-bfd.md)），并宣告绑定在 `lo` 上的 `/32` 或 `/128` 业务 IP。平时走 `2` 路 ECMP 双活转发；任一 ToR 掉电或重装 NOS，百毫秒内切至存活 ToR，兼顾硬件双冗余、控制面解耦与多厂商混搭 [[18]](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)。

![纯三层双归属消除 MLAG 共享控制面脑裂风险](assets/06-clos-topology/fig-06.svg)

### 4.2 四级物理故障域与共识集群（etcd / Raft）反亲和红线

SRE 编排服务时须将数据中心切分为四级物理故障域（系统级容灾对照见 [SRE-RunBook 第 03 篇](https://zyaochen.github.io/sre-runbook/03-failure-domains/)）：单端口/光模块（`25G`–`400G` 单链路，ECMP 自动吸收）、机架级 ToR/Rack（单柜 `32`–`48` 台服务器）、汇聚单元级 Pod（典型单 Pod 含数十个机架、约 `512`–`2,048` 台节点，例如 Meta F4 标准 Pod 固定为 `48` 个服务器机架 [[5]](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)），以及带外与可用区级（OOB / AZ）。

对依赖 Raft / Paxos 多数派仲裁的有状态组件（Kubernetes etcd、ZooKeeper、存储元数据集群），$`N`$ 副本至少需 $`Q = \lfloor N/2 \rfloor + 1`$ 个副本存活才能提交写入 [[13]](https://raft.github.io/raft.pdf)。常见 `3` 副本集群法定仲裁数为 `2`（`2/3` 存活），最多容忍 `1` 个副本离线。若只配宿主机反亲和而漏配机架标签，使 `2` 个 etcd 副本落在同一 ToR 机架内，一次例行 ToR 重启就会打掉 `2/3` 副本，令上千节点控制面陷入只读中断。因此核心共识组应通过 LLDP 采集为节点注入自定义机架与 Pod 拓扑标签（如 `topology.example.com/rack` 与 `pod`；Kubernetes 内置的 `topology.kubernetes.io/*` 仅含 `region` 与 `zone`），以硬反亲和（`DoNotSchedule`）约束同机架最多 `1` 个副本，大型集群进一步跨 `3` 个独立 Pod 部署。

![共识副本必须跨故障域分散才能保住多数派仲裁](assets/06-clos-topology/fig-07.svg)

### 4.3 大规模网络的物理层：光模块失效与闪断治理

横向 Clos 的代价是光模块数量陡增。Gill 等人（SIGCOMM 2011）对数十座数据中心全年故障统计显示：盒式 ToR 单机年失效率约 `5%`（汇聚交换机约 `10%`），故障次数以负载均衡器与软件缺陷为主；受切换 Bug、主备同步误配置以及协议收敛（TCP 退避、超时、STP 重算）影响，网络冗余仅将故障中位数流量损失压低约 `40%` [[8]](https://dl.acm.org/doi/10.1145/2018436.2018477)。在 `k = 64` 的三层 `1:1` Clos（`65,536` 主机口）中，三层跳线共计 `196,608` 条链路、`393,216` 只光模块；即便年化失效率仅 `0.5%`，全年仍会出现 `1,966` 只故障模块，日均超 `5.3` 只。

比断光（Hard Down）更棘手的是灰故障与高频抖动（见 [NET-20](./20-gpu-fabric-sre.md)）。光纤端面微尘或弯曲半径过小使接收光功率跌至 `-10 dBm` 以下临界区时，端口保持 `UP` 却持续丢弃 `1/32` 的 ECMP 流量并产生间歇性 `rx_crc_errors`，可将该链路上的 TCP 吞吐压降 `90%`（见 [NET-03](./03-tcp-congestion.md)）；激光器老化每几秒 `UP/DOWN` 翻动则会引发全网 BGP 震荡。生产环境通常结合硬件加速的 DOM 光功率巡检 [[6]](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)、纠错前误码率（Pre-FEC BER）预警与高频闪断自动摘流（Auto-Drain，如 5 分钟内闪断 3 次即隔离）来自动化治理。

## 第 5 章 · 带外管理网（OOB）与排水（Drain）运维流程

Clos 数据面之上，保障极端故障可恢复与日常变更零丢包的两项关键机制，是物理独立的带外管理网（OOB）与标准化 BGP 无损摘流（Drain）。

### 5.1 带外管理网（OOB）隔离要求：Meta 2021 远程锁死教训

OOB 承载服务器 BMC/IPMI、交换机 `mgmt` 管理口与机柜串口终端服务器（Serial Console Server）。2021 年 10 月 4 日 Meta 全球中断事故（详见 [NET-13](./13-edge-ddos-outages.md)）暴露了带外与主网共损的后果 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)：一次评估骨干容量的例行维护命令意外断开全部骨干连接（审计工具未拦截），导致 DNS 服务器因无法连通数据中心而自动撤回 BGP 路由。故障后主网络与带外访问同时中断，DNS 丢失又令内部排障工具失效，工程师只能赴现场激活物理与系统安全接入流程才恢复骨干连通 [[14]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。

合格 OOB 需满足三条要求：① 转发面零借道，独立 `1G` OOB 交换机经异构运营商专线或 4G/5G 应急通道直连堡垒机，不经过业务 Spine-Leaf；② 鉴权与寻址零循环依赖，堡垒机维护纯 IP 静态表，交换机与串口服务器配置 TACACS+ 超时 `3 秒` 回退本地应急账号；③ 供电异源，OOB 交换机与串口服务器接双路 A/B PDU，不与业务 ToR 共用单路电源。

### 5.2 交换机无损热维护：RFC 8326 BGP Graceful Shutdown（`65535:0`）

直接在 `Spine #1` 上执行 `reboot` 或断电时，在上下游 `64` 台 Leaf 完成 BFD/BGP 收敛并刷新硬件 ECMP 表前的 `50 ms` 至数百毫秒窗口内，哈希到 `Spine #1` 的在途报文会被批量丢弃；未开 BFD 而靠 `180 s` Hold Timer 收敛时，丢包窗口会拉长至分钟级 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。

遵循 IETF RFC 8326 执行「先降权排空、后停机维护（Make-Before-Break）」可消除维护丢包 [[12]](https://datatracker.ietf.org/doc/html/rfc8326)：

1. **余量预检**：例如 `4` 平面摘除 `Spine #1` 前，通过 OOB 核实其余 `3` 台 `Spine #2..4` 稳态负载均低于 `75.0%` 红线。
2. **通告 `GSHUT`（`65535:0`）**：在 `Spine #1` 开启优雅关闭（转发芯片照常转发在途包），向全体 `ToR Leaf` 发送携带公认团体属性 `GRACEFUL_SHUTDOWN`（`65535:0`）的 `BGP UPDATE` [[12]](https://datatracker.ietf.org/doc/html/rfc8326)。
3. **对端降权切流**：全体 `ToR Leaf` 入向 `route-map` 匹配 `65535:0` 后将该路径 `LOCAL_PREF` 降为 `0` [[12]](https://datatracker.ietf.org/doc/html/rfc8326) [[17]](https://docs.frrouting.org/en/latest/bgp.html)，ECMP 平滑切向 `Spine #2..4`（`LOCAL_PREF = 100`），全程零丢包（IS-IS 网络等价机制为置位 Overload Bit）。
4. **速率归零后重启**：确认 `Spine #1` 各业务端口速率降至控制面保活底噪后安全升级重启。
5. **5 分钟烤机回切**：重启后保持 `GSHUT` 持久化隔离，经 IEEE 802.1AB LLDP [[16]](https://standards.ieee.org/ieee/802.1AB/6047/) 核对连线、确认光功率达标且连续 `5` 分钟零 CRC/FEC 误码后，再撤销 `GSHUT` 恢复引流。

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

### 5.3 典型故障复盘：拓扑耦合与违规变更

#### 【公开事故】案例一：Google Cloud `us-central1-c` 路由器替换回滚误删 BGP 会话致 `61%` VM 断外联 `41 min`（`2018-10-11`）

- **现象**：`2018-10-11 16:13`–`16:54 PDT`（`41 min`，Google Cloud Networking Incident `#18016`），`us-central1-c` 可用区部分物理集群与通往公网的骨干网络失联 [[19]](https://status.cloud.google.com/incident/cloud-networking/18016)。该可用区由两个独立物理集群构成，其中受影响集群承载了全区 `61%` 的虚拟机；由于项目在单可用区内创建的 VM 全部落在单一物理集群，受影响租户表现为整项目全部 VM 断外联，同时波及区内核 `30%` 的 Cloud Bigtable 集群不可达与 `us-central` 内 `10%` 的 Cloud SQL 实例失联，而同区域内部 IP 互通与多可用区负载均衡切换未受阻 [[19]](https://status.cloud.google.com/incident/cloud-networking/18016)。
- **定位**：网络运维团队正在替换连接 `us-central1-c` 数据中心与骨干网的边界路由器，因需额外布线而暂停替换并启动回滚。但自动化发布与回滚流程仅兼容新型号路由器、不支持旧型号，向旧路由器下发回滚配置时分两批（`15:43` 与 `16:13 PDT`）删除了数据中心路由器与骨干路由器之间的 BGP 控制面会话；首条告警于 `16:16 PDT` 触发，`16:41 PDT` 定位为 BGP 会话被删 [[19]](https://status.cloud.google.com/incident/cloud-networking/18016)。
- **处置**：`16:52 PDT` 回滚错误配置，至 `16:54 PDT` 全面恢复；事后修复自动化替换流程以按设备型号匹配兼容版本，并新增 BGP 会话被删与流量切离的前置告警，同时再次印证单可用区物理集群无法替代跨可用区容错 [[19]](https://status.cloud.google.com/incident/cloud-networking/18016)。

#### 【示意】案例二：越过 `75.0%` 余量红线且跳过 `GSHUT` 冷重启 Spine 引发拥塞

- **现象**：某 `4` 平面 Spine 推荐集群晚高峰前，`Spine #1` 报风扇故障。值班人员未查负载、未发 `GSHUT` 直接冷重启，随后 `25 分钟` 跨柜 RPC 超时率升至 `14.6%`，P99 超 `800 ms`。
- **定位**：① 未发 `65535:0` 直接断电致 BFD 收敛前约 `150 ms` 黑洞丢包；② 集群扩容后 `4` 台 Spine 稳态已达 `78.5%`（越过 `75.0%` 红线），`Spine #1` 离线期间剩余 `3` 台顶到 `104.7%` 持续尾丢包。
- **处置**：将 `4` 平面稳态 `63%` 设为冻结维护并触发扩容门禁，在变更平台把 `bgp graceful-shutdown` 与速率归零设为重启前置条件。

## 第 6 章 · Runbook：Clos 机房容量评估、故障域审计与交换机无损摘流清单

在新建机房验收、容量摸底或交换机变更窗口开启前，沿四条审计分支逐项核验 `12` 条量化门禁：

![Clos 机房变更与验收按四条分支逐层守住护栏](assets/06-clos-topology/fig-09.svg)

- [ ] **1. 校验物理连线对称性与 LLDP 邻居对照表**：在全体 Leaf（或宿主机）执行 `lldpctl -f json`（SONiC 执行 `show lldp table`）比对布线表。判据：每台 ToR Leaf 上联必须一对一均匀连齐全部目标 Spine，严禁双线重连同台 Spine 或跨 Pod 串线。
- [ ] **2. 巡检光模块光功率（DOM）与误码计数清零**：执行 `ethtool -m eth0` 与间隔 `5` 秒两次 `ethtool -S eth0 | grep -E 'crc|fcs|symbol|fec'`。判据：`Rx power` 处于标称窗口且留有 `≥ 3 dB` 余量；`rx_crc_errors` 与不可纠 FEC 增量必须为 `0`。
- [ ] **3. 复核交换机基数与两层/三层无阻塞规模**：按有效端口基数 $`k`$（含 `400G → 4×100G` Breakout 拆口）执行 `python3 tools/arith.py clos <k>`。判据：规划主机总口数不超过两层 $`k^2/2`$（`k=64` 为 `2,048`）或三层 $`k^3/4`$（`k=64` 为 `65,536`）。
- [ ] **4. 按负载类型审计 ToR 与 Pod 边界收敛比**：核算 $`\sum BW_{\text{downlink}} : \sum BW_{\text{uplink}}`$。判据：RDMA/RoCEv2 AI 训练与分布式块存储严格满足 `1:1`；通用在线微服务控制在 `≤ 3:1`，严禁混布同步集合通信作业。
- [ ] **5. 核算多平面 Spine 单故障降级稳态水位**：执行 `python3 tools/arith.py headroom <M>` 核对近 `7 天` 晚高峰 p99 利用率。判据：`4` 平面稳态严禁超 `75.0%`（扩容警戒线 `≤ 63%`），`8` 平面不超 `87.5%`，`16` 平面不超 `93.8%`；越线前冻结非紧急摘流维护。
- [ ] **6. 审计双归属接入模式与规避高危 MLAG**：执行 `ip -d link show`、查 `/proc/net/bonding/bond0` 或 `vtysh -c "show bgp summary"`。判据：新建集群优先纯三层双归属（BGP to the Host）或单 ToR 跨柜容错；存量 `802.3ad` MLAG 确认哈希策略为 `layer3+4` 且严禁高峰期跨版本升级。
- [ ] **7. 审计共识集群（etcd / Raft）跨故障域反亲和**：核对 `3` 或 `5` 副本组件所在节点的自定义机架与 Pod 拓扑标签（如 `topology.example.com/rack` 与 `pod`，`kubectl get pods -o wide`）。判据：同一 ToR 机架（或 MLAG 对）最多承载 `1` 个同组副本，确保单柜掉电仍保有 `≥ 2/3` 存活仲裁。
- [ ] **8. 验证带外管理网（OOB）独立性与应急鉴权**：模拟阻断生产上联与内部 DNS/TACACS+，从应急堡垒机直连串口与 BMC。判据：OOB 零业务 Spine-Leaf 依赖、具备双路供电，且远端鉴权不可达时 `3 秒` 内回退本地账号登录成功。
- [ ] **9. 预埋全网 RFC 8326 `GSHUT`（`65535:0`）降权策略**：执行 `vtysh -c "show route-map"` 核查入向策略。判据：全体 BGP 邻居入向均识别团体 `65535:0` 并自动将 `LOCAL_PREF` 置为 `0`。
- [ ] **10. 变更前执行 `bgp graceful-shutdown` 排空并持久化**：在待维护交换机下发 `bgp graceful-shutdown` 并保存配置。判据：上下游 `vtysh -c "show ip bgp <prefix>"` 确认经该设备的路径 `LocPrf` 已降为 `0` 且退出最优 ECMP 集合。
- [ ] **11. 确认业务端口速率归零后再重启或拔插**：连续采样 `15 秒` 待维护设备各端口 `rx_bps / tx_bps` 与 `pps`。判据：确认所有业务口回落至控制面底噪（`< 1 Mbps`）后方可升级重启或拔插光模块。
- [ ] **12. 回切引流前执行 5 分钟无误码烤机门禁**：设备重启上线后维持 `GSHUT` 隔离连续观察 `5` 分钟。判据：确认 `lldpctl` 邻居对称、光功率达标、CRC/FEC 误码增量为 `0`、BGP 会话无翻动后，再执行 `no bgp graceful-shutdown` 恢复承载。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：二层缺少 TTL 引发环路风暴的成因及广播域终结于 ToR 的必要性。
- [NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)：Clos 网络上的 ASN 编号、BGP Unnumbered、防多层 ECMP 哈希极化与百毫秒 BFD 收敛。
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：`2:1`/`3:1` 收敛比与扇入微突发下的浅缓冲排队及 ECN 水位控制。
- [NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md)：Meta 2021-10-04 骨干撤路与带外锁死事故完整复盘及变更防护机制。
- [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：万卡 GPU 训练如何将通用 Clos 演进为轨道优化（Rail-Optimized）`1:1` 无损网络。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：Clos 端口算术与多平面降级余量公式汇总及 `tools/arith.py` 复算说明。
- [SRE-RunBook 第 03 篇：故障域隔离与爆炸半径控制](https://zyaochen.github.io/sre-runbook/03-failure-domains/)：从机架、Pod 到可用区的全栈故障域切分与共识副本防雪崩设计。

## 参考文献

[1] Charles Clos. A Study of Non-Blocking Switching Networks (Bell System Technical Journal, Vol. 32, No. 2, 1953) [https://ieeexplore.ieee.org/document/6770468](https://ieeexplore.ieee.org/document/6770468)

[2] Mohammad Al-Fares, Alexander Loukissas & Amin Vahdat. A Scalable, Commodity Data Center Network Architecture (ACM SIGCOMM, 2008) [https://dl.acm.org/doi/10.1145/1402958.1402967](https://dl.acm.org/doi/10.1145/1402958.1402967)

[3] Albert Greenberg, James R. Hamilton, Navendu Jain, Srikanth Kandula, Changhoon Kim, Parantap Lahiri, David A. Maltz, Parveen Patel & Sudipta Sengupta. VL2: A Scalable and Flexible Data Center Network (ACM SIGCOMM, 2009) [https://dl.acm.org/doi/10.1145/1592568.1592576](https://dl.acm.org/doi/10.1145/1592568.1592576)

[4] Arjun Singh, Joon Ong, Amit Agarwal, Glen Anderson, Ashby Armistead et al. Jupiter Rising: A Decade of Clos Topologies and Centralized Control in Google's Datacenter Network (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787508](https://dl.acm.org/doi/10.1145/2785956.2787508)

[5] Alexey Andreyev. Introducing Data Center Fabric, the Next-Generation Facebook Data Center Network (Meta Engineering Blog, 2014) [https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/](https://engineering.fb.com/2014/11/14/production-engineering/introducing-data-center-fabric-the-next-generation-facebook-data-center-network/)

[6] Alexey Andreyev, Xu Wang & Alex Eckert. Reinventing our data center network with F16, Minipack (Meta Engineering Blog, 2019) [https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/](https://engineering.fb.com/2019/03/14/data-center-engineering/f16-minipack/)

[7] Petr Lapukhov, Ariff Premji & Jon Mitchell. Use of BGP for Routing in Large-Scale Data Centers. IETF RFC 7938 (2016) [https://datatracker.ietf.org/doc/html/rfc7938](https://datatracker.ietf.org/doc/html/rfc7938)

[8] Phillipa Gill, Navendu Jain & Nachiappan Nagappan. Understanding Network Failures in Data Centers: Measurement, Analysis, and Implications (ACM SIGCOMM, 2011) [https://dl.acm.org/doi/10.1145/2018436.2018477](https://dl.acm.org/doi/10.1145/2018436.2018477)

[9] Arjun Roy, Hongyi Zeng, Jasmeet Bagga, George Porter & Alex C. Snoeren. Inside the Social Network's (Datacenter) Network (ACM SIGCOMM, 2015) [https://dl.acm.org/doi/10.1145/2785956.2787472](https://dl.acm.org/doi/10.1145/2785956.2787472)

[10] IEEE. IEEE Standard for Local and Metropolitan Area Networks: Media Access Control (MAC) Bridges (Spanning Tree Protocol). IEEE 802.1D-2004 (2004) [https://standards.ieee.org/ieee/802.1D/3387/](https://standards.ieee.org/ieee/802.1D/3387/)

[11] IEEE. IEEE Standard for Local and Metropolitan Area Networks — Link Aggregation (LACP, formerly IEEE 802.3ad). IEEE 802.1AX-2020 (2020) [https://standards.ieee.org/ieee/802.1AX/6768/](https://standards.ieee.org/ieee/802.1AX/6768/)

[12] Pierre Francois, Bruno Decraene, Cristel Pelsser, Keyur Patel & Clarence Filsfils. Graceful BGP Session Shutdown. IETF RFC 8326 (2018) [https://datatracker.ietf.org/doc/html/rfc8326](https://datatracker.ietf.org/doc/html/rfc8326)

[13] Diego Ongaro & John Ousterhout. In Search of an Understandable Consensus Algorithm (Extended Version) (USENIX ATC, 2014) [https://raft.github.io/raft.pdf](https://raft.github.io/raft.pdf)

[14] Santosh Janardhan. More Details About the October 4 Outage (Meta Engineering Blog, 2021) [https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

[15] Leon Poutievski, Omid Mashayekhi, Joon Ong, Arjun Singh et al. Jupiter Evolving: Transforming Google's Datacenter Network via Optical Circuit Switches and Software-Defined Networking (ACM SIGCOMM, 2022) [https://dl.acm.org/doi/10.1145/3544216.3544265](https://dl.acm.org/doi/10.1145/3544216.3544265)

[16] IEEE. IEEE Standard for Local and Metropolitan Area Networks — Station and Media Access Control Connectivity Discovery (LLDP). IEEE 802.1AB-2016 (2016) [https://standards.ieee.org/ieee/802.1AB/6047/](https://standards.ieee.org/ieee/802.1AB/6047/)

[17] FRRouting Project. FRRouting BGP User Guide — Graceful Shutdown & Data Center BGP (2025) [https://docs.frrouting.org/en/latest/bgp.html](https://docs.frrouting.org/en/latest/bgp.html)

[18] Dinesh G. Dutt. BGP in the Data Center (O'Reilly Media, 2017) [https://www.oreilly.com/library/view/bgp-in-the/9781491983416/](https://www.oreilly.com/library/view/bgp-in-the/9781491983416/)

[19] Google Cloud. Google Cloud Networking Incident #18016: Networking issues in us-central1-c impacting multiple GCP products (2018) [https://status.cloud.google.com/incident/cloud-networking/18016](https://status.cloud.google.com/incident/cloud-networking/18016)

---

上一篇：[NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md) · [目录](./README.md) · 下一篇：[NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)

