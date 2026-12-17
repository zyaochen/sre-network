# NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本

> 网络架构评审与线上排障里的定性争论，往往取决于两三行定量算术：千公里光纤的物理 RTT 地板是多少毫秒，万兆跨洲专线遇千分之一丢包为何单流卡在 `7.39 Mbps`，16 台机器同步突发 50 微秒能塞进多少缓冲，16 条等价路径跑 8 条大流为何有近九成概率撞车，400 Gbps 网卡搬一份 KV 缓存要几毫秒。本篇将前 20 篇的核心算式收拢为七组速查表，每条公式列清数学表达、物理含义、适用条件与失效边界，并附书中原算例、`tools/arith.py` 一行复算命令及 `calc/01.py`–`calc/20.py` 逐章对账脚本。
>
> 适用范围：网络容量估算、架构评审签字前核对与线上吞吐/延迟边界快速复算；变更参数处注明「本文推算」或「示意」。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **物理光速与帧头开销划定延迟下限与载荷上限**。符合 ITU-T G.652[[1]](https://www.itu.int/rec/T-REC-G.652) 的商用单模光纤典型有效群折射率约 $`1.468`$，传播速度约 $`204,218\text{ km/s}`$，1,000 km 光纤理想 RTT 为 `9.79 ms`；10 Gbps × 50 ms 管道需 `59.60 MiB` 飞行窗口；1500 B 帧加 50 B VXLAN 封装后内层 MTU 降为 `1450 B`、MSS 降为 `1410 B`，线速有效载荷率 `91.68%`。
- **单流 TCP 常先撞上丢包与 RTT 的乘积墙，而非物理带宽**。按 Mathis 上界[[4]](https://dl.acm.org/doi/10.1145/263932.264023)，`MSS = 1460 B`、`RTT = 50 ms` 遇 `0.1%` 随机丢包时，丢包驱动型单流上限跌至 `7.39 Mbps`，除非改用 BBR、消除丢包或拆多流并行。
- **利用率逼近 100% 时排队非线性发散，同步突发会破坏统计复用前提**。M/M/1 在 `90%` 利用率下驻留放大 `10` 倍、`99%` 放大 `100` 倍[[7]](https://www.win.tue.nl/~iadan/queueing.pdf)；万条独立长流靠去同步把缓冲压到 $`\text{BDP}/\sqrt{N}`$（`610.4 KiB`），但 `16×25G→100G` 同步突发 `50 μs` 即堆出 `1.79 MiB` 净积压。
- **Clos 幂律撑起万口无阻塞规模，静态 ECMP 却困于生日悖论**。沿用 Clos 多级交换思想[[10]](https://ieeexplore.ieee.org/document/6770468)构造的折叠 Clos（Fat-Tree）下，端口基数 $`k = 64`$ 在两级提供 `2,048` 口、三级提供 `65,536` 口；但 `16` 条等价路径跑 `8` 条大象流时碰撞概率高达 `87.92%`。
- **存活域日常水位决定能否切得动，最慢环节决定多久切干净**。3-AZ 静态稳定上限为 $`(3-1)/3 = 66.7\%`$[[12]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)。机房内 BFD（`50 ms × 3`）在 `150 ms` 内检出断链，远快于 BGP 常见实现默认的 `180 s`（RFC 4271 建议 `90 s`）Hold Timer；公网 DNS（`30 s × 3 + 60 s` TTL）合规切换下限仍需 `150 s`。
- **云原生节点受子网保留扣减与内核状态表内存双重限制**。`/24` 子网按 RFC 可用 `254` IP、云 VPC 留 4 个剩 `252` IP，`/28` 前缀委派每块 `16` IP。按 Little 定律[[15]](https://pubsonline.informs.org/doi/10.1287/opre.9.3.383)，`50,000 flows/s × 120 s` 常驻 `6,000,000` 条 `conntrack`，按 `320 B` 计耗费 `1831.1 MiB` Slab 内存。
- **AI 网络算术不要混用比特线速（Gbps）与总线字节带宽（GB/s）**。`400 Gbps` 端口在 `100 m` 光纤上单优先级 PFC XOFF 水线需 `114.7 KiB`[[17]](https://standards.ieee.org/ieee/802.1Qbb/4361/)。8 卡 `1 GiB` Ring AllReduce 搬运 `1.750 GiB`，在 `400 GB/s` 互联上耗时 `4.77 ms`；同在 `400 Gbps` 网卡上，MoE `EP = 64` 双向分发（`441.00 MiB`）需 `9.25 ms`，单序列 `4096` Token KV 搬运（`1280.00 MiB`）需 `26.84 ms`。

![网络工程算术分七组，每组对应一类高频误算](assets/22-network-arithmetic/fig-01.svg)

| 章 | 公式组 | `arith.py` 子命令 | 回答的工程问题 | 对应篇目 |
|---|---|---|---|---|
| 1 | 光速、串行化、BDP 与封装 | `fiber`、`serial`、`bdp`、`mtu` | 物理延迟地板、满速窗口与隧道载荷折扣 | [NET-01](./01-l2-l3-mtu.md)、[NET-03](./03-tcp-congestion.md)、[NET-08](./08-overlay-evpn-dpu.md)、[NET-10](./10-dci-backbone-srv6.md) |
| 2 | TCP 吞吐上界与初始窗口 | `mathis`、`initcwnd` | 轻微丢包怎样锁死单流吞吐，首轮 RTT 发多少字节 | [NET-03](./03-tcp-congestion.md)、[NET-04](./04-udp-quic-dns-tls.md) |
| 3 | 排队发散、微突发与缓冲 | `mm1`、`burst`、`appbuf` | 利用率拐点在哪，Incast 突发堆多少缓冲 | [NET-05](./05-linux-netstack.md)、[NET-09](./09-microburst-kernel-bypass.md) |
| 4 | Clos 规模与 ECMP 碰撞 | `clos`、`ecmp` | 给定芯片基数拼多大集群，等价路径撞车概率多高 | [NET-02](./02-ip-routing-ecmp.md)、[NET-06](./06-clos-topology.md)、[NET-07](./07-dc-bgp-bfd.md) |
| 5 | 多活水位、DNS 与 BFD 收敛 | `headroom`、`dnswait`、`bfd` | 掉一域会不会过载，机房内与公网切流各等几秒 | [NET-07](./07-dc-bgp-bfd.md)、[NET-11](./11-internet-bgp-anycast.md)、[NET-12](./12-multi-dc-ha.md)、[NET-13](./13-edge-ddos-outages.md) |
| 6 | CIDR 规划与 conntrack 内存 | `cidr`、`conntrack` | 云子网能分几个 IP，新建流风暴吃多少内核内存 | [NET-05](./05-linux-netstack.md)、[NET-14](./14-container-cni.md)、[NET-15](./15-k8s-service-ebpf.md)、[NET-16](./16-gateway-service-mesh.md)、[NET-17](./17-netpol-ebpf-observability.md) |
| 7 | PFC 水线与 AI 集合/KV 通信 | `pfc`、`allreduce`、`alltoall`、`kvtransfer` | 无损刹车留多少缓冲，集合通信与 KV 搬运耗几毫秒 | [NET-18](./18-ai-collective-traffic.md)、[NET-19](./19-rdma-rocev2-pfc.md)、[NET-20](./20-gpu-fabric-sre.md) |

## 第 1 章 · 光速传播、串行化时延、BDP 与封装有效载荷

光纤群折射率、端口比特率与报文封装头划定了不可逾越的物理边界。排障时先算清硬边界，才能分清是物理受限还是参数失配。

### 1.1 光纤传播时延（`fiber`）

$$v = \frac{c}{n}, \qquad T_{\text{one-way}} = \frac{L}{v}, \qquad \text{RTT}_{\text{prop}} = \frac{2L}{v}$$

真空光速 $`c = 299,792.458\text{ km/s}`$，符合 ITU-T G.652[[1]](https://www.itu.int/rec/T-REC-G.652) 的商用单模石英光纤典型有效群折射率取 $`n = 1.468`$（标准本身不强制规定该值），光信号在纤芯中的群速度 $`v \approx 204,218.3\text{ km/s}`$，即每公里单向约 `4.90 μs`、往返约 `9.79 μs`（口算常取 `5 μs/km` 单向、`10 μs/km` 往返）。各距离档位如下（本文推算）：

| 场景 | 光纤长度 $`L`$ | 单向时延 | 往返时延（RTT） |
|---|---|---|---|
| 机房跨列 | `1 km` | `0.005 ms`（`4.90 μs`） | `0.01 ms`（`9.79 μs`） |
| 同城双活 AZ | `50 km` | `0.24 ms` | `0.49 ms` |
| 区域中心互联 | `300 km` | `1.47 ms` | `2.94 ms` |
| 跨省千公里骨干 | `1,000 km` | `4.90 ms` | `9.79 ms` |
| 跨洲 / 跨洋光缆 | `6,000 / 12,000 km` | `29.38 / 58.76 ms` | `58.76 / 117.52 ms` |

书中算例：[NET-10](./10-dci-backbone-srv6.md) 与 [NET-12](./12-multi-dc-ha.md) 按 `1,000 km` 算出单向 `4.90 ms`、RTT `9.79 ms`；同步事务含 2 次往返即耗近 `20 ms`，决定异地多活须做单元化。失效边界：（1）陆缆沿公路铁路敷设约为球面直线距离的 `1.3–1.5` 倍；（2）未含光放、FEC 与排队；（3）空芯光纤折射率约 `1.003`（单向 `3.35 μs/km`）。

复算：`python3 tools/arith.py fiber 1000` → `one-way 4.90 ms, RTT 9.79 ms`。

### 1.2 串行化时延（`serial`）

$$T_{\text{serial}}(\mu\text{s}) = \frac{P_{\text{bytes}} \times 8}{B_{\text{Gbps}} \times 1000}$$

PHY 把 $`P_{\text{bytes}}`$ 字节推上速率 $`B_{\text{Gbps}}`$ 介质的耗时。[NET-01](./01-l2-l3-mtu.md) 与 [NET-09](./09-microburst-kernel-bypass.md) 算例：`1500 B` 在 `10 Gbps` 口需 `1.200 μs`，`400 Gbps` 口仅 `0.030 μs`；`1 Gbps` 口发 `9000 B` 巨型帧占口 `72.000 μs`。失效边界：算极限包率需加 `8 B` 前导码与 `12 B` 帧间距（`64 B` 按 `84 B` 计 `10 Gbps` 为 `14.88 Mpps`）；存储转发每跳累加，直通转发仅升速时须收齐整帧。

复算：`python3 tools/arith.py serial 1500 10` → `serialization 1.200 us`。

### 1.3 带宽时延积与满速窗口（`bdp`）

$$\text{BDP}_{\text{bytes}} = \frac{B_{\text{Gbps}} \times 10^9}{8} \times \frac{\text{RTT}_{\text{ms}}}{1000}$$

管道在一个 RTT 内的最大未确认飞行字节数[[2]](https://datatracker.ietf.org/doc/html/rfc7323)，受 $`\min(\text{cwnd}, \text{rwnd})`$ 制约。

![10 Gbps 链路 RTT 从 0.1 ms 到 150 ms，满速窗口涨 1,500 倍](assets/22-network-arithmetic/fig-02.svg)

固定 `10 Gbps`（$`1\text{ MiB} = 1,048,576\text{ B}`$），RTT 依次取 `0.1 ms`、`2 ms`、`10 ms`、`50 ms` 和 `150 ms` 时，BDP 分别为 `125,000 B`（`0.12 MiB`）、`2,500,000 B`（`2.38 MiB`）、`12,500,000 B`（`11.92 MiB`）、`62,500,000 B`（`59.60 MiB`，[NET-03](./03-tcp-congestion.md) 算例）和 `187,500,000 B`（`178.81 MiB`），满速窗口涨了 `1,500` 倍。若 `wscale` 缺失导致接收窗口锁在 `64 KiB`（`65,535 B`），`50 ms` 下单流上限仅 `10.49 Mbps`（用 `sysctl net.ipv4.tcp_rmem` 与 `ss -tni` 核查）。失效边界：应代入空载 `min_rtt` 免助长 Bufferbloat[[5]](https://queue.acm.org/detail.cfm?id=3022184)；手工设 `SO_RCVBUF` 会关闭自动调优。

复算：`python3 tools/arith.py bdp 10 50` → `BDP 62,500,000 B (59.60 MiB)`。

### 1.4 隧道封装开销与有效载荷率（`mtu`）

$$\text{MTU}_{\text{inner}} = \text{MTU}_{\text{wire}} - H_{\text{encap}}, \qquad \text{MSS} = \text{MTU}_{\text{inner}} - H_{\text{TCP/IP}}, \qquad \eta = \frac{\text{MSS}}{\text{MTU}_{\text{wire}} + H_{\text{L2}}}$$

标准头 $`H_{\text{TCP/IP}} = 40\text{ B}`$，成帧开销 $`H_{\text{L2}} = 38\text{ B}`$（`14 B` L2 + `4 B` FCS + `8 B` 前导码 + `12 B` IFG）。[NET-01](./01-l2-l3-mtu.md) 与 [NET-08](./08-overlay-evpn-dpu.md) 中 VXLAN $`H_{\text{encap}} = 50\text{ B}`$[[3]](https://datatracker.ietf.org/doc/html/rfc7348)：`1500 B` 下内层 MTU `1450 B`、MSS `1410 B`、效率 `91.68%`；`9000 B` 巨型帧下升至 `8950 B`、`8910 B` 与 `98.58%`。失效边界：TCP Timestamps 再占 `12 B`，GENEVE TLV、IPv6（多 `20 B`）或 WireGuard（`60/80 B`）须按实长扣减；误拦 `ICMP Type 3 Code 4` 且 `DF = 1` 会造成 PMTU 黑洞（用 `ping -M do -s 1422 <dst>` 验证）。

复算：`python3 tools/arith.py mtu 1500 50` → `inner MTU 1450 B, TCP MSS 1410 B, wire payload efficiency 91.68%`。

## 第 2 章 · TCP 吞吐上限与初始窗口算术

物理带宽充裕时，丢包恢复机制与初始拥塞窗口分别决定了长连接稳态上限和短连接首包延迟。

### 2.1 Mathis 单流宏观吞吐上界（`mathis`）

$$\text{BW}_{\max} \le C \cdot \frac{\text{MSS} \times 8}{\text{RTT} \times \sqrt{p}}$$

Mathis 等人由 AIMD 锯齿周期（约每发 $`\frac{3}{8}W^2`$ 包遇一次丢包减半）导出单流稳态上界[[4]](https://dl.acm.org/doi/10.1145/263932.264023)，`tools/arith.py` 取工程基准常数 $`C = 1`$。

![50 ms 长肥管道遇 0.1% 丢包，单流吞吐上限跌至 7.39 Mbps](assets/22-network-arithmetic/fig-03.svg)

固定 `MSS = 1460 B`，`RTT = 10 ms` 与 `50 ms` 在各随机丢包率 $`p`$ 下的上限对比：

| 随机丢包率 $`p`$ | `RTT = 10 ms` | `RTT = 50 ms` |
|---|---|---|
| `0.001%` | `369.35 Mbps` | `73.87 Mbps` |
| `0.01%` | `116.80 Mbps` | `23.36 Mbps` |
| `0.05%` | `52.23 Mbps` | `10.45 Mbps` |
| `0.1%` | `36.94 Mbps` | `7.39 Mbps` |
| `0.5%` | `16.52 Mbps` | `3.30 Mbps` |
| `1.0%` | `11.68 Mbps` | `2.34 Mbps` |
| `2.0%` | `8.26 Mbps` | `1.65 Mbps` |

书中算例：[NET-03](./03-tcp-congestion.md) 中 `10 Gbps`、`50 ms` 专线因入口限速器 `0.1%` 随机丢包，单流上限跌至 `7.39 Mbps`（`10 ms` 下也仅 `36.94 Mbps`）。失效边界有三点：（1）BBR 按瓶颈带宽与 `min_rtt` 发包[[5]](https://queue.acm.org/detail.cfm?id=3022184)，不受此式约束；（2）高丢包区（$`p > 2\%`$）触发 RTO 超时退避（Linux 默认 `TCP_RTO_MIN = 200 ms`，RFC 6298 建议 `1 s`），真实吞吐远低于此上界；（3）极低丢包区先受物理线速或 `rwnd / RTT` 限制。

复算：`python3 tools/arith.py mathis 1460 50 0.1` → `Mathis TCP upper bound 7.39 Mbps`。

### 2.2 初始拥塞窗口与首轮字节预算（`initcwnd`）

$$W_0 = N_{\text{initcwnd}} \times \text{MSS}$$

握手后首个数据 RTT 最大可发字节数。RFC 6928（实验性标准）建议将 `initcwnd` 提至 `10`[[6]](https://datatracker.ietf.org/doc/html/rfc6928)，现代 Linux 内核已采纳为默认。`MSS = 1460 B` 下首轮窗口为 `14,600 B`（`14.3 KiB`，[NET-03](./03-tcp-congestion.md)、[NET-04](./04-udp-quic-dns-tls.md) 算例），超出即多等一轮 RTT，可按路由 `ip route change ... initcwnd 20` 调优。失效边界：受对端 `initrwnd` 与隧道 `1410 B` MSS 截断；无 `fq` Pacing 时盲调 32+ 段易触发接入网尾丢包；QUIC 0-RTT 受 `3` 倍防放大上限约束。

复算：`python3 tools/arith.py initcwnd 10 1460` → `first-RTT window 14,600 B (14.3 KiB)`。

## 第 3 章 · 排队发散、Incast 微突发与交换机缓冲准则

稳态排队双曲线划定了日常利用率红线，微秒级扇入积压则解释了低均值监控下的浅缓冲丢包。

### 3.1 M/M/1 排队驻留发散定律（`mm1`）

$$R = \frac{S}{1 - \rho}, \qquad W_q = \frac{\rho}{1 - \rho} S$$

泊松到达、指数服务时间（均值 $`S`$）单队列在利用率 $`\rho \in [0, 1)`$ 下平均驻留为 $`S/(1-\rho)`$[[7]](https://www.win.tue.nl/~iadan/queueing.pdf)。$`S = 10\text{ μs}`$ 时，`10%`、`30%`、`50%`、`70%`、`80%`、`90%`、`95%`、`99%` 利用率依次对应 `11.1`、`14.3`、`20.0`、`33.3`、`50.0`（`5×`）、`100.0`（`10×`）、`200.0`（`20×`）与 `1000.0 μs`（`100×`）（[NET-05](./05-linux-netstack.md)、[NET-09](./09-microburst-kernel-bypass.md)）。失效边界：成批突发方差系数 $`C_a^2 > 1`$ 使拐点提前至 `60%–70%`；有限队列满载即转化为尾丢包或 ECN 标记。

复算：`python3 tools/arith.py mm1 10 90` → `mean sojourn 100.0 (unit of S)`。

### 3.2 Incast 扇入微突发队列净积压（`burst`）

$$Q_{\text{bytes}} = \max\!\left(0,\; F \cdot B_{\text{in}} - B_{\text{out}}\right) \times \Delta t$$

$`F`$ 个速率 $`B_{\text{in}}`$ 入端口在 $`\Delta t`$ 内同步灌向单个 $`B_{\text{out}}`$ 出端口的队列净增量。[NET-09](./09-microburst-kernel-bypass.md) 算例：`16` 台 `25 Gbps` 节点向 `100 Gbps` 口突发 `50 μs`，净超额 `300 Gbps` 瞬时堆出 `1,875,000 B`（`1.79 MiB`），足以顶穿浅缓冲单口动态阈值，而 `5` 分钟均值里连 `1%` 都不到。失效边界：端侧未达线速时按实测峰值计；ECN/DCQCN 至少滞后 1 个机房 RTT（`10–20 μs`），首轮积压全靠物理缓冲承载。

复算：`python3 tools/arith.py burst 16 25 100 50` → `queue buildup 1,875,000 B (1.79 MiB)`。

### 3.3 交换机缓冲准则：全 BDP 与统计复用 `BDP/√N`（`appbuf`）

$$B_{\text{Villamizar}} = \text{BDP}, \qquad B_{\text{Appenzeller}} = \frac{\text{BDP}}{\sqrt{N}}$$

Villamizar（1994）针对少量同步长流给出全 `BDP` 缓冲准则[[8]](https://dl.acm.org/doi/10.1145/205511.205520)；Appenzeller 等人（SIGCOMM 2004）证明 $`N`$ 条独立去同步长流复用时，总窗口波动按中心极限定理缩小，缓冲仅需 $`\text{BDP}/\sqrt{N}`$[[9]](https://dl.acm.org/doi/10.1145/1015467.1015499)。

![统计复用把缓冲压到 610.4 KiB，同步微突发却瞬间堆出 1.79 MiB](assets/22-network-arithmetic/fig-04.svg)

书中算例：`10 Gbps × 50 ms` 全 BDP 需 `59.60 MiB`；当承载 `N = 10,000` 条独立流时除以 `100` 仅需 `625,000 B`（`610.4 KiB`）（[NET-09](./09-microburst-kernel-bypass.md)）。失效边界：在 AI 集合通信或存储 Incast 下，流数 $`N`$ 极少且由同步屏障在同一微秒发包，独立去同步前提失效，缓冲需求退化回第 3.2 节的扇入净积压（`1.79 MiB` 随即超出 `610.4 KiB`）；跨洲 WAN 降速边界口同样不可直配浅缓冲。

复算：`python3 tools/arith.py appbuf 10 50 10000` → `full BDP 59.60 MiB, BDP/sqrt(N) 610.4 KiB`。

## 第 4 章 · Clos 端口规模与 ECMP 生日悖论碰撞

横向扩展 Clos 网络消除了拓扑带宽收敛，但无状态五元组哈希在大象流面前仍逃不开概率碰撞。

### 4.1 折叠 Clos 无阻塞接入规模（`clos`）

$$N_{\text{2-tier}} = \frac{k^2}{2}, \qquad N_{\text{3-tier}} = \frac{k^3}{4}$$

以太网折叠 Clos（Fat-Tree，Al-Fares 等人 SIGCOMM 2008，详见 [NET-06](./06-clos-topology.md)）基于 Clos 多级无阻塞交换理论[[10]](https://ieeexplore.ieee.org/document/6770468)对折构造。当全部交换机采用偶数端口基数（Radix）$`k`$ 的同速芯片时：两级 Leaf-Spine 含 $`k`$ 台 Leaf 与 $`k/2`$ 台 Spine，提供 $`k^2/2`$ 个 `1:1` 对分带宽（可重排无阻塞）口；三级折叠 Clos 含 $`k`$ 个 Pod 与 $`k^2/4`$ 台 Super-Spine，提供 $`k^3/4`$ 个 `1:1` 对分带宽口。

| 芯片端口基数 $`k`$ | 典型芯片形态（示意） | 两级无阻塞口 | 三级无阻塞口 |
|---|---|---|---|
| `16` / `32` | 16×100G / 32×400G（12.8 Tbps） | `128` / `512` | `1,024` / `8,192` |
| `64` | 64×400G（25.6 Tbps）或 64×800G | `2,048` | `65,536` |
| `128` | 51.2 Tbps 芯片 128×400G Breakout | `8,192` | `524,288` |

书中算例：[NET-06](./06-clos-topology.md) 与 [NET-18](./18-ai-collective-traffic.md) 中 $`k = 64`$ 两级上限 `2,048` 口，万卡集群需升三级（`65,536` 口）或用 `51.2 Tbps` 芯片拆 $`k = 128`$ 在两级接入 `8,192` 口。失效边界：出口与备件口需扣减 5%–15%；通用云配 `3:1` 收敛比时对分带宽降为 `1/3`（AI 网需要 `1:1`）；拓扑无阻塞不代表静态哈希无碰撞。

复算：`python3 tools/arith.py clos 64` → `2-tier Leaf-Spine 2,048 ports, 3-tier Clos 65,536 ports (1:1 non-blocking)`。

### 4.2 ECMP 等价多路径生日悖论碰撞（`ecmp`）

$$P(\text{至少两条流碰撞}) = 1 - \prod_{i=0}^{k-1} \frac{M - i}{M}$$

$`M`$ 条等价路径上均匀随机哈希 $`k`$ 条大象流（$`2 \le k \le M`$）时，至少两条流落入同一物理链路的概率遵循生日悖论[[11]](https://www.usenix.org/legacy/event/nsdi10/tech/full_papers/al-fares.pdf)（$`k > M`$ 时必为 `100%`）。

![16 条等价路径仅跑 8 条大象流，哈希碰撞概率高达 87.92%](assets/22-network-arithmetic/fig-05.svg)

| 并发大象流 $`k`$ | `2` | `3` | `4` | `5` | `6` | `8` | `10` | `12` |
|---|---|---|---|---|---|---|---|---|
| `M = 16` 碰撞率 | `6.25%` | `17.97%` | `33.35%` | `50.01%` | `65.63%` | `87.92%` | `97.36%` | `99.69%` |
| `M = 64` 碰撞率 | `1.56%` | `4.64%` | `9.11%` | `14.79%` | `21.45%` | `36.60%` | `52.32%` | `66.69%` |

书中算例：[NET-02](./02-ip-routing-ecmp.md)、[NET-07](./07-dc-bgp-bfd.md) 与 [NET-20](./20-gpu-fabric-sre.md) 指出，`M = 16` 条上联跑 `k = 5` 条大流碰撞率已过半（`50.01%`），跑 `k = 8` 条流（一半带宽尚空闲）时高达 `87.92%`；即便扩至 `M = 64`，跑 `16` 条流碰撞率仍达 `87.10%`。两条 400G 训练流一旦撞车各自降速至 200G，整组同步迭代耗时翻倍。

前提与失效边界：（1）成千上万条微服务短流受大数定律平滑，碰撞仅重创少量线速大流；（2）Leaf 与 Spine 共用哈希种子或隧道外层源端口固定会引发哈希极化，真实碰撞更严重（Linux 需设 `net.ipv4.fib_multipath_hash_policy=1`）；（3）InfiniBand 自适应路由、Spectrum-X 与 UEC 逐包喷洒（[NET-20](./20-gpu-fabric-sre.md)）将粒度拆到包级，从机制上绕开此限制。

复算：`python3 tools/arith.py ecmp 16 8` → `P(at least one ECMP collision) = 87.92%`。

## 第 5 章 · 多可用区静态容量水位、DNS 切流与 BFD 收敛窗口

容灾切流算术同时约束两端：存活域日常留多少余量才不会切过去即过载，以及控制面与公网入口各需多少时间完成收敛。

### 5.1 多故障域静态稳定容量水位（`headroom`）

$$U_{\max} = \frac{Z - 1}{Z}$$

流量均摊在 $`Z`$ 个独立故障域（AZ 或 Spine 平面，$`Z \ge 2`$）且单域离线时不靠临时扩容（Static Stability）兜底，日常负载硬上限为 $`(Z-1)/Z`$[[12]](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)：`Z = 2, 3, 4, 5, 6, 8` 分别对应 `50.0%`、`66.7%`、`75.0%`、`80.0%`、`83.3%` 与 `87.5%`。

书中算例：[NET-06](./06-clos-topology.md) 与 [NET-12](./12-multi-dc-ha.md) 中 3-AZ 硬上限 `66.7%`、4 平面 Spine 硬上限 `75.0%`；叠加第 3.1 节 `80%` 排队安全拐点后，3-AZ 日常水位应压在 $`80\% \times 2/3 \approx 53.3\%`$（4 平面 `60.0%`，本文推算）。失效边界：同沟光缆共因可能同时中断两域；切流重连风暴与缓存穿透会把瞬态负载放大 `1.3–2.0` 倍。

复算：`python3 tools/arith.py headroom 3` → `max steady utilization 66.7%`；`headroom 4` → `75.0%`。

### 5.2 公网 DNS 健康检查切流窗口（`dnswait`）

$$T_{\text{failover}} = I_{\text{probe}} \times K_{\text{fail}} + \text{TTL}$$

GSLB 探测间隔 $`I_{\text{probe}}`$ 秒、连续失败 $`K_{\text{fail}}`$ 次摘除，加递归缓存过期时间 $`\text{TTL}`$ 秒。

![BFD 150 ms 切走机房内链路，公网 DNS 切流合规下限仍需 150 s](assets/22-network-arithmetic/fig-06.svg)

书中算例：[NET-11](./11-internet-bgp-anycast.md) 与 [NET-12](./12-multi-dc-ha.md) 按 `30 s × 3 + 60 s` 算出合规切流下限 `150 s`（`2.50 min`）。失效边界：部分递归器强锁短 TTL 至 `300 s` 以上，且未设 `MaxConnectionAge` 的客户端死抱旧 IP 重试，亚分钟级逃逸须靠 BGP Anycast 或多 IP 并发连接。

复算：`python3 tools/arith.py dnswait 30 3 60` → `compliant failover 150 s (2.50 min)`。

### 5.3 BFD 硬件快检收敛时间（`bfd`）

$$T_{\text{detect}} = T_{\text{tx,eff}} \times M_{\text{mult}}$$

BFD（RFC 5880）以有效发送间隔乘检测倍数判失联[[13]](https://datatracker.ietf.org/doc/html/rfc5880)。[NET-07](./07-dc-bgp-bfd.md) 与 [NET-10](./10-dci-backbone-srv6.md) 算例：`50 ms × 3 = 150 ms` 联动撤路由，比 RFC 4271 建议的 `30 s` Keepalive / `90 s` Hold Timer[[14]](https://datatracker.ietf.org/doc/html/rfc4271) 快 `600` 倍，比常见路由器实现默认 `60 s` / `180 s` 快 `1,200` 倍（执行 `vtysh -c "show bfd peers brief"` 核验）。失效边界：纯软件 `bfdd` 压到 `10 ms × 3` 易被调度毛刺误触发导致路由震荡，软件部署应守在 `50–100 ms × 3`，亚 50 ms 检测交由硬件卸载；端到端恢复还需加 BGP 算路与 FIB 刷表时间（大表需开 BGP PIC）。

复算：`python3 tools/arith.py bfd 50 3` → `BFD detection 150 ms`。

## 第 6 章 · 云原生 CIDR 地址规划与 conntrack 内存开销

容器扩容最常撞上两道容量墙：云子网扣除保留位与周转池后 IP 见底，以及短连接洪峰占满宿主机 `nf_conntrack`。

### 6.1 子网主机容量与云厂商保留扣减（`cidr`）

$$N_{\text{total}} = 2^{32 - p}, \qquad N_{\text{usable}} = \max\!\left(0,\; 2^{32 - p} - R\right)$$

`/p` 子网共 $`2^{32-p}`$ 个地址，扣保留数 $`R`$：RFC 物理子网 `R = 2`；云 VPC 扣网关与 DNS 默认 `R = 4`（GCP/阿里云 `4`，AWS/Azure `5`）；前缀委派整块分给本机 Pod 取 `R = 0`。

| 子网前缀 | `/16` | `/20` | `/22` | `/24` | `/26` | `/27` | `/28` | `/29` |
|---|---|---|---|---|---|---|---|---|
| 总地址数 | `65,536` | `4,096` | `1,024` | `256` | `64` | `32` | `16` | `8` |
| RFC（`R = 2`） | `65,534` | `4,094` | `1,022` | `254` | `62` | `30` | `14` | `6` |
| 云 VPC（`R = 4`） | `65,532` | `4,092` | `1,020` | `252` | `60` | `28` | `12` | `4` |
| 前缀委派（`R = 0`） | `65,536` | `4,096` | `1,024` | `256` | `64` | `32` | `16` | `8` |

书中算例：[NET-14](./14-container-cni.md) 中 `/24` 云子网仅 `252` 可用 IP，滚动升级双份 Pod 加 CNI 预热池与 `30–60 s` 冷却期极易耗尽；AWS `/28` 前缀委派每块 `16` IP，单机仅跑 1 个 Pod 也锁走整块 `16` IP，大集群宜切 IPv6。

复算：`python3 tools/arith.py cidr 24` → `usable 252`；`cidr 24 2` → `usable 254`；`cidr 28 0` → `usable 16`。

### 6.2 内核连接跟踪表容量与内存足迹（`conntrack`）

$$L_{\text{entries}} = \lambda_{\text{new}} \times T_{\text{timeout}}, \qquad M_{\text{slab}} = L_{\text{entries}} \times B_{\text{entry}}$$

由 Little 定律 $`L = \lambda W`$[[15]](https://pubsonline.informs.org/doi/10.1287/opre.9.3.383)，稳态条目数等于每秒新流数乘平均驻留时间，再乘单条 Slab 开销（常见 64 位内核约 `320 B`，可在目标机 `slabtop` 核实；相关内核参数见[[16]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)）。

![新建流速率与子网颗粒度共同决定云原生节点的容量天花板](assets/22-network-arithmetic/fig-07.svg)

书中算例：[NET-05](./05-linux-netstack.md) 与 [NET-15](./15-k8s-service-ebpf.md) 中，`50,000 flows/s × 120 s` 常驻 `6,000,000` 条，耗 `1,920,000,000 B`（`1831.1 MiB`）Slab 内存。在 4 GiB 以上内存的现代 Linux 内核上，默认 `nf_conntrack_buckets = nf_conntrack_max = 262,144`（1:1 比例，见[[16]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)，`80%` 告警），`50,000 flows/s` 下约 `5.2` 秒即满表丢包（用 `conntrack -S` 核查）。失效边界：默认 `nf_conntrack_tcp_timeout_established = 432,000 s`（5 天）会让僵死连接占满表，生产宜调至 `600–3,600 s`。扩容 `max` 时应同步调大 `buckets`：现代内核默认 1:1 对应满表平均链长 2，旧版 4:1（即 `max / 4`）会把平均链长拉长到 8；高频无状态流可配 `NOTRACK` 或切 Cilium eBPF Socket LB。

复算：`python3 tools/arith.py conntrack 50000 120 320` → `entries 6,000,000, slab memory 1831.1 MiB`。

## 第 7 章 · 无损以太网 PFC 水线与 AI 集合通信/KV 传输耗时

AI 集群算术需把光纤往返纳秒、集合通信环路系数与注意力层维度精确对齐，不要混用 `Gbps` 与 `GB/s`。

### 7.1 无损 RoCEv2 单优先级 PFC XOFF 水线（`pfc`）

$$B_{\text{headroom}} = \frac{B_{\text{line}} \times \left(\text{RTT}_{\text{cable}} + T_{\text{device}}\right)}{8} + 2 \times \text{MTU}$$

入端口触发 IEEE 802.1Qbb `XOFF` 后[[17]](https://standards.ieee.org/ieee/802.1Qbb/4361/)，上游停发前仍在涌入的字节包括：双程光纤传播时延 $`\text{RTT}_{\text{cable}}`$ 内的飞行数据、两端 MAC/PHY 反应延迟 $`T_{\text{device}}`$ 内的飞行数据，以及两端正在串行化的 `2 × MTU` 滑行帧。

书中算例：[NET-19](./19-rdma-rocev2-pfc.md) 按 `400 Gbps`、`100 m` 光纤（`979.3 ns`）、`T_device = 1,200 ns`、`MTU = 4,224 B` 算出飞行字节 `108,967 B` 加 `8,448 B`，单口单优先级需预留 `117,415 B`（`114.7 KiB`），64 口共锁走约 `7.17 MiB`。在 [NET-19](./19-rdma-rocev2-pfc.md) 含 `10%` 尾超时的经典 Go-Back-N 模型下，`0.01%` 丢包就会使有效吞吐降至 `65.2%`，`0.1%` 丢包跌至 `15.7%`。失效边界：`10 km` 城域光纤单口水线升至 `4.74 MiB`（`4,965,169 B`）会超出交换 ASIC 片上缓冲；无损优先级宜限制在 1–2 个。

复算：`python3 tools/arith.py pfc 400 100 1200 4224` → `per-priority XOFF headroom 117,415 B (114.7 KiB)`。

### 7.2 Ring AllReduce 通信量与理想完成时间（`allreduce`）

$$V_{\text{ring}} = 2 \cdot \frac{N - 1}{N} \cdot D, \qquad T_{\text{ideal}} = \frac{V_{\text{ring}}}{B_{\text{busbw}}} + 2(N - 1) \cdot T_{\text{step}}$$

`N` 卡 Ring AllReduce 含 `N−1` 步 Reduce-Scatter 与 `N−1` 步 AllGather[[18]](https://www.cs.fsu.edu/~xyuan/paper/09jpdc.pdf)，单卡环路发出 $`2\frac{N-1}{N}D`$ 字节，`busbw` 为十进制 `GB/s`（$`10^9\text{ B/s}`$）。[NET-18](./18-ai-collective-traffic.md) 算例：`D = 1 GiB`、`N = 8` 时环流量 `1.750 GiB`；机内 NVLink（`400 GB/s`，`T_step = 5 μs`）理想耗时 `4.77 ms`；跨机单张 `400 Gbps` 网卡（折 `50 GB/s`）升至 `37.65 ms`。失效边界：大规模小张量下 $`2(N-1)T_{\text{step}}`$ 主导耗时，需切 Tree 或 NVLS 多播；同步环受最慢单卡制约。

复算：`python3 tools/arith.py allreduce 1 8 400 5` → `ring volume 1.750 GiB, ideal time 4.77 ms`。

### 7.3 MoE 专家并行 All-to-All 双向线速耗时（`alltoall`）

$$V_{\text{a2a}} = 2 \cdot S_{\text{tok}} \cdot K \cdot H_{\text{bytes}} \cdot \frac{\text{EP} - 1}{\text{EP}}, \qquad T_{\text{wire}} = \frac{V_{\text{a2a}} \times 8}{B_{\text{NIC}}}$$

均匀路由下，单卡 `S_tok` Token 选 `top-K` 专家时 $`(\text{EP}-1)/\text{EP}`$ 发往远端，经 `Dispatch + Combine` 双向传输[[19]](https://arxiv.org/abs/2412.19437)。[NET-18](./18-ai-collective-traffic.md) 与 [NET-20](./20-gpu-fabric-sre.md) 算例：`4096` Token、`7168 B`、`top-8`、`EP = 64`、`400 Gbps` 网卡，双向收发 `441.00 MiB`，理想线速耗时 `9.25 ms`。失效边界：热门专家倾斜 `3` 倍使单卡入向排队拉长 `3` 倍；`DeepEP` 机内合并去重可压低跨机流量。

复算：`python3 tools/arith.py alltoall 4096 7168 8 64 400` → `dispatch+combine 441.00 MiB/GPU, ideal wire 9.25 ms`。

### 7.4 PD 分离推理单序列 KV 缓存传输（`kvtransfer`）

$$V_{\text{KV}} = 2 \cdot L \cdot H_{\text{kv}} \cdot d_h \cdot b_{\text{elem}} \cdot S, \qquad T_{\text{wire}} = \frac{V_{\text{KV}} \times 8}{B_{\text{NIC}}}$$

PD 分离推理中 Prefill 算完 `S` Token 后需把 `L` 层 K、V 张量传给 Decode 节点[[20]](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin)（参见 [从 0 开始 vLLM：PD 分离](https://zyaochen.github.io/zero-to-vllm/15-pd-disagg/)）。

![同样 400 Gbps 网卡，KV 缓存传输耗时是 MoE 专家分发的 2.9 倍](assets/22-network-arithmetic/fig-08.svg)

书中算例：[NET-20](./20-gpu-fabric-sre.md) 按 `L = 80`、`H_kv = 8`、`d_h = 128`、BF16 `2 B`、`S = 4096` 算出 KV 体积 `1,342,177,280 B`（`1280.00 MiB`），`400 Gbps` 线速传输 `26.84 ms`，是 MoE 分发（`9.25 ms`）的 `2.9` 倍。失效边界：须逐层异步传输与 Prefill 计算重叠（仅剩末层约 `0.34 ms`），否则长文本会超出 TTFT 预算；采用 MLA 潜向量、FP8 KV 或命中 Prefix Cache 可减少数倍访存量。

复算：`python3 tools/arith.py kvtransfer 80 8 128 2 4096 400` → `KV cache 1280.00 MiB, wire transfer 26.84 ms`。

## 第 8 章 · 复算脚本 `tools/arith.py`、`calc/01..20.py` 使用指南与七大常见算术误用

前 7 章全部 20 条算式均内置于纯标准库脚本 `tools/arith.py`，运行 `--help` 可随时调出参数签名；配套单测 `tools/test_arith.py` 含 7 组用例覆盖全部 20 个子命令，`tools/` 全目录连同 `test_check_book.py` 共计 25 项单测。此外，`calc/01.py` 至 `calc/20.py` 逐章收录了 NET-01 至 NET-20 正文里的完整多模型算例（仅用 Python 标准库），支持无参数文字对账报告、`--selftest` 严格断言校验与 `--json` 结构化输出：

```bash
python3 calc/01.py                 # 输出 NET-01 文字对账报告
python3 calc/01.py --selftest      # 与正文数值做严格断言校验
python3 calc/01.py --json          # 输出 JSON 结构化计算结果
for f in calc/[0-9][0-9].py; do python3 "$f" --selftest; done
```

### 8.1 全子命令速查与实测终端输出

20 个子命令按章归组对照如下（完整参数提示执行 `python3 tools/arith.py --help` 查看）：

| 章 | 子命令与参数签名（方括号为默认值） |
|---|---|
| 1 | `fiber <km> [n=1.468]`、`serial <pkt_B> <bw_G>`、`bdp <bw_G> <rtt_ms>`、`mtu <wire_B> <encap_B> [hdr=40]` |
| 2 | `mathis <mss_B> <rtt_ms> <loss_pct>`、`initcwnd <segs> [mss_B=1460]` |
| 3 | `mm1 <S> <util_pct>`、`burst <fan_in> <in_G> <out_G> <us>`、`appbuf <bw_G> <rtt_ms> <flows>` |
| 4 | `clos <radix>`、`ecmp <paths> <flows>` |
| 5 | `headroom <zones>`、`dnswait <int_s> <fails> <ttl_s>`、`bfd <tx_ms> <mult>` |
| 6 | `cidr <prefix_len> [reserved=4]`、`conntrack <flows_s> <timeout_s> [B=320]` |
| 7 | `pfc <line_G> <m> [ns=1200] [mtu=4224]`、`allreduce <gib> <gpus> <GBps> [us=5]`、`alltoall <tok> <hid_B> <topk> <ep> <nic_G>`、`kvtransfer <L> <Hkv> <dh> <B> <S> <nic_G>` |

在仓库根目录执行单测与全套标准算例的实测输出如下：

```text
$ python3 -m unittest discover -s tools
.........................
----------------------------------------------------------------------
Ran 25 tests in 1.678s

OK
$ python3 tools/arith.py fiber 1000
one-way 4.90 ms, RTT 9.79 ms
$ python3 tools/arith.py serial 1500 10
serialization 1.200 us
$ python3 tools/arith.py bdp 10 50
BDP 62,500,000 B (59.60 MiB)
$ python3 tools/arith.py mtu 1500 50
inner MTU 1450 B, TCP MSS 1410 B, wire payload efficiency 91.68%
$ python3 tools/arith.py mathis 1460 50 0.1
Mathis TCP upper bound 7.39 Mbps
$ python3 tools/arith.py initcwnd 10 1460
first-RTT window 14,600 B (14.3 KiB)
$ python3 tools/arith.py mm1 10 90
mean sojourn 100.0 (unit of S)
$ python3 tools/arith.py burst 16 25 100 50
queue buildup 1,875,000 B (1.79 MiB)
$ python3 tools/arith.py appbuf 10 50 10000
full BDP 59.60 MiB, BDP/sqrt(N) 610.4 KiB
$ python3 tools/arith.py clos 64
2-tier Leaf-Spine 2,048 ports, 3-tier Clos 65,536 ports (1:1 non-blocking)
$ python3 tools/arith.py ecmp 16 8
P(at least one ECMP collision) = 87.92%
$ python3 tools/arith.py headroom 3
max steady utilization 66.7%
$ python3 tools/arith.py headroom 4
max steady utilization 75.0%
$ python3 tools/arith.py dnswait 30 3 60
compliant failover 150 s (2.50 min)
$ python3 tools/arith.py bfd 50 3
BFD detection 150 ms
$ python3 tools/arith.py cidr 24
total 256 IPs, usable 252 (reserved 4)
$ python3 tools/arith.py cidr 24 2
total 256 IPs, usable 254 (reserved 2)
$ python3 tools/arith.py cidr 28 0
total 16 IPs, usable 16 (reserved 0)
$ python3 tools/arith.py conntrack 50000 120 320
entries 6,000,000, slab memory 1831.1 MiB
$ python3 tools/arith.py pfc 400 100 1200 4224
per-priority XOFF headroom 117,415 B (114.7 KiB)
$ python3 tools/arith.py allreduce 1 8 400 5
ring volume 1.750 GiB, ideal time 4.77 ms
$ python3 tools/arith.py alltoall 4096 7168 8 64 400
dispatch+combine 441.00 MiB/GPU, ideal wire 9.25 ms
$ python3 tools/arith.py kvtransfer 80 8 128 2 4096 400
KV cache 1280.00 MiB, wire transfer 26.84 ms
```

### 8.2 容量与架构评审中的七大常见算术误用

![算式与线上对不上的根因集中在独立性、稳态与协议体制三处](assets/22-network-arithmetic/fig-09.svg)

| 序号 | 评审中的高频误算 | 破缺的前提 | 线上后果与正确改法 |
|---|---|---|---|
| 1 | 拿地图直线距离除以真空光速估专线 RTT | 漏算折射率 `1.468` 与陆缆 `1.3–1.5×` 曲折系数 | 实测 RTT 翻倍致同步事务超时；按实敷光缆里程跑 `arith.py fiber` |
| 2 | 跨洲单流跑不满 10G 就花钱扩到 40G | 漏看 `0.1%` 丢包 Mathis 上界 `7.39 Mbps` 与 `64 KiB` 窗口 | 扩完仍卡 `7 Mbps`；先查 `ss -ti` 丢包与 `wscale`，改用 BBR 或拆多流 |
| 3 | 凭 `5` 分钟均值仅 20% 断定浅缓冲 ToR 不丢包 | 分钟均值抹平 `50 μs` 同步 Incast，误套 `BDP/√N` | 周期性尾丢包引发超时毛刺；用 `arith.py burst` 算扇入积压并查微突发计数器 |
| 4 | 以为 `16` 条等价路径跑 `8` 条大流能均分带宽 | 忽视无状态哈希生日悖论（碰撞率 `87.92%`） | 碰撞流吞吐减半拖慢全局屏障；开启四层哈希种子旋转、自适应路由或包喷洒 |
| 5 | 把 3-AZ 常态水位定在 `65%`，或把 `60 s` TTL 当总 RTO | 切流后顶上 `97.5%` 排队过载；漏算探测周期与顽固缓存 | 存活 AZ 级联过载、脏流量拖尾数分钟；水位压至 `53.3%`，秒级逃逸用 Anycast |
| 6 | 按 `/24 = 254` 排满 Pod，或光扩 `conntrack_max` 不备内存 | 漏扣云保留位与升级双倍周转池；漏算 `1831.1 MiB` Slab | 发布因 IP 耗尽停滞或节点 OOM；留 30% 地址池，按 `arith.py conntrack` 扩桶备内存 |
| 7 | 把 `400 Gbps` 当 `400 GB/s` 算训练耗时，或长距硬开 PFC | 比特与字节差 8 倍、环系数近 2 倍；长距光纤超出 MMU 容量 | 跨机通信慢 14 倍以上、PFC 死锁丢包；区分 `Gbps` 与 `GB/s`，逐项脚本验算 |

评审签字前核验三条底线：流量与故障域是否独立、峰值是否含微秒级脉冲、丢包或缓存是否跨过协议状态机边界。

## 第 9 章 · Runbook：网络架构评审与容量验算核对清单

- [ ] **光缆物理 RTT 下限核对**：按运营商实敷里程（缺省取球面距离 × `1.4`）跑 `python3 tools/arith.py fiber <km>`。判定：空载 `ping` `min_rtt` 超出光速下限 `30%` 时排查绕路跳数（1.1 节）。
- [ ] **长肥管道套接字缓冲核验**：跑 `python3 tools/arith.py bdp <bw_gbps> <rtt_ms>`，核查 `sysctl net.ipv4.tcp_rmem` / `tcp_wmem` 最大值。判定：最大缓冲 ≥ `2 × BDP` 且 `ss -tni` 确认 `wscale` 生效（1.3 节）。
- [ ] **隧道内层 MTU 与 PMTU 黑洞实测**：跑 `python3 tools/arith.py mtu <wire_mtu> <encap_B>`。判定：CNI MTU 与网关 `mss-clamp` 与输出一致，双向 `ping -M do -s <inner_mtu-28> <dst>` 零丢包（1.4 节）。
- [ ] **跨洲单流低吞吐定界**：采集 `ss -ti` 重传率跑 `python3 tools/arith.py mathis <mss> <rtt_ms> <loss_pct>`。判定：吻合理论上限时禁止盲扩带宽，先消丢包或切 `bbr`（2.1 节）。
- [ ] **端口与软中断排队拐点红线**：用 `python3 tools/arith.py mm1 <S> <util_pct>` 校验汇聚口与单核 `ksoftirqd`。判定：日常 p95 利用率 ≤ `70%`，严禁设在 `85%` 以上发散区（3.1 节）。
- [ ] **浅缓冲 ToR 微突发积压摸底**：按最大并发扇入跑 `python3 tools/arith.py burst <fan_in> <in_G> <out_G> <us>`。判定：净积压低于单口动态阈值上限，交换机微突发峰值遥测零尾丢包（3.2、3.3 节）。
- [ ] **Clos 端口扣减与 ECMP 碰撞评估**：跑 `python3 tools/arith.py clos <radix>` 与 `ecmp <paths> <flows>`。判定：预留 5%–15% 边界冗余口；碰撞率 > `50%` 的同步大流集群启用多 QP、自适应路由或包喷洒（4.1、4.2 节）。
- [ ] **多故障域静态稳定日常水位**：跑 `python3 tools/arith.py headroom <zones>` 并乘 `0.8` 排队安全系数。判定：3-AZ 常态高峰 ≤ `53.3%`（硬上限 `66.7%`），4 平面 Spine ≤ `60.0%`（硬上限 `75.0%`）（5.1 节）。
- [ ] **BFD 快检与公网 DNS 收敛对表**：分别跑 `python3 tools/arith.py bfd <tx_ms> <mult>` 与 `dnswait <int_s> <fails> <ttl_s>`。判定：机房 eBGP 全挂 BFD（软件 ≥ `50 ms × 3`）且断链收敛 < `500 ms`；RTO < `3 min` 的入口不单靠 DNS 切流（5.2、5.3 节）。
- [ ] **云原生子网周转池验算**：跑 `python3 tools/arith.py cidr <prefix_len> <reserved>`。判定：可用 IP ≥ 峰值 Pod 数 × `1.3`（覆盖滚动发布双倍瞬态与回收冷却）（6.1 节）。
- [ ] **宿主机 conntrack 表项与内存预留**：按峰值新建流率跑 `python3 tools/arith.py conntrack <flows_s> <timeout_s>`。判定：`nf_conntrack_max` ≥ 计算值 `2` 倍，并预留对应 Slab 内存；`buckets` 须同步扩容（推荐按现代内核默认 1:1 或不低于 `max / 4`）以控制哈希链长（6.2 节）。
- [ ] **RoCEv2 PFC 水线与 AI 通信达成率签字**：按最长光纤跑 `python3 tools/arith.py pfc`，按模型参数跑 `allreduce`、`alltoall`、`kvtransfer`。判定：单口 `xoff_headroom` 大于脚本输出、无损优先级 ≤ `2`；实测通信带宽达成率 ≥ 理想线速的 `80%`（7.1–7.4 节）。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：成帧开销与 PMTU 黑洞抓包
- [NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR](./03-tcp-congestion.md)：BDP、Mathis 上界与 BBR
- [NET-06｜数据中心｜数据中心拓扑演进：从三层树到 Clos Spine-Leaf、收敛比与故障域](./06-clos-topology.md)：Clos 端口幂律与多平面水位
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：`BDP/√N` 与微秒级扇入积压
- [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)：子网规划与前缀委派
- [NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md)：AllReduce 与 All-to-All（参见 [从 0 开始 GPU 优化：NCCL](https://zyaochen.github.io/zero-to-gpu/18-nccl/)）
- [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md)：PFC 水线与无损死锁防护
- [NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md)：包喷洒与 PD 分离 KV 流水线
- [SRE-RunBook 第 28 篇：可靠性算术速查](https://zyaochen.github.io/sre-runbook/28-reliability-arithmetic/)：错误预算、串并联共因与尾延迟扇出算术

## 参考文献

[1] ITU-T. Recommendation G.652: Characteristics of a single-mode optical fibre and cable (2016) [https://www.itu.int/rec/T-REC-G.652](https://www.itu.int/rec/T-REC-G.652)

[2] Borman, D.; Braden, B.; Jacobson, V.; Scheffenegger, R. RFC 7323: TCP Extensions for High Performance (2014) [https://datatracker.ietf.org/doc/html/rfc7323](https://datatracker.ietf.org/doc/html/rfc7323)

[3] Mahalingam, M. et al. RFC 7348: Virtual eXtensible Local Area Network (VXLAN) (2014) [https://datatracker.ietf.org/doc/html/rfc7348](https://datatracker.ietf.org/doc/html/rfc7348)

[4] Mathis, M.; Semke, J.; Mahdavi, J.; Ott, T. The Macroscopic Behavior of the TCP Congestion Avoidance Algorithm. ACM SIGCOMM CCR 27(3) (1997) [https://dl.acm.org/doi/10.1145/263932.264023](https://dl.acm.org/doi/10.1145/263932.264023)

[5] Cardwell, N.; Cheng, Y.; Gunn, C. S.; Yeganeh, S. H.; Jacobson, V. BBR: Congestion-Based Congestion Control. ACM Queue 14(5) (2016) [https://queue.acm.org/detail.cfm?id=3022184](https://queue.acm.org/detail.cfm?id=3022184)

[6] Chu, J.; Dukkipati, N.; Cheng, Y.; Mathis, M. RFC 6928: Increasing TCP's Initial Window (2013) [https://datatracker.ietf.org/doc/html/rfc6928](https://datatracker.ietf.org/doc/html/rfc6928)

[7] Adan, I.; Resing, J. Queueing Systems. Eindhoven University of Technology (2015) [https://www.win.tue.nl/~iadan/queueing.pdf](https://www.win.tue.nl/~iadan/queueing.pdf)

[8] Villamizar, C.; Song, C. High Performance TCP in ANSNET. ACM SIGCOMM CCR 24(5) (1994) [https://dl.acm.org/doi/10.1145/205511.205520](https://dl.acm.org/doi/10.1145/205511.205520)

[9] Appenzeller, G.; Keslassy, I.; McKeown, N. Sizing Router Buffers. ACM SIGCOMM (2004) [https://dl.acm.org/doi/10.1145/1015467.1015499](https://dl.acm.org/doi/10.1145/1015467.1015499)

[10] Clos, C. A Study of Non-Blocking Switching Networks. Bell System Technical Journal 32(2) (1953) [https://ieeexplore.ieee.org/document/6770468](https://ieeexplore.ieee.org/document/6770468)

[11] Al-Fares, M. et al. Hedera: Dynamic Flow Scheduling for Data Center Networks. USENIX NSDI (2010) [https://www.usenix.org/legacy/event/nsdi10/tech/full_papers/al-fares.pdf](https://www.usenix.org/legacy/event/nsdi10/tech/full_papers/al-fares.pdf)

[12] Furr, M. Static stability using Availability Zones. AWS Builders' Library (2019) [https://aws.amazon.com/builders-library/static-stability-using-availability-zones/](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/)

[13] Katz, D.; Ward, D. RFC 5880: Bidirectional Forwarding Detection (BFD) (2010) [https://datatracker.ietf.org/doc/html/rfc5880](https://datatracker.ietf.org/doc/html/rfc5880)

[14] Rekhter, Y.; Li, T.; Hares, S. RFC 4271: A Border Gateway Protocol 4 (BGP-4) (2006) [https://datatracker.ietf.org/doc/html/rfc4271](https://datatracker.ietf.org/doc/html/rfc4271)

[15] Little, J. D. C. A Proof for the Queuing Formula: L = λW. Operations Research 9(3) (1961) [https://pubsonline.informs.org/doi/10.1287/opre.9.3.383](https://pubsonline.informs.org/doi/10.1287/opre.9.3.383)

[16] Linux Kernel Documentation. Netfilter Conntrack Sysfs Variables (nf_conntrack-sysctl) (2024) [https://docs.kernel.org/networking/nf_conntrack-sysctl.html](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)

[17] IEEE. IEEE Std 802.1Qbb-2011: Priority-based Flow Control (2011) [https://standards.ieee.org/ieee/802.1Qbb/4361/](https://standards.ieee.org/ieee/802.1Qbb/4361/)

[18] Patarasuk, P.; Yuan, X. Bandwidth Optimal All-reduce Algorithms for Clusters of Workstations. Journal of Parallel and Distributed Computing 69(2) (2009) [https://www.cs.fsu.edu/~xyuan/paper/09jpdc.pdf](https://www.cs.fsu.edu/~xyuan/paper/09jpdc.pdf)

[19] DeepSeek-AI. DeepSeek-V3 Technical Report (2024) [https://arxiv.org/abs/2412.19437](https://arxiv.org/abs/2412.19437)

[20] Zhong, Y. et al. DistServe: Disaggregating Prefill and Decoding for Goodput-optimized Large Language Model Serving. USENIX OSDI (2024) [https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin](https://www.usenix.org/conference/osdi24/presentation/zhong-yinmin)

---

上一篇：[NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md) · [目录](./README.md)

