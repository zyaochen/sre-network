# NET-24｜云原生｜超大规模集群 IPv6-only、双栈迁移与 NAT64/DNS64 排障

> 当容器集群跨越万节点门槛并走向多集群扁平路由时，RFC 1918 的 `10.0.0.0/8` 往往先于端口或控制面算力触顶：按每节点 `/24` 划分 Pod 网段，单个 10,000 节点集群按 2 的幂次对齐需独占 `/10`（4,194,304 地址），整段 `10.0.0.0/8` 至多容纳 4 座互不重叠集群，8 座即产生 2.00 倍缺口，且每节点 64 Pod 下集群 CIDR 有效利用率仅 15.26%。但停留在全量双栈会把 `EndpointSlice`、`kube-proxy` 规则（415,000 翻倍至 830,000）与 eBPF 映射推至两倍；而在迈向内部 IPv6-only 时，Linux 默认 `gc_thresh3 = 1024` 在 350 pps（240.8 Kbps）的 `/64` 扫描下仅 2.93 s 即溢出丢包，Happy Eyeballs v2 的 250 ms 回退会在零报错伪装下将 P99 推高 275% 并向 IPv4 灌入 5 倍流量，有状态 NAT64 默认 240 s 关闭超时则会让单热外部 VIP 滞留 600,000 个端口。
>
> 本篇承接 [NET-01](./01-l2-l3-mtu.md)、[NET-02](./02-ip-routing-ecmp.md)、[NET-14](./14-container-cni.md)、[NET-15](./15-k8s-service-ebpf.md) 与 [NET-23](./23-cluster-dns-xds-storms.md)，拆解 RFC 1918 枯竭算术与双栈税、Linux NDP 溢出与 1280 B 最小 MTU 黑洞、Happy Eyeballs v2 与 DNS64/NAT64/464XLAT 陷阱、边缘双栈 + 内部 IPv6-only 平滑迁移与 NAT64 容量算术，附业界公开实证与 12 项值班 Runbook 清单。全部算例由 `calc/24.py` 复算，公开资料核对于 2026 年 12 月。

## 核心结论

- **RFC 1918 枯竭迫使万节点集群转向 IPv6，但全量双栈只宜作短期过渡态，终态须收敛为「边缘双栈 + 内部 IPv6-only」**。【示意】每节点 `/24` 下，单座万节点集群消耗 2,560,000 个裸 Pod 地址、对齐占 `/10`（4,194,304），`10.0.0.0/8` 仅容 4 座集群 [[2]](https://datatracker.ietf.org/doc/html/rfc1918)；AWS 16 vCPU 机型（8 ENI × 30 IPv4）按原生 ENI 公式上限仅 234 个 Pod，远逊于 IPv6 `/80` 前缀的 $`2^{48}`$ 空间 [[18]](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html)。【示意】5,000 Service / 200,000 端点下，全量双栈使 `EndpointSlice`（5,000 → 10,000）、`iptables` 规则（415,000 → 830,000）与 eBPF 映射（128.0 → 256.0 MiB）全部翻倍 [[15]](https://kubernetes.io/docs/concepts/services-networking/dual-stack/) [[16]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。
- **Linux 默认 NDP 邻居表与无分片 MTU 机制在大二层和严格防火墙下极易成为静默杀手**。Linux 默认 `gc_thresh3 = 1024`，单条 `INCOMPLETE` 项滞留 3.0 s [[3]](https://datatracker.ietf.org/doc/html/rfc4861) [[17]](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)；350 pps（240.8 Kbps）随机扫描 `/64` 仅 2.93 s 即攒满 1,050 条并触发溢出丢包 [[5]](https://datatracker.ietf.org/doc/html/rfc6583)。IPv6 禁止中间分片（最小 MTU 1,280 B），防火墙若误杀 ICMPv6 Type 2（Packet Too Big），大包与 TLS 证书握手将在建连后陷入多轮指数退避重传黑洞（按 RFC 6298 1 s 下限 4–5 次即达 15–31 s）[[1]](https://datatracker.ietf.org/doc/html/rfc8200) [[6]](https://datatracker.ietf.org/doc/html/rfc4443) [[7]](https://datatracker.ietf.org/doc/html/rfc8201)。
- **Happy Eyeballs v2（RFC 8305）会掩盖单栈故障并制造五倍 IPv4 洪峰，排障须靠分栈独立拨测**。【示意】在 20 ms RTT（基线 P99 = 80 ms）双栈服务中，仅 1.0% IPv6 建连黑洞就会让 250 ms 回退把 P99 抬升 275.0% 至 300 ms，同时 HTTP 成功率保持 100.0% [[9]](https://datatracker.ietf.org/doc/html/rfc8305)；若稳态 80% 流量走 IPv6，全断瞬间 IPv4 链路将承受 5.0 倍涌入，且 Happy Eyeballs 对建连后的 PTB 黑洞无法回退。
- **有状态 NAT64 瓶颈常在关闭态端口滞留，缩短超时配连接复用可省 75% 出口 IPv4**。【示意】面对单高频外部 IPv4 VIP（120,000 活跃连接 + 2,500 cps 周转），RFC 6146 默认 240 s 关闭超时（`TCP_TRANS`）会冻结 600,000 个端口，总需求 720,000 端口需 16 个公网 IPv4（70% 水位）；若仅配 4 个 IPv4（硬上限 258,048）将超限 2.79 倍引发静默丢 SYN [[10]](https://datatracker.ietf.org/doc/html/rfc6146)。将超时对齐 60 s 并通过 HTTP/2 复用将新建降至 500 cps 后，总需求降至 150,000 端口，4 个 IPv4 即可安全承载；【示意】集群 40 Gbps / 6.0 Mpps 出向按三区抗单区丢失部署 6 台网关（2/区），稳态 6.67 Gbps、丢区 10.0 Gbps。

本文沿四个网络维度展开：连通与寻址理清 RFC 1918 碎片、IPv6 `/32 → /48 → /64` 规划、DNS64 `64:ff9b::/96` 与 464XLAT；容量与排队建立双栈表项、1,280 B PPS 代价、NDP 扫描放大与 NAT64 端口池四组模型；故障域与收敛剖析 Happy Eyeballs 隐身、PTB 黑洞、DAD 延迟与三区容灾；可观测与排查收口为 12 项值班 Runbook。

![超大规模集群 IPv6 迁移集中在寻址、邻居表、竞速与出口翻译](assets/24-ipv6-dual-stack-nat64-sre/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与排障命令 |
|---|---|---|---|
| 第 1 章 · RFC 1918 枯竭与双栈税 | 为什么万节点集群逃不开 IPv6，又为何不能长期停留在双栈？ | `calc/24.py` Model 1：10/8 仅容 4 个 `/10`、双栈 830k 规则、1280 B 增 18.03% PPS | `kubectl get endpointslices -A`、`cilium bpf lb list` |
| 第 2 章 · NDP 溢出、DAD 与 PTB 黑洞 | 为什么几百 Kbps 扫描能打崩邻居表？为何 `ping6` 通但 TLS 卡死？ | `calc/24.py` Model 2：350 pps 2.93 s 爆表、DAD 拖慢 3×、ICMPv6 Type 2 黑洞 | `ip -6 neigh show`、`dmesg \| grep overflow`、`tcpdump icmp6` |
| 第 3 章 · Happy Eyeballs 与过渡协议 | 为什么监控零报错但 P99 莫名多出 250 ms？DNS64 为何与 DNSSEC 冲突？ | `calc/24.py` Model 3：1% 黑洞推高 P99 275%、5× IPv4 洪峰、RFC 6147 / 6877 | `curl -4/-6 -w`、`dig AAAA`、`delv` |
| 第 4 章 · 迁移架构与 NAT64 算术 | 内部纯 IPv6 如何访问外部 IPv4？NAT64 需要配多少 IPv4 与网关？ | `calc/24.py` Model 4：720k→150k 端口（省 75% IPv4）、三区 6 网关 1.43 GiB 会话表 | `jool session display`、`ss -s`、NAT64 端口池指标 |
| 第 5–6 章 · 公开实证与值班 Runbook | Meta、AWS EKS 与 Cilium 如何落地 IPv6-only？值班按哪 12 步定界？ | Meta 边缘隧道、RFC 6583 / 8305、EKS `/80` 与 Cilium NAT46/64、12 项 Runbook | 12 项量化排障与灰度核查清单 |

---

## 第 1 章 · RFC 1918 地址枯竭算术与双栈 vs IPv6-only 复杂度对照

多数团队评估 IPv6 始于私有 IPv4 枯竭：新节点无 Pod CIDR 可分、云 VPC 子网耗尽，或跨集群打通时 `10.x.0.0/16` 重叠而被迫层层 SNAT。厘清地址枯竭算术与双栈税，是制定迁移路线图的前提。

### 1.1 万节点集群 Pod CIDR 碎片化与云 VPC ENI 瓶颈

RFC 1918 划定了 `10.0.0.0/8`（16,777,216）、`172.16.0.0/12`（1,048,576）与 `192.168.0.0/16`（65,536），总计 17,891,328 个私有 IPv4 地址 [[2]](https://datatracker.ietf.org/doc/html/rfc1918)。在 Kubernetes 中，为实现 BGP 路由聚合（避免向 ToR 灌入数十万条 `/32` 主机路由），节点默认按 `node-cidr-mask-size = 24` 预占 256 个 Pod 地址（参见 [NET-14](./14-container-cni.md)）。以 `calc/24.py` Model 1 核算多座 10,000 节点集群的云区域（算例）：

1. **单集群对齐膨胀**：10,000 节点 × 256 IP = 2,560,000 裸 Pod 地址；按 2 的幂次聚合超出 `/11`（2,097,152），须独占 `/10`（4,194,304 地址）。
2. **两级碎片率**：按每节点稳态 64 Pod 计，单节点 `/24` 利用率仅 $`64 / 256 = 25.0\%`$；全集群 640,000 活跃 Pod 仅占 `/10` 的 15.26%，近 85% 空间被静态冻结。
3. **跨集群击穿 `10.0.0.0/8`**：整段 `10.0.0.0/8` 至多切出 4 座互不重叠的 `/10` 集群（未扣宿主机、Service 与 VIP 网段）；扩至 8 座集群需求达 33,554,432 地址，为 `10.0.0.0/8` 的 2.00 倍。
4. **云 VPC ENI 槽位上限**：在 AWS EKS 等 ENI 模式下，16 vCPU 机型（如 `m5.4xlarge` / `c5.4xlarge`，8 ENI × 30 IPv4）按原生 ENI 公式 $`8 \times (30 - 1) + 2`$ 至多跑 234 个 Pod（托管节点组在 `< 30 vCPU` 下默认进一步限 110 个）；切至 IPv6 模式后，主 ENI 绑定单段 `/80` 前缀即可提供 $`2^{48} = 281{,}474{,}976{,}710{,}656`$ 个地址，彻底解除单机密度与子网天花板 [[18]](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html)。

转向 IPv6 后，一段 `/32` 企业前缀按 `/48` 划分可容 $`2^{16} = 65{,}536`$ 座集群，每座 `/48` 再按 `/64` 划分可容 65,536 台节点，全网仍可干净按区域 `/40`、集群 `/48` 与节点 `/64` 三级聚合。

### 1.2 双栈（Dual-Stack）vs 单栈 IPv6-only 的控制面与数据面税

Kubernetes 1.23+ 支持 IPv4/IPv6 Dual-Stack（KEP-563）：Pod 同时获得双族地址，Service 支持 `PreferDualStack` / `RequireDualStack` [[15]](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)。但在 10,000 节点、200,000 Pod、5,000 Service（40 端点/服务）、单节点 500,000 活跃流基准下（`calc/24.py` Model 1），长期停留在双栈会背负沉重状态税：

| 维度（10,000 节点 / 200,000 Pod / 5,000 Service 算例） | 纯 IPv4 | 全量 IPv4/IPv6 双栈 | 边缘双栈 + 内部 IPv6-only |
|---|---|---|---|
| `10.0.0.0/8` 扁平 `/10` 集群上限 | 4 座（8 座需 2.00× 空间） | 仍受 IPv4 CIDR 制约 | 摆脱 RFC 1918（`/32` 容 65,536 个 `/48`） |
| Kubernetes `EndpointSlice` 数量 / 端点条目 | 5,000 片 / 200,000 条 | 10,000 片 / 400,000 条（2.0×） | 5,000 片 / 200,000 条（1.0×） |
| `kube-proxy` 规则总量（~3/Svc + 2/EP） | 415,000 条 `iptables` | 830,000 条（`iptables` + `ip6tables`） | 415,000 条 `ip6tables`（或 eBPF 旁路） |
| 节点 `nf_conntrack` 活跃表项 / Slab 内存 | 500,000 条 / 152.59 MiB | 750,000 条 / 228.88 MiB（1.5×） | 500,000 条 / 152.59 MiB（1.0×） |
| Cilium eBPF 服务与连接跟踪映射内存 | 128.0 MiB（单族映射） | 256.0 MiB（v4 + v6 双套映射） | 128.0 MiB（单族映射） |
| 安全策略、监控与排障状态面 | 单栈策略 | 双栈 ACL 漂移 + Happy Eyeballs 掩盖 | 内部单栈统一，边缘集中处理双栈 |

![单栈 IPv6-only 免除双栈两倍控制面与表项税](assets/24-ipv6-dual-stack-nat64-sre/fig-02.svg)

全量双栈的四大成本：
1. **API Server Watch 与规则翻倍**：KEP-563 将 `EndpointSlice` 按 `AddressType` 拆分为 `IPv4` 与 `IPv6` 对象，切片数、etcd 体积与万节点 Watch 扇出全翻倍；`kube-proxy` 需分别刷新 415,000 行 `iptables` 与 `ip6tables`（总计 830,000 条），加剧同步抖动（参见 [NET-15](./15-k8s-service-ebpf.md)）。
2. **eBPF 映射与连接跟踪扩容**：即便改用 Cilium eBPF 旁路，内核仍需维护 `cilium_ct4_global`/`ct6` 与 `lb4`/`lb6` 两套映射（256.0 MiB）[[16]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)；双栈探活与竞速探测会把活跃连接跟踪条目抬高约 50%（500,000 → 750,000 条，228.88 MiB）。
3. **双栈安全策略漂移**：存量防火墙、安全组与 `NetworkPolicy` 极易漏配 IPv6 拒绝项或在加固 IPv6 时误杀 ICMPv6，令同一服务在两个地址族呈现出不同安全边界。
4. **未解除 IPv4 枯竭**：只要 Pod 仍须持有可路由 IPv4，全量双栈无法缓解 RFC 1918 缺口，仅宜作短期迁移桥梁。

### 1.3 IPv6 头部开销与 1,280 字节最小 MTU 的 PPS 代价

IPv6 固定 L3 头部从 IPv4 的 20 B 增至 40 B（RFC 8200 取消头部校验和与路由器分片字段）[[1]](https://datatracker.ietf.org/doc/html/rfc8200)。以 1,500 B 以太网 MTU（加 38 B 二层封装线上共 1,538 B）与 20 B TCP 头核算 10 Gbps 净载荷（`calc/24.py` Model 1）：

- **IPv4（MTU 1,500 B）**：MSS = 1,460 B，效率 94.93%，10 Gbps 需 856,164.4 pps。
- **IPv6（MTU 1,500 B）**：MSS = 1,440 B，效率 93.63%（仅降 1.30 pp），10 Gbps 需 868,055.6 pps（仅增 1.39%）。
- **IPv6 最小 MTU（1,280 B）**：MSS 跌至 1,220 B，效率 92.56%，10 Gbps 需 1,024,590.2 pps——较 IPv6 1,500 B 增 18.03%，较 IPv4 1,500 B 增 19.67%。

因此在数据中心 1,500 B / 9,000 B 链路上 IPv6 头部税可忽略；但切忌为绕开黑洞把全集群 MTU 粗暴压低至 1,280 B，否则会给软件转发面与 NAT64 凭空增加近两成 PPS 算力负担。高吞吐集群还可开启 Cilium `--enable-ipv6-big-tcp`（GSO/GRO 单包突破 64 KiB 至 192 KiB），大流下反而降低 CPU 每比特开销。

调用仓库脚本即可核验第 1 章全部数字：

```bash
$ python3 calc/24.py --selftest
SELFTEST PASS: all 4 NET-24 models verified.
```

---

## 第 2 章 · Linux IPv6 邻居发现（NDP）、DAD 延迟与 1280 字节 MTU 黑洞

IPv6 用基于 ICMPv6 组播的邻居发现协议（NDP，RFC 4861）取代 ARP [[3]](https://datatracker.ietf.org/doc/html/rfc4861)，并彻底取消中间路由器分片（RFC 8200）[[1]](https://datatracker.ietf.org/doc/html/rfc8200)。这两项设计在大型集群与严格安全组环境中构成了最高频的内核故障面。

### 2.1 Linux NDP 邻居表 `gc_thresh1/2/3` 溢出与 RFC 6583 扫描放大

IPv6 通过 ICMPv6 邻居请求（NS，Type 135）发往被请求节点组播地址（`ff02::1:ffXX:XXXX`）与邻居通告（NA，Type 136）维护地址到 MAC 的映射。Linux `net.ipv6.neigh.default.*` 以三个阈值管理缓存垃圾回收 [[17]](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)：

- **`gc_thresh1`（默认 128）**：低于此值不触发回收。
- **`gc_thresh2`（默认 512）**：软上限，超标 5 秒后异步清理 `STALE` 项。
- **`gc_thresh3`（默认 1,024）**：硬上限，触顶时同步强制回收，仍无空槽即返 `-ENOBUFS` 并打日志 `neighbour: ndisc_cache: neighbor table overflow!` 直接丢包。

第一类是扁平大二层工作集自然溢出：【示意】若宿主机或网关位于含 1,600 个活跃 IPv6 邻居的共享二层域内，默认 1,024 硬上限使 36.0% 活跃工作集无法常驻缓存，邻居表陷入持续淘汰、重发 NS 与随机 `-ENOBUFS` 丢包的抖动循环。

第二类更具破坏性——RFC 6583 定义的直连 `/64` 扫描放大耗尽攻击 [[5]](https://datatracker.ietf.org/doc/html/rfc6583)。标准接入子网 `/64` 含 $`2^{64}`$ 个地址，绝大多数处于未分配状态。当路由器或宿主机向直连 `/64` 内未分配地址发包时，内核必须创建 `INCOMPLETE` 表项，并按 `mcast_solicit`（默认 3 次）与 `retrans_time_ms`（默认 1,000 ms）每秒发一次组播 NS，3 次无应答才转入 `FAILED`。单条探测锁槽时长为：

$$T_{\text{hold}} = \text{mcast\_solicit} \times \text{retrans\_time} = 3 \times 1.0\text{ s} = 3.0\text{ s}$$

根据利特尔定律，只要恶意扫描器、错误配置的监控脚本或失控容器以速率 $`\lambda_{\text{scan}}`$（单位 pps）向直连 `/64` 的随机不存在地址发包，稳态并发占用的 `INCOMPLETE` 条目数即为：

$$N_{\text{incomplete}} = \lambda_{\text{scan}} \times T_{\text{hold}}$$

按 `calc/24.py` Model 2 复算，仅需 $`\lceil 1024 / 3.0 \rceil = 342\text{ pps}`$ 即可在稳态下击穿 Linux 默认硬上限 1,024。不同探测速率下的资源消耗与放大倍数如下表与图 3 所示（按每探测包 86 字节以太网帧估算）：

| 随机扫描速率（【示意】pps） | 探测带宽（Kbps） | 并发 `INCOMPLETE` 条目（× 3.0 s） | 组播 NS 放大速率（pps） | 击穿默认 1,024 耗时 | 是否击穿默认 1,024 | 是否击穿调优 8,192 |
|---|---|---|---|---|---|---|
| 100 | 68.8 | 300 | 300 | 安全 | 否 | 否 |
| 350 | 240.8 | 1,050 | 1,050 | 2.93 s | 是 | 否 |
| 500 | 344.0 | 1,500 | 1,500 | 2.05 s | 是 | 否 |
| 1,500 | 1,032.0 | 4,500 | 4,500 | 0.68 s | 是 | 否 |
| 3,000 | 2,064.0 | 9,000 | 9,000 | 0.34 s | 是 | 是 |

![350 pps 扫描三秒内打爆 Linux 默认 NDP 邻居表](assets/24-ipv6-dual-stack-nat64-sre/fig-03.svg)

图 3 揭示了两个极具警示意义的数字：仅 240.8 Kbps（350 pps）的微弱探测流——在 10G/25G 网卡利用率图表上连一条像素毛刺都看不到——就能在 2.93 s 内填满默认 NDP 缓存并引发同一二层域内所有正常邻居的 `-ENOBUFS` 连带丢包，同时产生 3 倍（1,050 pps）的组播 NS 噪音；而即便将 `gc_thresh3` 调高至 8,192（基础 `struct neighbour` 约占 4.00 MiB，按收紧至每条未完成项至多缓存 3 个 1,500 B 未决报文计，已达 39.16 MiB 内核内存；若放任 Linux 3.3+ 默认 `unres_qlen_bytes` 约 208 KiB / `unres_qlen` 默认 101 包不收紧，最坏内存放大将更高），也只需 2.06 Mbps（3,000 pps）扫描就能再次击穿 [[5]](https://datatracker.ietf.org/doc/html/rfc6583) [[17]](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)。

因此，根治 NDP 缓存耗尽不能只靠无限拔高 `gc_thresh3`，必须组合四道防线：
1. **宿主机与网关分级调优**：将大网段节点 `gc_thresh1/2/3` 调至 `1024 / 4096 / 8192`（或按实际邻居上限 2 倍留裕），同时通过 `unres_qlen_bytes`（Linux 3.3+ 起已取代废弃的 `unres_qlen`，推荐收紧至 `16384–65536` 字节）防止未决队列耗尽内核 Slab [[17]](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)。
2. **路由器互联采用 RFC 6164 `/127` 点对点前缀**：ToR 与 Spine、宿主机 BGP 对等体链路严禁配 `/64`，改用 `/127`（仅 2 个主机地址）从根源消灭直连扫描空间 [[8]](https://datatracker.ietf.org/doc/html/rfc6164)。
3. **容器网络采用三层路由 `/128` 替代扁平大二层**：在 Cilium、Calico BGP 或云 ENI 路由模式下，宿主机对 Pod 采用点对点 veth 与静态邻居/路由转发，避免将上万个 Pod 暴露在同一广播/组播二层域内。
4. **入口边缘按 RFC 6583 丢弃未分配路由与限速 NS**：在边界网关为节点未用前缀配置黑洞汇总路由或启用精确主机路由注入，并对发往未知主机的 NDP 解析触发速率实施硬件 CoPP 限速 [[5]](https://datatracker.ietf.org/doc/html/rfc6583)。

### 2.2 SLAAC 重复地址检测（DAD）引发的容器冷启动延迟与 `EADDRNOTAVAIL`

SLAAC（RFC 4862）规定新单播 IPv6 地址启用前须进入 `tentative` 状态，发送 `dad_transmits`（默认 1 次）源为 `::` 的 NS 并等待 `retrans_time_ms`（1,000 ms）无冲突后才转为 `preferred` [[4]](https://datatracker.ietf.org/doc/html/rfc4862)。

【示意】在 Kubernetes 弹性伸缩中，容器网络命名空间到进程监听通常仅需 500 ms。若未关闭 DAD，1,000 ms 试探窗会把 Pod 就绪时长拉长至 1,500 ms（慢 3.00 倍，见 `calc/24.py` Model 2）；若进程在 500 ms 抢先调用 `bind()` / `connect()`，内核因地址尚处 `tentative` 态直接返 `EADDRNOTAVAIL` 引发 `CrashLoopBackOff`。点对点容器 veth 由 IPAM 保证唯一性，应由 CNI 经 Netlink 附带 `IFA_F_NODAD`（或同时设 `net.ipv6.conf.all.accept_dad = 0` 与 `eth0.accept_dad = 0`，因 Linux 取 `max(all, dev)` 生效；亦可设 `dad_transmits = 0`）[[17]](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)，将 DAD 延迟压至 0 ms。

### 2.3 IPv6 无分片路径、1,280 字节最小 MTU 与 ICMPv6 Type 2 黑洞

RFC 8200 明确规定两项铁律：IPv6 链路最小 MTU 为 1,280 字节，且中间路由器严禁分片——分片只能由源端主机完成 [[1]](https://datatracker.ietf.org/doc/html/rfc8200)。当 1,500 B 报文途经更小 MTU 的隧道链路（如 VXLAN、IPsec/WireGuard 或跨云专线，乃至回退 1,280 B）时，路由器丢弃该包并回发 ICMPv6 Type 2（Packet Too Big，PTB）携带下一跳 MTU [[6]](https://datatracker.ietf.org/doc/html/rfc4443)；源端经 PMTUD（RFC 8201）更新路由缓存（`ip -6 route get <dst>` 可见 `mtu` 与 `expires`）后缩小分段重传 [[7]](https://datatracker.ietf.org/doc/html/rfc8201)。

生产中最常见的 IPv6 黑洞源于沿用 IPv4 时代「全禁 ICMP」的安全组习惯，把全部 ICMPv6 入向规则一并 `DROP`：

![ICMPv6 过大报文遭丢弃让大包在握手后陷入静默黑洞](assets/24-ipv6-dual-stack-nat64-sre/fig-04.svg)

如图 4 所示，ICMPv6 PTB 黑洞的症状极具迷惑性：
1. **小包探活 100% 绿灯**：`ping6`（默认 64 B）、DNS 查询、TCP 三次握手（SYN/SYN-ACK 约 60–80 B）乃至 HTTP 简短健康检查 `GET /healthz` 全部远小于 1,280 B，一路畅通无阻。
2. **大包与 TLS 握手瞬间假死**：一旦进入 TLS 1.3 ServerHello + 证书链（通常 1,500–4,000 B）或业务返回超过 1,400 B 的 JSON 载荷，服务端发出的满载分段撞上中间隧道网关被丢弃，网关回发的 ICMPv6 Type 2 PTB 又被边界防火墙无情吞掉。
3. **重传陷入多轮退避超时且无法触发 Happy Eyeballs 回退**：服务端既收不到 ACK 也收不到 PTB，只能按原始 1,440 B MSS 反复执行指数退避重传（按 RFC 6298 §2.4 规定的 1 s 最小 RTO 下限，依次为 1 s、2 s、4 s、8 s、16 s，4 次重传耗时 15 s、5 次达 31 s，见 `calc/24.py` Model 3；Linux 内核采用 `TCP_RTO_MIN = 200 ms`，20 ms RTT 下 4–5 次重传约 3.3–6.8 s、6–7 次达 14–30 s，同样远超常规 RPC 超时）直到连接超时断开。由于 TCP 三次握手早已完成，客户端的 Happy Eyeballs 竞速已经结束，绝不会再回退到 IPv4 [[9]](https://datatracker.ietf.org/doc/html/rfc8305)。

此外，在多节点 Anycast / ECMP 负载均衡器后方还存在「PTB 哈希错位」陷阱：中间路由器发回的 ICMPv6 PTB 报文仅包含原始 IPv6 头部与部分内层载荷，若四层负载均衡器仅按外层源/目的 IPv6（而非解包提取内层五元组）做 ECMP 哈希，PTB 报文就会被送到一台并未承载该 TCP 连接的后端机器并被静默丢弃，制造与防火墙拦截完全等价的 PMTUD 黑洞。

生产级防护必须同时落实三条规则：安全组与边界 ACL 必须无条件放行 ICMPv6 Type 1（Destination Unreachable）、Type 2（Packet Too Big）、Type 3（Time Exceeded）、Type 4（Parameter Problem）及链路本地 NDP Type 133–136 [[6]](https://datatracker.ietf.org/doc/html/rfc4443)；在 Overlay 隧道与公网边界网关上部署 TCP MSS Clamping（或开启 RFC 4821 / Linux `net.ipv4.tcp_mtu_probing = 1` 对应的封包层 PLPMTUD）；Anycast 四层均衡器须开启基于内层五元组的 ICMPv6 PTB 定向转发。

---

## 第 3 章 · 端到端连接竞速与过渡协议陷阱：Happy Eyeballs v2、DNS64、NAT64 与 464XLAT

即便底层寻址、邻居缓存与路径 MTU 全部畅通，只要集群尚处双栈过渡期，或 IPv6-only 集群仍需访问外部 IPv4 服务，客户端竞速算法与协议翻译网关之间就会产生反直觉的故障模式。

### 3.1 Happy Eyeballs v2（RFC 8305）：250 ms 竞速如何掩盖单栈故障并拉爆 P99

为避免双栈客户端在 IPv6 中断时遭遇漫长串行超时（如 Linux 默认 `tcp_syn_retries = 6` 耗时 63 s 或 3,000 ms 建连超时），RFC 8305 定义了 Happy Eyeballs v2，已内置于主流浏览器与现代 `curl`（Go `net.Dialer` 则实现 RFC 6555 Fast Fallback，默认 `FallbackDelay = 300 ms`）[[9]](https://datatracker.ietf.org/doc/html/rfc8305)。其两个核心计时器为：

1. **DNS 解析延迟（50 ms）**：并发查询 `AAAA` 与 `A`；若 `A` 先到则等待至多 50 ms 盼望 `AAAA` 抵达。
2. **连接尝试延迟（推荐 250 ms，范围 100 ms – 2 s）**：首选 IPv6 发 SYN；250 ms 内未获 SYN-ACK 则并发向备选 IPv4 发第二个 SYN，先建连者胜出并关闭另一路。

以 `calc/24.py` Model 3 构造【示意】简化双态混合模型（RTT = 20 ms 的双栈 RPC 服务，健康建连 TCP 3WHS + TLS 1.3 = 40 ms，基线 P50 = 50 ms、P95 = 70 ms、P99 = 80 ms，故障请求叠加 250 ms 移至 300 ms），当 IPv6 建连静默黑洞比例 $`f`$ 从 0% 升至 100% 时，观测指标呈现「绿灯悬崖」：

| IPv6 静默黑洞比例 $`f`$（【示意】） | HTTP 成功率 | 均值建连耗时（ms） | 端到端 P50（ms） | 端到端 P95（ms） | 端到端 P99（ms） | P99 相对 80 ms 膨胀 |
|---|---|---|---|---|---|---|
| 0.0%（健康基线） | 100.0% | 40.0 | 50.0 | 70.0 | 80.0 | +0.0% |
| 0.5% | 100.0% | 41.2 | 50.0 | 70.0 | 80.0 | +0.0% |
| 1.0% | 100.0% | 42.5 | 50.0 | 70.0 | 300.0 | +275.0% |
| 5.0% | 100.0% | 52.5 | 50.0 | 300.0 | 300.0 | +275.0% |
| 20.0% | 100.0% | 90.0 | 50.0 | 300.0 | 300.0 | +275.0% |
| 50.0% | 100.0% | 165.0 | 300.0 | 300.0 | 300.0 | +275.0% |
| 100.0%（IPv6 全断） | 100.0% | 290.0 | 300.0 | 300.0 | 300.0 | +275.0% |

![Happy Eyeballs 250 ms 回退在百分百绿灯下推高 P99 275%](assets/24-ipv6-dual-stack-nat64-sre/fig-05.svg)

这组量化结果揭示了三类典型的双栈值班盲区：
1. **错误率告警完全失明，P99 率先阶跃**：哪怕 IPv6 全网黑洞达到 100%，HTTP 5xx 与建连失败率仍保持 0.0%；均值建连耗时从 40 ms 暴增至 290 ms（+625.0%）。更隐蔽的是局部故障：当仅有 1.0% 的节点或可用区出现 IPv6 黑洞时，P50（50 ms）与均值（42.5 ms）几乎纹丝不动，唯有 P99 陡然跃升 275.0% 至 300 ms；若运维只盯平均延迟与错误率，这起单栈退化可以静默潜伏数周。
2. **遗留串行客户端遭受十倍重创**：在混合语言微服务集群中，浏览器与 Go 服务因内置 Happy Eyeballs 仅多付 250 ms，但未实现并发竞速的旧版 Python/Java 客户端（若设 3,000 ms 连接超时）在 IPv6 中断时端到端延迟飙升至 3,050 ms，直接击穿上游 1,000 ms RPC 超时预算并爆发局部 504，令排障人员误以为是特定语言 SDK 的 Bug。
3. **单栈全断引发 IPv4 备用链路 5 倍洪峰**：假设双栈服务在稳态下有 80% 流量走 IPv6、20% 走 IPv4；一旦 IPv6 全面中断，所有双栈客户端在 250 ms 后无缝倾泻向 IPv4，令原本仅按 20% 负载配容的遗留 IPv4 负载均衡器、SNAT 网关或防火墙瞬间承受 $`100\% / 20\% = 5.0\times`$ 流量冲击，把原本「被 Happy Eyeballs 遮蔽的小毛病」瞬间引爆为双栈全灭的一级事故。

因此，所有双栈服务必须配置强制单栈探针（如 Prometheus Blackbox Exporter 分别配置 `preferred_ip_protocol: ip6` 与 `ip4` 且 `ip_protocol_fallback: false`），并持续监控 IPv6 流量占比突变与建连耗时直方图中的 250 ms / 300 ms 异常次峰。

### 3.2 DNS64（RFC 6147）与有状态 NAT64（RFC 6146）及 464XLAT（RFC 6877）的机制与冲突面

当集群内部彻底取消 IPv4、演进为 IPv6-only 之后，工作负载依然不可避免地需要访问仅支持 IPv4 的外部 SaaS、支付接口、镜像仓库或遗留合作伙伴 API。标准解决方案由三项协同 RFC 构成：

1. **地址映射前缀（RFC 6052）**：IETF 保留了知名翻译前缀 `64:ff9b::/96`（Well-Known Prefix，WKP），将任意 32 位公网 IPv4 地址直接嵌入低 32 位（例如 `198.51.100.10` 映射为 `64:ff9b::c633:640a` 或可读形式 `64:ff9b::198.51.100.10`）[[12]](https://datatracker.ietf.org/doc/html/rfc6052)。需要注意 RFC 6052 禁止将 RFC 1918 私有 IPv4 嵌入 `64:ff9b::/96`；若需翻译私有 IPv4 遗留系统，须改用网络专属前缀（NSP，如组织自留的 `/96` 或 RFC 8215 规定的本地翻译前缀 `64:ff9b:1::/48`）。
2. **DNS64 合成解析（RFC 6147）**：IPv6-only Pod 向集群 CoreDNS（启用 `dns64` 插件 [[20]](https://coredns.io/plugins/dns64/)）查询外部域名的 `AAAA` 记录。若目标域名本身已有原生 `AAAA` 记录，DNS64 原样返回（走原生 IPv6 直连，零翻译开销）；若目标域名返回 `NODATA`（仅有 IPv4），DNS64 立即向权威侧发起一次额外 `A` 查询，将返回的 IPv4 地址拼接上 `64:ff9b::/96` 合成伪 `AAAA` 记录返回给 Pod [[11]](https://datatracker.ietf.org/doc/html/rfc6147)。
3. **有状态 NAT64 协议翻译（RFC 6146）**：集群路由表将发往 `64:ff9b::/96` 的全部 IPv6 流量引向有状态 NAT64 网关池（如 Linux 内核态 Jool、独立双栈网关节点上 `lb-only` 模式的 Cilium NAT46/64 或云厂商 NAT64 网关）[[10]](https://datatracker.ietf.org/doc/html/rfc6146) [[16]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。网关剥离 `64:ff9b::/96` 提取真实目的 IPv4，同时从出口 IPv4 池分配 `(pool_v4, mapped_port)`，在绑定信息库（BIB，Binding Information Base）与会话表（Session Table）中记录映射关系，执行 IPv6↔IPv4 头部与 ICMPv6↔ICMPv4 翻译并重算传输层校验和（L4 伪首部变化）。

然而，DNS64 + NAT64 组合在生产落地中有三个极易踩中的协议级陷阱：

- **陷阱一：DNS64 与 DNSSEC 校验的天然冲突**。由于 DNS64 合成的 `AAAA` 记录并非由权威域名服务器签发，不存在合法的 `RRSIG` 签名。当 Pod 内运行开启了本地 DNSSEC 校验的 Stub Resolver（如带 `DO=1` 且要求本地验签的 `systemd-resolved` 或安全代理）时，解析器会因签名缺失或伪造直接判定该合成记录为 `BOGUS` 并返回 `SERVFAIL` [[11]](https://datatracker.ietf.org/doc/html/rfc6147)。标准解法有两条：一是由支持 DNSSEC-aware DNS64 的校验型递归器（如 Unbound/BIND9；注意 CoreDNS 内置 `dns64` 插件目前仅实现基础合成、不支持 RFC 6147 §3 DNSSEC 感知 [[20]](https://coredns.io/plugins/dns64/)）完成上游验签后再向受信任内部客户端返回合成记录；二是客户端通过 RFC 7050（查询 `ipv4only.arpa.`）自动发现网络中的 `PREF64` 前缀，在本地验签原生 `A` 记录后自行完成地址合成 [[14]](https://datatracker.ietf.org/doc/html/rfc7050)。
- **陷阱二：未缓存 IPv4-only 域名的 2 倍上游 DNS 放大**。按 `calc/24.py` Model 4（【示意】），每次未命中缓存的 IPv4-only 外部域名查询都必须顺序经历「查 `AAAA` → 得 `NODATA` → 查 `A`」两轮上游查询；20,000 QPS 的未缓存外部解析会在上游产生 40,000 QPS（2.0×）请求与额外一轮 RTT。因此 CoreDNS 启用 `dns64` 时必须保留合理正负缓存（RFC 2308）与 `NodeLocal DNSCache`（参见 [NET-23](./23-cluster-dns-xds-storms.md)）。
- **陷阱三：硬编码 IPv4 字面量与老旧协议穿透失败，须用 464XLAT（RFC 6877）兜底**。不经 DNS 而直连 IPv4 字面量（如硬编码 `169.254.169.254`、老旧数据库驱动或裸 IP 白名单）的进程在纯 IPv6-only Pod 中会直接报错 `ENETUNREACH`。此时须引入 464XLAT（RFC 6877）[[13]](https://datatracker.ietf.org/doc/html/rfc6877)：在宿主机或 DaemonSet 部署无状态翻译器 CLAT（RFC 7915 SIIT），为容器提供本地私有 IPv4（如 `192.0.0.0/29`）并将出向 IPv4 无状态转译为目的 `64:ff9b::<dst_v4>` 的 IPv6 报文，再由集群出口有状态 NAT64（PLAT）还原为公网 IPv4，在不污染底层纯 IPv6 路由的前提下兼容少量遗留镜像。

---

## 第 4 章 · 超大规模集群平滑迁移架构与 NAT64 容量算术

将数千至上万节点的云原生集群从纯 IPv4 迁至 IPv6-only，既需要清晰划分双栈边界，更需要对出口 NAT64 端口池、会话表内存与跨可用区容灾建立定量算术。

### 4.1 有状态 NAT64 端口池容量算术：为什么 4 个 IPv4 会超限 2.79 倍

有状态 NAT64 网关在流量高峰期最常引爆的故障，通常不是 CPU 或网卡带宽打满，而是针对单一高频外部 IPv4 VIP 的端口池枯竭。

按照 RFC 6146 §3.5 规范，每个出口公网 IPv4 地址可用的动态源端口范围（1024–65535）为 $`P_{\text{usable}} = 64{,}512`$ 个；为防止随机端口分配在高占用率下发生哈希碰撞激增与突发吸干，生产水位应控制在 70% 以内，即每公网 IPv4 有效安全端口数为：

$$P_{\text{safe}} = \lfloor 64{,}512 \times 0.70 \rfloor = 45{,}158\text{ 端口/IPv4}$$

关键在于，NAT64 对同一目的 `(dst_v4, dst_port)` 的唯一并发五元组要求每个活跃连接与尚未释放的关闭态连接都必须独占一个 `(pool_v4, mapped_port)` 槽位（而在 RFC 6146 严格端点无关映射 EIM 模式下，甚至跨不同目的地也受限于 BIB 端口独占）[[10]](https://datatracker.ietf.org/doc/html/rfc6146)。由利特尔定律，面向单个高频外部 IPv4 SaaS VIP（例如某对象存储、短信或支付网关 `dst_v4:443`）的总端口占用等于「稳态活跃长连接数」加上「新建速率 × 关闭保持超时」：

$$P_{\text{total}} = C_{\text{active}} + \lambda_{\text{churn}} \times T_{\text{trans}}$$

RFC 6146 §3.5.2.2 规定的默认 TCP 关闭过渡超时 `TCP_TRANS` 长达 4 分钟（240 s），已建立空闲超时 `TCP_EST` 长达 2 小时（7,200 s）[[10]](https://datatracker.ietf.org/doc/html/rfc6146)。现以 `calc/24.py` Model 4 构造【示意】万节点集群算例：全集群 200,000 个 Pod 同时对某一核心外部 IPv4 SaaS VIP 保持 $`C_{\text{active}} = 120{,}000`$ 条活跃连接，且因部分服务未复用短连接，每秒产生 $`\lambda_{\text{churn}} = 2{,}500\text{ cps}`$ 的新建/关闭周转：

| 配置演进方案（【示意】单一高频外部 IPv4 VIP，活跃 120,000 连接） | 新建速率（cps） | 关闭超时 $`T_{\text{trans}}`$ | 滞留端口数 | 总端口需求 | 100% 理论最少 IPv4 | 70% 安全水位所需 IPv4 |
|---|---|---|---|---|---|---|
| 基线：短连接 + RFC 6146 默认超时 | 2,500 | 240 s | 600,000 | 720,000 | 12 个 | 16 个 |
| 调优超时：对齐 Linux `TIME_WAIT` | 2,500 | 60 s | 150,000 | 270,000 | 5 个 | 6 个 |
| 连接池 + 60 s：HTTP/2 Keep-Alive 降 5× | 500 | 60 s | 30,000 | 150,000 | 3 个 | 4 个 |

![缩短 NAT64 关闭超时配连接复用可省 75% 出口 IPv4 池](assets/24-ipv6-dual-stack-nat64-sre/fig-06.svg)

这组算术清晰地展示了 NAT64 端口枯竭的成因与治本杠杆：
1. **滞留端口占总需求的 83.3%**：在基线配置下，真正干活的活跃连接只占 120,000 个端口，而躺在 240 s `TCP_TRANS` 冷却队列里的「幽灵连接」吞噬了整整 600,000 个端口。如果运维仅凭经验为网关配了 4 个公网 IPv4（硬上限仅 $`4 \times 64{,}512 = 258{,}048`$ 个端口），面对 720,000 端口需求将超限 2.79 倍，网关因端口分配失败直接静默丢弃新 TCP SYN，业务侧表现为毫无规律的偶发连接超时。
2. **调优 `TCP_TRANS` + 复用长连接可节省 75% 出口 IPv4**：仅将 NAT64 关闭态超时从 240 s 对齐为 Linux 标准 `TIME_WAIT` 的 60 s（前提是确认外网高延迟路径无跨 60 s 迷途老包风险），滞留端口即骤降 75% 至 150,000 个，所需安全 IPv4 从 16 个压减至 6 个；进一步在应用侧或出口 Egress Proxy 启用 HTTP/2 / HTTP/1.1 Keep-Alive 连接复用，把短连接周转压低 5 倍至 500 cps，总端口需求跌至 150,000 个，4 个公网 IPv4 即可在 70% 安全水位内轻松承载（较基线节省 75.0% IPv4 池）。
3. **谨防单 IPv4 池内的哈希偏斜**：若多个 NAT64 网关节点独立维护各自的静态 IPv4 子池（而非共享动态端口块），则必须确保上游 ECMP 哈希能将发往同一热 VIP 的内部源 IPv6 均匀分散至全部网关，并按单台网关独立核算端口水位，避免局部节点率先耗尽。

### 4.2 集群级 NAT64 网关池 Sizing 与会话表内存核算

除端口池外，集中式或分布式 NAT64 网关池还需同步核算带宽、包转发速率（PPS）、内核会话表内存与跨可用区容灾余量。继续沿用 `calc/24.py` Model 4 对万节点集群 IPv6→IPv4 总出向流量进行容量核算（算例）：

- **总出向需求**：峰值 40.0 Gbps、6.0 Mpps（平均包长约 833 B），跨全部外部目的地的总并发 NAT64 会话数 3,000,000 条。
- **单网关安全吞吐标定**：一台 16 vCPU 软件态/XDP NAT64 网关（如 Jool 或 Cilium eBPF NAT64 L4LB）在 60% 稳态 CPU 水位下的安全线速定为 10.0 Gbps / 1.5 Mpps。按裸峰值计算最少需 $`\max(\lceil 40/10 \rceil, \lceil 6.0/1.5 \rceil) = 4`$ 台活跃网关。
- **三可用区抗单区丢失（N-AZ 冗余）**：按 [NET-12](./12-multi-dc-ha.md) 与 [NET-22](./22-network-arithmetic.md) 的多区容量法则，要在一整个可用区（AZ）失联时剩余 2 个可用区仍能以安全水位吃下 100% 流量，每个可用区须部署 $`\lceil 4 / (3 - 1) \rceil = 2`$ 台网关，全集群共 6 台。稳态下每台承载 6.67 Gbps（利用率 66.7%），丢掉一整区后剩余 4 台每台平滑接管 10.00 Gbps（仍处于安全上限内）。
- **会话表与 BIB 内存核算**：按每条有状态 NAT64 会话（含 BIB 索引、五元组哈希链与计时器元数据）占用约 512 B 估算，全集群 3,000,000 条会话总内存占用为 1.43 GiB；分片平摊到 6 台网关后每台仅占 244.14 MiB，远低于宿主机内存瓶颈。真正需要提防的是 `conntrack` 或 NAT64 会话表上限参数未随规模上调（默认常仅 65,536 或 262,144 条），一旦触顶即触发新流丢弃。

### 4.3 边缘双栈 + 内部 IPv6-only 目标架构与灰度切流保护

综合第 1–4 章的定量分析，超大规模集群演进的理想目标架构如图 7 所示：

![边缘双栈叠加内部 IPv6-only 与三区 NAT64 实现平滑演进](assets/24-ipv6-dual-stack-nat64-sre/fig-07.svg)

该架构通过四层职责分离，同时兼顾外部兼容性与内部极简性：
1. **外部入口由边缘双栈 L4/L7 LB 统一终结**：所有公网 VIP 同时发布 `A` 与 `AAAA` 记录，由边缘四层（如 LVS/Katran/Cilium XDP NAT46）与七层网关（Envoy/Nginx）接收外部 IPv4 与 IPv6 流量，终结 TLS 后统一经纯 IPv6 回源至集群内部 Pod。业务团队无需在内部维护任何 IPv4 规则，即可无缝服务全球双栈用户。
2. **集群内部彻底收敛为单栈 IPv6-only**：Pod、Service、Node 与底层 Clos BGP Underlay 均运行单栈 IPv6（`/48` 集群、`/64` 节点、`IFA_F_NODAD`、路由器互联 `/127`），彻底剥离双栈带来的 2 倍 `EndpointSlice`、`iptables` 规则与 eBPF 映射税，并消除双栈安全策略漂移。
3. **对外遗留 IPv4 经 CoreDNS DNS64 + 三区 NAT64 池集中收敛**：内部 Pod 访问原生支持 IPv6 的外部服务时直连绕过 NAT64；访问遗留 IPv4-only 外部接口时，由 CoreDNS `dns64` 合成 `64:ff9b::/96` 引流至三区 6 节点高可用 NAT64 池，并通过集中 Egress Proxy 实施 HTTP/2 连接复用与安全审计。
4. **分四阶段灰度迁移与无损回滚保护**：
   - **阶段 1（基建就绪）**：打通 Underlay IPv6 BGP、校验所有安全组放行 ICMPv6 Type 1–4、按规模调优宿主机 `gc_thresh` 并部署分栈黑盒探针；本阶段零业务切流。
   - **阶段 2（边缘双栈 + 新集群 IPv6-only 试点）**：新建非核心业务集群直接采用纯 IPv6-only（避免存量原地双栈改造的漫长负担），挂接边缘双栈 LB 与三区 NAT64 池，通过 1% → 10% → 50% → 100% 权重灰度验证 P99、PTB 与 NAT64 端口水位。
   - **阶段 3（存量集群短期双栈迁移）**：对必须原地演进的存量集群开启 Kubernetes 双栈，优先将 Service `ipFamilies` 设为 `[IPv4, IPv6]`（IPv4 主、IPv6 辅），逐批验证 IPv6 单栈探针全绿后再将主族切换为 `[IPv6, IPv4]`。切流期间若监测到 IPv6 单栈拨测异常或 P99 抬升 250 ms，立即经流量权重或 DNS 摘除 `AAAA` 记录实现分钟级回滚。
   - **阶段 4（摘除内部 IPv4 彻底止税）**：待东西向 IPv6 流量占比连续稳定在 99% 以上、残余 IPv4 字面量均已改造或隔离至 464XLAT 专属节点池后，下线内部 IPv4 Pod CIDR 与双栈规则，回收全部双栈控制面与内核表项开销。

---

## 第 5 章 · 业界公开实证与典型故障推演

以下四组公开工程实证与机理推演按统一口径标注来源类型，对照前文算术验证不同规模集群的迁移得失。

### 5.1 【厂商公告】Meta 基础设施 IPv6-only 演进与边缘隧道实践

2017 年 Meta 生产工程团队公开了数据中心向 IPv6-only 演进的实证（*Legacy Support on IPv6-Only Infra*）[[19]](https://engineering.fb.com/2017/01/17/production-engineering/legacy-support-on-ipv6-only-infra/)：彼时全球仅约 15% 用户具备 IPv6，但 Meta 已将 99% 数据中心东西向流量迁至 IPv6，约一半集群彻底实现 IPv6-only、不再为计算主机分配可路由 IPv4。

为了在不破坏内部单栈的前提下继续服务 85% 的 IPv4 外部用户，Meta 仅在边缘 L4LB（`shiv`）与 L7LB（`proxygen`）保留受限 IPv4：L4LB 经 ExaBGP 以 IPv4 链路本地地址作下一跳通告公网 IPv4 VIP，收到外部 IPv4 报文后将其封装在 IPv6 隧道内跨机架送往 L7LB，L7LB 解封装终结外部连接后经 IPv4 链路本地默认网关直接回包（DSR）并全量走纯 IPv6 回源后端集群。这印证了核心原则：双栈须牢牢锁死在接入边缘，绝不扩散至内部计算节点。

### 5.2 【公开事件·标准实践】IETF RFC 6583 邻居缓存耗尽与 RFC 8305 竞速超时调优

RFC 6583 记录了多家运营商与数据中心早期部署 IPv6 时的真实教训 [[5]](https://datatracker.ietf.org/doc/html/rfc6583)：接入路由器对直连网段配 `/64` 时，极低速率的随机地址扫描在数秒内以 `INCOMPLETE` 条目填满硬件邻居缓存并逐出合法表项，由此确立了路由器互联改用 `/127`（RFC 6164）[[8]](https://datatracker.ietf.org/doc/html/rfc6164) 及对未分配地址 NDP 解析限速的行业准则。在客户端侧，RFC 8305 总结了 Happy Eyeballs v1 超时过短（如 50 ms）在移动无线电唤醒与高 RTT 链路下引发大量无谓 IPv4 回流的教训，最终将推荐连接尝试延迟校准为 250 ms（最小 100 ms）[[9]](https://datatracker.ietf.org/doc/html/rfc8305)。

### 5.3 【厂商公告】Kubernetes 双栈（KEP-563）、AWS EKS IPv6 `/80` 前缀与 Cilium NAT46/64 实践

云原生生态的三项公开架构印证了单栈 IPv6-only 的收敛方向：
- **Kubernetes 双栈（KEP-563）**：官方文档明确指出双栈需同时维护两套地址族的 `EndpointSlice` 与服务转发规则，因此新建超大规模集群优先直接选用 IPv6-only 单栈 [[15]](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)。
- **AWS EKS IPv6 集群**：主 ENI 绑定单段 `/80` IPv6 前缀打破次级 IPv4 槽位上限，Pod 与 Service 纯 IPv6 通信，外部 IPv4 经 VPC NAT64 与 DNS64（`64:ff9b::/96`）透明兜底 [[18]](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html)。
- **Cilium eBPF IPv6 与 NAT46/64**：在无 `kube-proxy` 数据面原生支持 IPv6 BIG TCP，并可在独立双栈边缘节点以 `lb-only` 网关模式启用 `--enable-nat46x64-gateway`（XDP + Maglev L4LB 直接完成 RFC 6052 协议翻译），省去外挂传统硬件翻译设备 [[16]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。

### 5.4 【示意】双栈静默黑洞叠合 NAT64 端口枯竭的连锁雪崩推演

结合第 3–4 章模型构造一起【示意】变更推演（不对应特定机构未公开事故）：某万节点双栈集群安全加固误删入向 ICMPv6 放行且在部分可用区漏配 IPv6 出向策略。前 30 分钟全局 5xx 仍为 0.0%、P50 保持 50 ms，但 Happy Eyeballs v2 在 250 ms 后将故障区流量全数切向 IPv4，P99 从 80 ms 飙升至 300 ms（+275%）并向遗留 IPv4 出口灌入 5.0 倍洪峰；未切走区域的大载荷 TLS 因 ICMPv6 Type 2 被拦截在建连后陷入 15–31 s 超时且无法回退。与此同时，已先行切至 IPv6-only 的新集群通过仅配 4 个 IPv4（258,048 端口）且沿用 240 s `TCP_TRANS` 的 NAT64 池访问外部支付 VIP，120,000 活跃连接叠加 2,500 cps 周转产生 720,000 端口需求（超限 2.79 倍），瞬间将出向新建全面打挂。这验证了三条铁律：安全组变更强校验 ICMPv6 Type 1–4 放行；双栈盯紧分栈单协议拨测；NAT64 端口水位 60% 告警并强制配 60 s 超时与连接复用。

---

## 第 6 章 · 值班 Runbook 检查清单

线上遭遇容器 IPAM 分配失败、偶发 `-ENOBUFS`、Pod 启动报错 `EADDRNOTAVAIL`、监控零报错但 P99 抬升 250 ms、大包/TLS 握手假死或 IPv6-only 访问外部 IPv4 偶发丢包时，按图 8 与以下 12 项逐条定界与处置：

![IPv6 与 NAT64 异常按寻址、邻居、黑洞与端口四路定界](assets/24-ipv6-dual-stack-nat64-sre/fig-08.svg)

- [ ] **1. 核查集群地址规划、节点 CIDR 与云 ENI IPv6 前缀水位**：执行 `kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.podCIDRs}{"\n"}{end}'` 与云网卡前缀配额核查。判据：单节点 IPv4 `/24` 接近枯竭或跨集群 RFC 1918 冲突时停止继续切碎 IPv4，优先规划 IPv6 `/48` 集群与 `/64` 节点段（云 ENI 改配 `/80` 前缀）。
- [ ] **2. 审计双栈集群控制面切片与转发规则开销**：执行 `kubectl get endpointslices -A -o custom-columns=TYPE:.addressType | sort | uniq -c`、`sudo iptables-save | wc -l`、`sudo ip6tables-save | wc -l` 或 `cilium bpf lb list | wc -l`。判据：确认双栈是否引发规则同步超时与 BPF Map 逼近上限；已完成迁移的业务及时收敛为内部单栈 IPv6-only。
- [ ] **3. 检查宿主机与网关 IPv6 邻居表状态及溢出日志**：执行 `ip -6 neigh show | awk '{print $NF}' | sort | uniq -c`、`ip -6 neigh show | wc -l` 与 `dmesg -T | grep -i "neighbor table overflow"`。判据：`dmesg` 溢出计数必须为 0，`INCOMPLETE` / `FAILED` 条目突增（如超过 200 条）即高度疑似直连 `/64` 扫描或故障节点风暴。
- [ ] **4. 核验 Linux NDP `gc_thresh1/2/3` 与未决队列内核参数**：执行 `sysctl net.ipv6.neigh.default.gc_thresh1 net.ipv6.neigh.default.gc_thresh2 net.ipv6.neigh.default.gc_thresh3 net.ipv6.neigh.default.unres_qlen_bytes`。判据：大网段生产节点与网关严禁保留默认 `128/512/1024`，须按邻居工作集 2 倍调优（典型 `1024/4096/8192`）并收紧 `unres_qlen_bytes`（如 `16384–65536` 字节，Linux 3.3+ 已用其取代废弃的 `unres_qlen`）；同时核查路由器互联链路已采用 RFC 6164 `/127` 前缀。
- [ ] **5. 排查容器 IPv6 `tentative` 状态与 SLAAC DAD 启动报错**：对刚启动即报 `EADDRNOTAVAIL` 的 Pod 执行 `ip -6 addr show dev eth0` 并查宿主机/容器 `sysctl net.ipv6.conf.all.accept_dad net.ipv6.conf.eth0.accept_dad`。判据：点对点 CNI veth 不应出现持续 1,000 ms 的 `tentative` 标记，须通过 CNI `IFA_F_NODAD` 或同时置 `all.accept_dad = 0` 与 `eth0.accept_dad = 0`（因内核取二者最大值）消除启动延迟。
- [ ] **6. 使用 `tcpdump icmp6` 与路径路由缓存定界 1,280 B MTU / PTB 黑洞**：在服务端与网关抓包 `sudo tcpdump -ni any 'icmp6 and ip6[40] == 2'`，并用 `ip -6 route get <dst_v6>` 查缓存的 `mtu` 及用 `ping6 -M do -s 1452 <dst_v6>` 阶梯探测（1452 → 1400 → 1232）。判据：小包通而大包丢、且服务端收不到 ICMPv6 Type 2 即确诊 PTB 黑洞，立即核查全路径安全组/ACL 放行 ICMPv6 Type 1–4 并在隧道口开启 MSS Clamping。
- [ ] **7. 核查 Anycast / 四层负载均衡器的 ICMPv6 PTB 哈希一致性**：在四层 LB 上抽查不同后端节点的 `nstat -az Ip6InDiscards Icmp6InPktTooBigs`。判据：若 PTB 计数落到非连接持有节点，须启用基于内层五元组的 ICMPv6 PTB 重定向或全网统一减小隧道外层 MTU 避让。
- [ ] **8. 执行分栈强制拨测破除 Happy Eyeballs v2 单栈故障隐身**：分别执行 `curl -4 -sS -o /dev/null -w 'v4 conn=%{time_connect} total=%{time_total}\n' https://<host>` 与 `curl -6 -sS -o /dev/null -w 'v6 conn=%{time_connect} total=%{time_total}\n' https://<host>`。判据：若合并监控零报错但 P99 突然精确抬升 250–300 ms，且单栈 `-6` 超时或丢包，即确诊 IPv6 静默故障；同步核查 IPv4 流量占比是否出现 2×–5× 异常回流潮汐。
- [ ] **9. 校验 CoreDNS `dns64` 合成前缀与 DNSSEC 兼容性**：在 IPv6-only Pod 内执行 `dig AAAA <ipv4-only-domain>`、`dig AAAA ipv4only.arpa` 与 `dig +dnssec AAAA <domain>`。判据：IPv4-only 目标必须正确返回 `64:ff9b::<ipv4>`（原生双栈域名须返回原生 `AAAA` 而非被误合成）；若客户端开启本地 DNSSEC 验签报 `SERVFAIL`，按 RFC 6147 / RFC 7050 切换至校验型 DNS64 递归器（如 Unbound/BIND9，CoreDNS 内置 `dns64` 暂不支持 DNSSEC 感知）或客户端本地合成。
- [ ] **10. 排查裸 IPv4 字面量与 464XLAT（CLAT）兜底状态**：搜索应用日志中的 `ENETUNREACH` / `Network is unreachable` 及出向硬编码 IPv4，在启用 CLAT 的节点核查 `ip -4 route show` 与 CLAT DaemonSet 计数。判据：核心业务须改为域名调用；确无法改造的遗留镜像归入隔离节点池并由 CLAT 无状态转译至 `64:ff9b::/96`。
- [ ] **11. 巡检有状态 NAT64 网关端口池水位、超时参数与连接复用**：在 NAT64 网关（如 Jool `jool stats display` / `jool session display --tcp --count` 或云 NAT64 指标）检查按目的 VIP 聚合的源端口利用率与端口分配失败计数（`ErrorPortAllocation`）。判据：单热 VIP 端口池利用率须 < 70%、分配失败增量为 0；将 `TCP_TRANS` 关闭超时从默认 240 s 收紧至 60 s，并推动高频业务启用 HTTP/2 连接池削减新建速率。
- [ ] **12. 核验三可用区 NAT64 网关池容量余量与灰度回滚预案**：核对 3 个 AZ 内 NAT64 网关实例分布、单机带宽/PPS 水位与会话表上限（如 300 万总会话分片 6 台每台 244 MiB）。判据：稳态单机负载须 ≤ 66.7%（丢一整区仍守住安全线速）；双栈切流变更须预置分钟级回滚开关（一键调整边缘 LB 权重或摘除 `AAAA` 记录），确认回滚路径未受 IPv4 池缩容影响。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：二层封装、ARP/NDP 基础帧格式与 IPv4/IPv6 MTU 路径黑洞机理。
- [NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md)：CIDR 路由聚合、策略路由与 ECMP 哈希对分片/ICMP 差错报文的影响。
- [NET-14｜云原生｜容器网络基础设施：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)：Kubernetes 节点 Pod CIDR 规划、云 ENI CNI 与路由型容器网络对比。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：`kube-proxy` 规则膨胀成本与 Cilium eBPF 无代理数据面。
- [NET-23｜云原生｜大规模集群内部 DNS 与 Envoy xDS 风暴：ndots 放大、conntrack 竞态与控制面收敛](./23-cluster-dns-xds-storms.md)：CoreDNS 缓存架构、`ndots:5` 放大与 `NodeLocal DNSCache` 优化（与 DNS64 缓存直接联动）。
- [NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md)：全书跨层排障清单与公开网络事故横向索引。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：全书定量模型速查与 `tools/arith.py`、`calc/` 脚本汇总。

## 参考文献

[1] S. Deering & R. Hinden. RFC 8200: Internet Protocol, Version 6 (IPv6) Specification (IETF, 2017) [https://datatracker.ietf.org/doc/html/rfc8200](https://datatracker.ietf.org/doc/html/rfc8200)

[2] Y. Rekhter, B. Moskowitz, D. Karrenberg, G. J. de Groot & E. Lear. RFC 1918: Address Allocation for Private Internets (IETF, 1996) [https://datatracker.ietf.org/doc/html/rfc1918](https://datatracker.ietf.org/doc/html/rfc1918)

[3] T. Narten, E. Nordmark, W. Simpson & H. Soliman. RFC 4861: Neighbor Discovery for IP version 6 (IPv6) (IETF, 2007) [https://datatracker.ietf.org/doc/html/rfc4861](https://datatracker.ietf.org/doc/html/rfc4861)

[4] S. Thomson, T. Narten & T. Jinmei. RFC 4862: IPv6 Stateless Address Autoconfiguration (IETF, 2007) [https://datatracker.ietf.org/doc/html/rfc4862](https://datatracker.ietf.org/doc/html/rfc4862)

[5] I. Gashinsky, J. Jaeggli & W. Kumari. RFC 6583: Operational Neighbor Discovery Problems (IETF, 2012) [https://datatracker.ietf.org/doc/html/rfc6583](https://datatracker.ietf.org/doc/html/rfc6583)

[6] A. Conta, S. Deering & M. Gupta. RFC 4443: Internet Control Message Protocol (ICMPv6) for the Internet Protocol Version 6 (IPv6) Specification (IETF, 2006) [https://datatracker.ietf.org/doc/html/rfc4443](https://datatracker.ietf.org/doc/html/rfc4443)

[7] J. McCann, S. Deering, J. Mogul & R. Hinden. RFC 8201: Path MTU Discovery for IP version 6 (IETF, 2017) [https://datatracker.ietf.org/doc/html/rfc8201](https://datatracker.ietf.org/doc/html/rfc8201)

[8] M. Kohno, B. Nitzan, R. Bush, Y. Matsuzaki, L. Colitti & T. Narten. RFC 6164: Using 127-Bit IPv6 Prefixes on Inter-Router Links (IETF, 2011) [https://datatracker.ietf.org/doc/html/rfc6164](https://datatracker.ietf.org/doc/html/rfc6164)

[9] D. Schinazi & T. Pauly. RFC 8305: Happy Eyeballs Version 2: Better Connectivity Using Concurrency (IETF, 2017) [https://datatracker.ietf.org/doc/html/rfc8305](https://datatracker.ietf.org/doc/html/rfc8305)

[10] M. Bagnulo, P. Matthews & I. van Beijnum. RFC 6146: Stateful NAT64: Network Address and Protocol Translation from IPv6 Clients to IPv4 Servers (IETF, 2011) [https://datatracker.ietf.org/doc/html/rfc6146](https://datatracker.ietf.org/doc/html/rfc6146)

[11] M. Bagnulo, A. Sullivan, P. Matthews & I. van Beijnum. RFC 6147: DNS64: DNS Extensions for Network Address Translation from IPv6 Clients to IPv4 Servers (IETF, 2011) [https://datatracker.ietf.org/doc/html/rfc6147](https://datatracker.ietf.org/doc/html/rfc6147)

[12] C. Bao, C. Huitema, M. Bagnulo, M. Boucadair & X. Li. RFC 6052: IPv6 Addressing of IPv4/IPv6 Translators (Well-Known Prefix 64:ff9b::/96) (IETF, 2010) [https://datatracker.ietf.org/doc/html/rfc6052](https://datatracker.ietf.org/doc/html/rfc6052)

[13] M. Mawatari, M. Kawashima & C. Byrne. RFC 6877: 464XLAT: Combination of Stateful and Stateless Translation (IETF, 2013) [https://datatracker.ietf.org/doc/html/rfc6877](https://datatracker.ietf.org/doc/html/rfc6877)

[14] T. Savolainen, J. Korhonen & D. Wing. RFC 7050: Discovery of the IPv6 Prefix Used for IPv6 Address Synthesis (IETF, 2013) [https://datatracker.ietf.org/doc/html/rfc7050](https://datatracker.ietf.org/doc/html/rfc7050)

[15] Kubernetes Documentation. IPv4/IPv6 Dual-Stack Networking (KEP-563) (2025) [https://kubernetes.io/docs/concepts/services-networking/dual-stack/](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)

[16] Cilium Documentation. Kubernetes Without kube-proxy — eBPF Socket-LB and NAT46/NAT64 Gateway [https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)

[17] Linux Kernel Documentation. IP Sysctl — net.ipv6.neigh.* (gc_thresh1/2/3, mcast_solicit, unres_qlen) and accept_dad [https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)

[18] AWS Documentation. Amazon EKS — Assigning IPv6 Addresses to Pods and Services (VPC CNI IPv6 /80 Prefix & NAT64) [https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html)

[19] Meta Engineering. Legacy Support on IPv6-Only Infra (2017) [https://engineering.fb.com/2017/01/17/production-engineering/legacy-support-on-ipv6-only-infra/](https://engineering.fb.com/2017/01/17/production-engineering/legacy-support-on-ipv6-only-infra/)

[20] CoreDNS Documentation. dns64 Plugin — RFC 6147 Synthesis for IPv6-Only Clusters [https://coredns.io/plugins/dns64/](https://coredns.io/plugins/dns64/)

---

上一篇：[NET-23｜云原生｜大规模集群内部 DNS 与 Envoy xDS 风暴：ndots 放大、conntrack 竞态与控制面收敛](./23-cluster-dns-xds-storms.md) · [目录](./README.md)
