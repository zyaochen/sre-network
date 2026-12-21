# NET-23｜云原生｜大规模集群内部 DNS 与 Envoy xDS 风暴：ndots 放大、conntrack 竞态与控制面收敛

> 集群跨越千节点门槛后，服务发现层的隐蔽放大系数往往先于业务流量拖垮系统：Kubernetes 默认 `ndots:5` 叠加 4 条搜索域与双栈 `A/AAAA` 查询，会把每次外部域名解析放大 10 倍，在 5,000 节点 / 100,000 Pod 算例中把 200,000 逻辑查询放大为 1,460,000 QPS，其中 72.60% 是注定失败的 `NXDOMAIN` 废查询；同源端口并发 `A/AAAA` 撞上 Linux `nf_conntrack` 多核确认竞态时，扩容 CoreDNS 副本数反而把落入不同后端的概率推高至 97.14%，引发整 5,000 ms 尾延迟悬崖；而在服务网格侧，1,000 个 Pod 在 60 s 内滚动更新产生 2,000 次端点变更，若 10,000 个 Envoy 仍采用无裁剪 SotW 全量推送，即便开启 10 s 防抖仍需 24.0 Gbps 持续出口带宽，超出单张 10G 网卡线速并引发控制面堆积。
>
> 本篇承接 [NET-04](./04-udp-quic-dns-tls.md)、[NET-15](./15-k8s-service-ebpf.md)、[NET-16](./16-gateway-service-mesh.md) 与 [NET-17](./17-netpol-ebpf-observability.md)，围绕大规模集群内部 DNS 与 Envoy xDS 服务发现展开定量建模与故障治理，依次拆解 `ndots:5` 查询放大与 CoreDNS 容量算术、Linux UDP `conntrack` DNAT 竞态与 5 秒超时机制、Envoy xDS / EDS $`O(N \times M)`$ 推送风暴与防抖收敛权衡、CoreDNS 插件陷阱与 xDS NACK 重试风暴、公开事故复盘，以及 12 项值班 Runbook 检查清单。文中所有算例均可通过仓库脚本 `calc/23.py` 复算，公开数据核对于 2026 年 12 月。

## 核心结论

- **默认 `ndots:5` 叠加双栈搜索域是集群 DNS 最隐蔽的流量放大器，调优 `ndots:2` 配 `NodeLocal DNSCache` 可将中心 CoreDNS QPS 压低 96.58%**。Kubernetes 为 `ClusterFirst` Pod 注入 `ndots:5` 与多条搜索域 [[1]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/) [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)，使外部域名在双栈 `A/AAAA` 下膨胀 8×–10× [[3]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)。5,000 节点 / 100,000 Pod 算例（200,000 逻辑查询/s）中，中心 CoreDNS 承受 1,460,000 QPS 且 72.60%（1,060,000 QPS）为无效 `NXDOMAIN`，需 70 vCPU（35 个 2 vCPU 副本）；改用 `ndots:2` 叠加本地缓存（90% 命中）后回源量降至 50,000 QPS，仅需 3 个跨可用区副本 [[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。
- **UDP `conntrack` DNAT 确认竞态存在「扩容反噬」悖论，根治须靠本机 `NOTRACK + TCP` 回源或 eBPF 套接字旁路**。glibc 同源端口并发 `A/AAAA` 在多核穿越 `PREROUTING` 时若被随机 DNAT 到不同 CoreDNS 副本，后到包在 `__nf_conntrack_confirm()` 因正向五元组冲突被丢弃并累增 `insert_failed`，触发整 5,000 ms 超时 [[5]](https://github.com/kubernetes/kubernetes/issues/56903) [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。副本数 $`R`$ 从 2 扩至 35，跨副本概率 $`(R-1)/R`$ 反升至 97.14%；高密节点 1,500 UDP QPS × 30 s 还会占掉 45,000 条连接跟踪槽位（占默认 65,536 上限的 68.66%）。部署 `NodeLocal DNSCache` 或 Cilium eBPF Socket-LB 可把本地 DNS 连接跟踪占位归零 [[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/) [[7]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。
- **Envoy xDS 全量推送（SotW）在滚动期呈 $`O(N \times M)`$ 带宽与 CPU 爆炸，治本须叠加 `Sidecar` 裁剪与 Delta xDS**。2,000 Service（20,000 端点）与 10,000 Envoy 算例中，1,000 个 Pod 60 s 滚动产生 2,000 次事件（33.33 次/s）；无裁剪 SotW 单份 EDS 快照 3.0 MB，即便开 `PILOT_DEBOUNCE_MAX=10s` 把波次压低 99.70% 至 6 波，单波仍须广播 30.0 GB（持续 24.0 Gbps，发满 10G 网卡需 24.0 s > 10 s）[[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol) [[9]](https://istio.io/latest/docs/reference/commands/pilot-discovery/)。配合 `EndpointSlice`（扇出降 98.0%）[[10]](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)、`Sidecar` 裁剪出口至 40 个服务并启用 Delta xDS，持续带宽降至 1.6 Mbps（降 15,000 倍）[[11]](https://istio.io/latest/docs/reference/config/networking/sidecar/) [[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。
- **缓存策略与准入校验决定了瞬态抖动或错配置是否演变为全局级联黑洞**。CoreDNS 默认 30 s 缓存面对 120 s 上游故障会暴露 90 s（75.0%）报错窗，开启 RFC 8767 `serve_stale 300s` 可把已缓存记录的黑洞时长压至 0 s [[13]](https://coredns.io/plugins/cache/) [[14]](https://datatracker.ietf.org/doc/html/rfc8767)；关闭负缓存（RFC 2308）则会撞上 AWS Route 53 Resolver 单 ENI 1,024 PPS 配额（算例中每 Pod 达 120,000 PPS，超限 117.2 倍）[[15]](https://datatracker.ietf.org/doc/html/rfc2308) [[16]](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-dns.html)。控制面侧，10,000 个 Envoy 无退避 NACK 洪峰可达 20,000 req/s，必须经准入 Webhook 拦截并配指数退避 [[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)。

本文按四个网络运维维度剖析大规模集群服务发现：连通与寻址理清 `resolv.conf` 搜索域拼接、FQDN 尾点与 `EndpointSlice` 分片；容量与排队建立 CoreDNS QPS、节点 `conntrack` 槽位、云 VPC 1,024 PPS 配额与 Istiod 出口带宽四组算式；故障域与收敛权衡防抖参数、作用域隔离与 `serve_stale` 边界；可观测与校验通过 `conntrack -S`、`istioctl proxy-status` 与 NACK 计数建立 12 步值班清单。

![服务发现风暴集中在 DNS 放大、内核竞态与 xDS 推送](assets/23-cluster-dns-xds-storms/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与算术模型 | 首选观测与排障命令 |
|---|---|---|---|
| 第 1 章 · `ndots:5` 放大与 CoreDNS 算术 | 为何业务流量不大，CoreDNS CPU 却常年吃紧且满屏 `NXDOMAIN`？ | `calc/23.py` Model 1：8×–10× 外部放大、72.60% 废查询与 NodeLocal 96.58% 削峰 | `cat /etc/resolv.conf`、`coredns_dns_responses_total` |
| 第 2 章 · UDP `conntrack` 竞态与 5 s 悬崖 | 为何 DNS 平时 < 2 ms，却偶发整 5,000 ms 超时且扩容后反而更糟？ | `calc/23.py` Model 2：$`(R-1)/R`$ 跨副本碰撞、45,000 表项占位、NOTRACK 与 Socket-LB | `conntrack -S`、`iptables -t raw -S`、`cilium status` |
| 第 3 章 · Envoy xDS / EDS $`O(N \times M)`$ 风暴 | 为何千 Pod 滚动发布时 Istiod CPU 与网卡双满、代理全变 `STALE`？ | `calc/23.py` Model 3：EndpointSlice -98%、debounce -99.7%、Sidecar + Delta 降 15,000× | `istioctl proxy-status`、`pilot_xds_push_time` |
| 第 4 章 · 插件陷阱、陈旧缓存与 NACK 风暴 | 为何上游闪断 2 分钟引发大面积 503？一条错配置如何打崩 Istiod？ | `calc/23.py` Model 4：`serve_stale` 300 s、VPC 1,024 PPS、`bufsize 1232`、NACK 退避 | `coredns_cache_hits_total`、`pilot_total_xds_rejects` |
| 第 5–6 章 · 公开事故复盘与值班 Runbook | 社区与头部万卡/多千节点集群踩过哪些坑？值班按哪 12 步收敛？ | Weaveworks 竞态复盘、OpenAI 7,500 节点演进、循环自依赖与 12 项量化清单 | 12 项值班核查与灰度操作清单 |

---

## 第 1 章 · `ndots:5` 搜索域放大与 CoreDNS 容量算术：为什么外域请求会膨胀 8×–10×

在传统物理机或虚拟机环境中，`/etc/resolv.conf` 通常只包含 1 条内部分区搜索域且沿用 glibc 默认值 `ndots:1` [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。应用解析 `api.stripe.com`（含 2 个点号，满足 $`2 \ge 1`$）时，解析器直接将其当作绝对域名（FQDN）发往上游 DNS，单次 IPv4 解析只产生 1 个 UDP 报文。迁移至 Kubernetes 后，这一默认行为被 kubelet 的 `ClusterFirst` 策略彻底改写 [[1]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)。

### 1.1 Kubernetes 默认 `resolv.conf`、`ndots:5` 与双栈搜索展开机理

为了允许 Pod 通过短名（如 `orders`）或跨命名空间简称（如 `orders.pay`）直接访问同集群内的 `Service`，kubelet 在生成容器 `/etc/resolv.conf` 时默认写入 3 条集群搜索域，并继承宿主机上的云厂商 VPC 搜索域（例如 `us-east-1.compute.internal`），同时把 `options ndots` 抬高到 5 [[1]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)：

```text
nameserver 10.96.0.10
search prod.svc.cluster.local svc.cluster.local cluster.local us-east-1.compute.internal
options ndots:5
```

为何必须是 5？因为 Kubernetes 的有状态服务与 Headless Service 支持形如 `<pod-name>.<svc>.<ns>.svc.cluster.local` 或 `<port>.<proto>.<svc>.<ns>.svc` 的深层相对名，其中 `<svc>.<ns>.svc.cluster` 已经包含 3–4 个点号；如果保持 `ndots:1`，凡是带 1 个点号的跨命名空间短名 `orders.pay` 都会跳过 `search` 列表直接去查根域并返回 `NXDOMAIN` [[1]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/) [[3]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)。

然而 `ndots:5` 带来的工程代价极其高昂。按 RFC 1035 与 `resolv.conf(5)` 规范 [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html) [[17]](https://datatracker.ietf.org/doc/html/rfc1035)，只要待解析域名末尾没有根点号 `.` 且内部点号数严格小于 `ndots`（$`d < 5`$），解析器必须先依次拼接 `search` 列表中的每一条后缀尝试解析，全部返回 `NXDOMAIN` 后才把原始域名作为绝对域名查询。以最常见的外部域名 `api.stripe.com`（$`d = 2 < 5`$）为例，在开启 IPv4/IPv6 双栈（`AF_UNSPEC`，同时查询 `A` 与 `AAAA`）的现代容器运行时中，解析器实际向 `10.96.0.10:53` 发出的完整查询序列如下：

1. `api.stripe.com.prod.svc.cluster.local.`（`A` + `AAAA` → 2× `NXDOMAIN`）
2. `api.stripe.com.svc.cluster.local.`（`A` + `AAAA` → 2× `NXDOMAIN`）
3. `api.stripe.com.cluster.local.`（`A` + `AAAA` → 2× `NXDOMAIN`）
4. `api.stripe.com.us-east-1.compute.internal.`（`A` + `AAAA` → 2× `NXDOMAIN`，且被迫穿透 CoreDNS 转发到上游 VPC 解析器）
5. `api.stripe.com.`（`A` + `AAAA` → 最终命中返回）

设 `search` 列表长度为 $`s`$、协议栈数量为 $`k_{\text{stack}} \in \{1, 2\}`$，则单次外部域名逻辑解析产生的底层 DNS 报文放大倍数为：

$$A_{\text{ext}}(s, k_{\text{stack}}) = (s + 1) \times k_{\text{stack}}$$

当宿主机没有额外搜索域（$`s = 3`$）时，双栈下外部查询放大 $`(3 + 1) \times 2 = 8`$ 倍；当继承 1 条云 VPC 搜索域（$`s = 4`$）时，放大倍数达到 $`(4 + 1) \times 2 = 10`$ 倍 [[3]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)。更隐蔽的是运行库差异：glibc 按顺序串行遍历 `search` 列表，每一步都等前一步 `NXDOMAIN` 返回再发下一对 `A/AAAA`（叠加了 4 轮额外 RTT）；而 Alpine 镜像常用的 `musl libc` 采用全并发搜索策略，会在同一微秒内把全部 `search` 候选的 `A` 与 `AAAA` 报文一齐砸向 CoreDNS，虽然缩短了端到端时延，却把瞬时微突发报文密度又拉高了数倍。

### 1.2 5,000 节点 / 100,000 Pod 集群 CoreDNS 容量算术（算例）

为了量化不同配置对中心 CoreDNS 集群的压力，下面构造一个 5,000 节点、100,000 Pod 的大型生产集群算例（均由 `calc/23.py` Model 1 精确复算）。假设每个 Pod 每秒发起 2.0 次逻辑主机名解析（例如短连接 HTTP 客户端、监控采集器、对象存储与外部 API 调用），全集群逻辑解析率为 200,000 次/s，按典型业务比例拆分为三类：

- **外部域名（60%，120,000 次/s）**：如 `api.stripe.com`、`s3.us-east-1.amazonaws.com`，含 2–3 个点号（均满足 $`2 \le d < 5`$）。
- **跨命名空间集群服务（25%，50,000 次/s）**：如 `orders.pay`（1 个点号），在 `search` 第 1 条 `<ns>.svc.cluster.local` 落空、第 2 条 `svc.cluster.local` 命中，双栈共发 4 个包（其中 2 个无效 `NXDOMAIN`）。
- **同命名空间集群服务（15%，30,000 次/s）**：如 `redis`（0 个点号），在第 1 条即命中，双栈共发 2 个包（0 无效查询）。

以 CoreDNS 单核可持续吞吐 30,000 QPS（受限于 UDP 解析、Go 垃圾回收与插件链开销的工程参考值）、按 70% 稳态 CPU 目标水位（单核有效安全容量 21,000 QPS，每 Pod 分配 2 vCPU）核算中心 CoreDNS 规模，七种配置演进结果如下表与图 2 所示：

| 配置方案（5,000 节点 / 100,000 Pod 算例） | 中心 CoreDNS QPS | 相对逻辑查询放大 | 相对基线削减 | 无效 NXDOMAIN 占比 | 70% 水位所需 vCPU | 建议 2 vCPU 副本数（3 AZ 高可用） |
|---|---|---|---|---|---|---|
| 基线：`ndots:5` + 4 搜索域（无本地缓存） | 1,460,000 | 7.30× | — | 72.60%（1,060,000 QPS） | 70 | 35 |
| 删云 VPC 域：`ndots:5` + 3 搜索域 | 1,220,000 | 6.10× | -16.44% | 67.21%（820,000 QPS） | 59 | 30 |
| 下调 `ndots:2`（外域 2 点直查） | 500,000 | 2.50× | -65.75% | 20.00%（100,000 QPS） | 24 | 12 |
| 全量 FQDN 尾点（零搜索域拼接） | 400,000 | 2.00× | -72.60% | 0.00%（0 QPS） | 20 | 10 |
| `ndots:5` + `NodeLocal`（90% 命中） | 146,000 | 0.73× | -90.00% | —（本地拦截为主） | 7 | 4 |
| `ndots:2` + `NodeLocal`（80% 命中） | 100,000 | 0.50× | -93.15% | — | 5 | 3 |
| `ndots:2` + `NodeLocal`（90% 命中） | 50,000 | 0.25× | -96.58% | — | 3 | 3 |
| `ndots:2` + `NodeLocal`（95% 命中） | 25,000 | 0.13× | -98.29% | — | 2 | 3 |

![ndots:2 配本地缓存把 CoreDNS QPS 压低 96.6%](assets/23-cluster-dns-xds-storms/fig-02.svg)

调用 `calc/23.py` 即可逐项核验上述数字：

```bash
$ python3 calc/23.py --selftest
SELFTEST PASS: all 4 NET-23 models verified.
```

这组算例揭示了三项直接影响架构决策的事实：
1. **七成以上的中心 DNS 算力在回答「查无此域」**：在基线 `ndots:5`（4 搜索域）下，1,460,000 QPS 中有整整 1,060,000 QPS（72.60%）是注定返回 `NXDOMAIN` 的垃圾流量；单台节点在默认情况下承受 292.0 QPS，聚沙成塔后竟需要 70 vCPU（35 个 2 vCPU CoreDNS 副本）才能勉强维持在 70% 水位以内。
2. **仅把 `ndots` 从 5 降至 2 就能砍掉 65.75% 流量，且不破坏主流服务发现习惯**：外部域名普遍包含至少 2 个点号，直接跳过搜索域使外部流量从 1,200,000 QPS 骤降至 240,000 QPS（单类直降 80.0%）；而集群内常用的同命名空间短名 `redis`（0 个点号）和跨命名空间短名 `orders.pay`（1 个点号）依然满足 $`d < 2`$，照常通过 `search` 域正常解析。
3. **`NodeLocal DNSCache` 将中心负载分散至 5,000 台宿主机**：在 `ndots:2` 基础上叠加本地缓存后，单节点仅处理 100.0 QPS（对宿主机 CPU 近乎零感知）；按常见 80%–95% 的本地缓存命中率推算，中心 CoreDNS 承受的回源流量跌至 25,000–100,000 QPS（较基线削减 93.15%–98.29%），从 35 个副本收缩至 3 个跨可用区高可用副本即可游刃有余 [[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。

### 1.3 `ndots:2` 与 FQDN 尾点的工程落地边界

推进集群 DNS 减负需避开两类常见误区：
- **贸然把 `ndots` 降为 1 破坏跨命名空间短名**：若业务仍依赖 `<svc>.<ns>`（1 个点号），`ndots:1` 会跳过 `svc.cluster.local` 直接查根域返回 `NXDOMAIN`。通用安全值为 `ndots:2`，仅对外部 API 与固定微服务域名采用带尾点 FQDN（如 `api.stripe.com.`）——按 RFC 1035 尾点强制跳过全部 `search` 列表 [[17]](https://datatracker.ietf.org/doc/html/rfc1035)，但须先在测试环境核验旧版 HTTP/TLS 客户端是否会因保留 `Host`/SNI 尾点导致证书校验失败。
- **CoreDNS 副本固定为默认的 2 个**：千节点集群下 2 副本既易 CPU 饱和，重启单副本又会瞬失一半容量。生产应部署 `cluster-proportional-autoscaler` 按节点数和核数自动扩缩 CoreDNS，并用准入变更 Webhook 按命名空间灰度注入 `ndots:2`。

---

## 第 2 章 · Linux UDP `conntrack` DNAT 竞态与 5 秒尾延迟悬崖：为什么扩容 CoreDNS 反而推高碰撞率

在 [NET-17](./17-netpol-ebpf-observability.md) 中我们已剖析过 `A` 与 `AAAA` 同源端口并发触发 Netfilter 确认丢包的微观五步路径。本章在此基础上进一步量化这一竞态在规模化集群中的概率放大规律、为何单纯扩容 CoreDNS 会引发「反噬效应」，以及高密节点上 UDP 连接跟踪表的容量瓶颈与四种数据面绕行架构的取舍。

### 2.1 `(R-1)/R` 扩容悖论与 `ndots:5` 叠加下的 5 秒超时悬崖

当容器内的 glibc（2.9+）复用同一个 UDP Socket（同一源 IP 与临时源端口）经 `sendmmsg()` 在微秒级窗口内同时向 `kube-dns` ClusterIP（`10.96.0.10:53`）发出 `A` 与 `AAAA` 请求时，Linux Netfilter 在 `PREROUTING` 钩子中尚未把先到包的 `nf_conn` 写入全局哈希表（确认操作延迟到报文离开 `POSTROUTING` 时在 `__nf_conntrack_confirm()` 中执行）[[5]](https://github.com/kubernetes/kubernetes/issues/56903) [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。

若此时两个报文恰好被网卡多队列或容器软中断分派到不同 CPU 核心并行穿越 `PREROUTING`（记该微秒级时间窗重叠概率为 $`p_{\text{overlap}}`$），且后端共有 $`R`$ 个 CoreDNS 副本经 `kube-proxy` 等概率随机 DNAT 选路，那么两包被改写为不同目的 `PodIP` 的条件概率为：

$$P_{\text{diff}}(R) = \frac{R - 1}{R}$$

在 Linux 5.6 之前的内核（或存在 SNAT 回复元组冲突场景）中，两包具备完全相同的原始五元组，但回复元组中的源 IP 不同（分别对应 CoreDNS 副本 `.11` 与 `.12`），`nf_ct_resolve_clash` 无法将其合并，后抵达 `POSTROUTING` 的报文必然触发 `NF_DROP` 并累加 `conntrack -S` 中的 `insert_failed` 计数器 [[5]](https://github.com/kubernetes/kubernetes/issues/56903) [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。因此，单对并发 `A+AAAA` 查询遭遇内核静默丢包的概率为：

$$p_{\text{drop}}(R) = p_{\text{overlap}} \times \frac{R - 1}{R}$$

更致命的乘数来自第 1 章的 `ndots:5` 搜索链：一次外部域名解析在 4 条搜索域下必须顺序执行 $`k = 5`$ 对独立的 `A+AAAA` 查询，其中任意一对丢失 `A` 或 `AAAA`，`getaddrinfo()` 就必须原地干等完 glibc 默认的 `timeout:5`（整 5,000 ms）才触发重试 [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。单次逻辑域名解析触发至少一次 5 秒超时的概率为：

$$P_{5\text{s}}(R, k) = 1 - \left(1 - p_{\text{drop}}(R)\right)^k$$

代入示意微秒重叠率 $`p_{\text{overlap}} = 0.5\%`$（高并发多核节点下的典型重压示意值），通过 `calc/23.py` Model 2 可清晰看到「扩容反噬」与 `ndots` 的耦合曲线：

| CoreDNS 副本数 $`R`$ | 并发 `A/AAAA` 落不同副本概率 $`(R-1)/R`$ | 单对丢包率 $`p_{\text{drop}}`$（示意） | `ndots:5` 五轮搜索 5 s 超时率 | `ndots:2` 单轮直查 5 s 超时率 |
|---|---|---|---|---|
| 2 | 50.00% | 0.2500% | 1.24% | 0.25% |
| 4 | 75.00% | 0.3750% | 1.86% | 0.38% |
| 10 | 90.00% | 0.4500% | 2.23% | 0.45% |
| 20 | 95.00% | 0.4750% | 2.35% | 0.47% |
| 35 | 97.14% | 0.4857% | 2.41% | 0.49% |

![CoreDNS 扩容令并发 UDP 跨副本竞态率升至 97%](assets/23-cluster-dns-xds-storms/fig-03.svg)

上表直接解释了线上值班最常见的反直觉现象：业务反馈偶发整 5 秒 HTTP/RPC 超时，值班 SRE 看到 CoreDNS CPU 偏高便把副本从 4 个扩容到 35 个，结果不仅 5 秒毛刺没有消失，反而从 1.86% 恶化至 2.41%——在 `ndots:5` 下超过 2% 的解析超时意味着服务的 P99 延迟从常态 2 ms 直接垂直跃迁至 5,000 ms 以上；而如果连续两次重试（默认 `attempts:2`）都不幸命中丢包，解析耗时将达到整 10,000 ms 后以 `EAI_AGAIN` 失败 [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。

Linux 5.6 合入了 `nf_ct_resolve_clash_harder`（`IPS_NAT_CLASH` 标志），允许冲突的后到包以 1 s 短生命周期插入一个仅含回复元组的临时连接跟踪条目从而放行该包 [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。但工程上不能仅凭内核升级高枕无忧：第一，存量 4.19/5.4 LTS 节点仍广泛在线运行；第二，当 Pod 经过 SNAT 出口或连接跟踪表本身逼近上限时，UDP 哈希冲突与 `early_drop` 依然会制造整 5 秒超时；第三，即便不丢包，UDP 连接跟踪表本身的容量消耗在高密节点上也是独立隐患。

### 2.2 高密节点的 UDP `conntrack` 表项占位与客户端缓解选项局限

与 TCP 具备明确的 `FIN`/`RST` 拆除信号不同，UDP 是无连接协议，Netfilter 只能靠超时计时器回收连接跟踪槽位。Linux 内核默认参数为 `net.netfilter.nf_conntrack_udp_timeout = 30` s（收到单向包或单次往返后存活 30 s）；若同一五元组在窗口内持续有双向交互进入 `ASSURED` 状态，则切换为 `net.netfilter.nf_conntrack_udp_timeout_stream = 120` s（早期内核为 180 s）。

按 `calc/23.py` Model 2 对单台高密工作节点（100 个 Pod、突发期间每 Pod 15 UDP DNS QPS，合计 1,500 UDP DNS QPS）核算：
- 仅按 30 s 基础超时计算，单节点常驻 DNS UDP 连接跟踪条目即达 $`1{,}500 \times 30 = 45{,}000`$ 条，直接吃掉默认 `nf_conntrack_max = 65,536` 上限的 68.66%（即便调大至 131,072 仍占 34.33%）。
- 若叠加连接复用触发 120 s 流超时，理论峰值需求更是达到 180,000 条，一旦表满，内核便向 `dmesg` 刷屏 `nf_conntrack: table full, dropping packet` 并无差别丢弃包括业务 TCP `SYN` 在内的所有新建连接（见 [NET-05](./05-linux-netstack.md)）。

在无法立即变更节点架构时，可以通过 Pod `dnsConfig` 临时收窄影响，但须认清各参数的局限 [[2]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)：
1. **`options single-request-reopen`**：令 glibc 串行发送 `A` 与 `AAAA`，若首包超时则关闭旧 Socket 重开新源端口，避开同源五元组并发竞态，但会增加 1 次串行 RTT，且对 Alpine `musl` 镜像完全无效。
2. **`options use-vc`**：强制全部 DNS 查询改走 TCP 53，凭借三次握手首包 `SYN` 完成 `nf_conntrack` 注册，彻底消除 `A/AAAA` 并发冲突；代价是每次冷解析增加 1 次 TCP 握手与 `TIME_WAIT` 消耗，且 `musl` 同样不支持。
3. **`options timeout:1 attempts:2`**：把偶发丢包的尾延迟惩罚从 5,000 ms 压低 80% 至 1,000 ms，属于有效的止血手段，但并未消除丢包本身。

### 2.3 四种 DNS 数据面转发架构工程对照：从 `iptables`/`IPVS` 到 `NodeLocal` 与 eBPF Socket-LB

根治 UDP `conntrack` 竞态与表项膨胀，须让高频 DNS 在宿主机层脱离 Netfilter 连接跟踪。图 4 对照四种常见转发架构：

![绕开 UDP 连接跟踪须选本地缓存或 eBPF 套接字转发](assets/23-cluster-dns-xds-storms/fig-04.svg)

1. **`kube-proxy iptables`**：线性规则链随机 DNAT，单高密节点仅 DNS 即占 45,000 条 `conntrack` 记录，并发 `A/AAAA` 最易触发 `insert_failed`。
2. **`kube-proxy IPVS`**：内核哈希表将规则查找压至 $`O(1)`$（见 [NET-15](./15-k8s-service-ebpf.md)），但仍挂在 Netfilter 钩子上依赖 `nf_conntrack`，既未消除表项占位，也无法在旧内核免疫并发冲突。
3. **`NodeLocal DNSCache`（KEP-1024，通用存量首选）**：每节点以 DaemonSet 运行轻量 CoreDNS 监听 `169.254.20.10`（`iptables` 模式可接管 `10.96.0.10`）[[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。一是在 `iptables -t raw` 的 `PREROUTING`/`OUTPUT` 对端口 53 注入 `NOTRACK`，令本地 DNS 连接跟踪占位归零；二是未命中回源默认开 `force_tcp`，经 TCP 长连接池访问中心 `kube-dns`，消除跨节点 UDP DNAT 竞态与微突发静默丢包 [[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。
4. **Cilium eBPF Socket-LB（无 `kube-proxy` 内核态旁路）**：在 `cgroup/connect4`、`sendmsg4`、`recvmsg4` 钩子中直接把 `10.96.0.10:53` 原地改写为真实 CoreDNS `PodIP:53` [[7]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)，彻底绕开 Netfilter 确认竞态与表项占用。Socket-LB 不含缓存，超大规模集群推荐与 `NodeLocal DNSCache` 叠加，各司转发与缓存之职。

---

## 第 3 章 · Envoy xDS 与 EDS 全量推送 $`O(N \times M)`$ 风暴：防抖权衡、`Sidecar` 裁剪与 Delta xDS

如果说 CoreDNS 是「拉模式（Pull）」服务发现的放大器，那么基于 Envoy xDS 协议的服务网格（如 Istio）与云原生七层网关则是「推模式（Push）」服务发现的放大器 [[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)。一旦集群迈入数千服务、上万 Envoy 代理的规模，一次常规的业务滚动发布或 HPA 弹性扩容，就能通过 `API Server -> Istiod -> Envoy` 三级放大链在数秒内耗尽控制面 CPU、内存与网卡带宽。

### 3.1 第一级放大消除：从单体 `Endpoints` 到 `EndpointSlice`（扇出压低 98.0%）

在 Kubernetes 引入 `EndpointSlice` 之前，每个 `Service` 的全部就绪 Pod IP 都塞在单一 `Endpoints` 对象中。只要其中任意 1 个 Pod 发生重启、就绪探针抖动或滚动替换，API Server 就必须将整份完整的 `Endpoints` 对象重新序列化，并通过 Watch 长连接推送给集群内全部监听该资源的客户端（所有节点的 `kube-proxy`、CoreDNS 与 Istiod 副本）[[10]](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)。

按 `calc/23.py` Model 3 对一个 5,000 Pod 大型共享服务（每端点约 300 B JSON）在 5,000 节点集群中的 Watch 扇出进行复算：
- **传统单体 `Endpoints`**：单个对象体积达 1.50 MB；滚动期间任意 1 个 Pod 变更，API Server 需向 5,000 个节点广播 $`1.50\text{ MB} \times 5{,}000 = 7.50\text{ GB}`$ 数据；若该服务 5,000 个 Pod 全量滚动（10,000 次状态事件），API Server 仅这一项服务就要承受数个 TB 级的序列化与网络扇出，迅速导致 etcd 与 API Server 内存暴涨。
- **`EndpointSlice` 分片（默认上限 100 端点/片）**：同一服务被切分为 50 个切片，每片体积仅 30.0 KB；任意 1 个 Pod 变更只修改所属的那 1 片，单次全节点 Watch 扇出骤降至 150.0 MB，削减幅度高达 98.0% [[10]](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)。因此在大规模集群中，任何自定义控制器或早期 CNI 插件都必须确认已彻底切换至监听 `discovery.k8s.io/v1` `EndpointSlice`，严禁残留对 `v1/Endpoints` 的全集群 Watch。

### 3.2 第二级放大核心：SotW 全量 EDS 的 $`O(N \times M)`$ 带宽与防抖权衡

即便 API Server 侧完成了 `EndpointSlice` 瘦身，真正的流量炸弹依然埋在控制面（如 Istiod）向数据面 Envoy 推送 xDS 配置的协议机制里。Envoy xDS 支持两种传输语义 [[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)：
- **SotW（State of the World，全量状态协议）**：每次向某个 Envoy 推送某类资源（如 `EDS`，即 `ClusterLoadAssignment`）的 `DiscoveryResponse` 时，协议要求响应体内必须包含该 Envoy 当前订阅的该类型全部资源全集，哪怕全集群只有 1 个 Pod 的 IP 发生了变化。
- **Delta xDS（Incremental，增量协议）**：只下发发生新增、修改或删除的单个资源条目（`removed_resources` 与变更后的 `resources`），其余未变更集群保持静默。

设集群中共有 $`N`$ 个活跃 Envoy 代理、$`M`$ 个服务（平均每服务 $`E`$ 个端点，每端点序列化后的 protobuf 约 $`b`$ 字节），单次端点变更在无裁剪 SotW 模式下触发的广播数据量呈 $`O(N \times M \times E)`$ 膨胀：

$$B_{\text{wave}} = N \times (M \times E \times b)$$

下面用 `calc/23.py` Model 3 量化一个典型大型网格集群的滚动发布算例：集群包含 $`M = 2{,}000`$ 个 Service（每服务 10 个端点，共 20,000 端点，按 150 B/端点算单份无裁剪全量 EDS 快照为 3.0 MB / 2.86 MiB），发生一次 1,000 个 Pod 在 60 s 内滚动更新的变更（每 Pod 产生旧实例 `NotReady` 与新实例 `Ready` 共 2 次事件，合计 2,000 次原始端点事件，事件速率 33.33 次/s）：

![Pod 滚动如何经控制面放大为全量 xDS 推送风暴](assets/23-cluster-dns-xds-storms/fig-05.svg)

1. **无防抖直接推送（物理上不可行）**：在 $`N = 10{,}000`$ 个 Envoy 规模下，33.33 次/s × 10,000 代理 × 3.0 MB = 8,000.0 Gbps 出口带宽（5,000 代理需 4,000.0 Gbps，20,000 代理需 16,000.0 Gbps），瞬间打崩控制面。
2. **Istiod 防抖合并（`PILOT_DEBOUNCE_AFTER` 与 `PILOT_DEBOUNCE_MAX`）**：Istiod 收到端点变更后不会立刻推送，而是启动防抖定时器：默认 `PILOT_DEBOUNCE_AFTER = 100ms`（等待 100 ms 看是否还有新事件到来，若有则重置定时器），直至累积等待达到硬上限 `PILOT_DEBOUNCE_MAX = 10s` 才强制触发一次合并推送 [[9]](https://istio.io/latest/docs/reference/commands/pilot-discovery/)。在 33.33 次/s（平均间隔 30 ms < 100 ms）的连续滚动期，定时器会被不断推迟直到每 10 s 才触发 1 次，从而把 60 s 内的 2,000 次原始事件压缩为仅 6 波推送（波次削减 99.70%）。
3. **防抖背后的两重代价——陈旧窗口与 10G 网卡发包倒挂**：
   - **陈旧端点窗口**：由于强制推迟到 `debounce_max = 10 s` 才下发，已进入 `Terminating` 的旧 Pod 最长会有 `10 s + 推送耗时` 的窗口仍留在远端 Envoy 的负载均衡池里；如果业务 Pod 的 `preStop` 优雅停机宽限期短于 15 s，滚动期间就会持续冒出 `503 UF/UC`（见 [NET-16](./16-gateway-service-mesh.md)）。
   - **无裁剪 SotW 依然超出单机网卡线速**：即便每 10 s 只推 1 波，10,000 个 Envoy × 3.0 MB = 单波 30.0 GB（240 Gbit），等效持续出口带宽高达 24.0 Gbps（5,000 代理为 12.0 Gbps，20,000 代理为 48.0 Gbps）。单台 Istiod 配备 10G 网卡时，发完单波 30.0 GB 需要 24.0 s——已远超 10 s 周期。按每代理推送耗 2.0 ms CPU（序列化、TLS 与 gRPC 写入）算，单波需 20.0 CPU 秒（8 vCPU 满载 2.50 s）；叠加网络阻塞，未发完的快照在内存中堆积，最终触发 Istiod OOMKilled。

控制面还会配置 `PILOT_PUSH_THROTTLE`（默认按核数动态设定，常设为 100 并发推送协程）[[9]](https://istio.io/latest/docs/reference/commands/pilot-discovery/) 防止 Istiod 被瞬时并发压垮：调小会拉长 10,000 代理收敛时间并放大旧 Pod 报错，调大会推高 Go 内存与调度开销。在无裁剪 SotW 下调参只能在「控制面过载」和「路由长期陈旧」间折中。

### 3.3 治本组合：`Sidecar` 作用域隔离 + Delta xDS 压低四个数量级

打破 $`O(N \times M)`$ 魔咒必须同时从乘数的两端下刀：用 `Sidecar` CRD 裁剪每个 Envoy 的依赖集合（压低 $`M`$ 与受影响扇出 $`N`$），再用 Delta xDS 把每次推送从「全集」变为「差集」[[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol) [[11]](https://istio.io/latest/docs/reference/config/networking/sidecar/)。

按 `calc/23.py` Model 3 在 5,000 / 10,000 / 20,000 Envoy 三个规模下横向对比四种推送架构（均保留 10 s 防抖；`Sidecar` 裁剪假设每个代理仅依赖 40 个上游服务即 400 端点 = 60.0 KB，且每波变更仅波及 10% 的订阅代理；Delta xDS 假设 10 s 波次内有 10 个服务发生变更，每服务增量 2.0 KB）：

| Envoy 规模 $`N`$ | 无裁剪 SotW（10 s 防抖，3.0 MB） | 无裁剪 Delta xDS（20.0 KB 广播） | `Sidecar` 裁剪 SotW（10% 扇出，60.0 KB） | `Sidecar` + Delta（10% 扇出，2.0 KB） |
|---|---|---|---|---|
| 5,000 | 12.00 Gbps（10G 需 12.0 s） | 80.0 Mbps（CPU 0.40 s） | 24.0 Mbps（CPU 0.10 s） | 0.8 Mbps（CPU 0.025 s） |
| 10,000 | 24.00 Gbps（10G 需 24.0 s） | 160.0 Mbps（CPU 0.80 s） | 48.0 Mbps（CPU 0.20 s） | 1.6 Mbps（CPU 0.050 s） |
| 20,000 | 48.00 Gbps（10G 需 48.0 s） | 320.0 Mbps（CPU 1.60 s） | 96.0 Mbps（CPU 0.40 s） | 3.2 Mbps（CPU 0.100 s） |

![Sidecar 裁剪配增量 xDS 把控制面带宽压低四个量级](assets/23-cluster-dns-xds-storms/fig-06.svg)

以 10,000 Envoy 规模为准，演进收益极为直观：
- **单独开启 Delta xDS**（在 Istio 代理环境变量中启用 `ISTIO_DELTA_XDS=true`）：持续出口带宽从 24.00 Gbps 骤降至 160.0 Mbps（降低 150 倍），但 Envoy 启动冷拉全量配置时的内存占用仍与全集群 2,000 个 Service 成正比 [[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol) [[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。
- **单独部署 `Sidecar` CRD 出口隔离**：不仅把持续推送带宽从 24.00 Gbps 降至 48.0 Mbps（降低 500 倍），还一并削减了每个 Envoy 自身的内存占用（见 [NET-16](./16-gateway-service-mesh.md)）[[11]](https://istio.io/latest/docs/reference/config/networking/sidecar/)。
- **`Sidecar` 裁剪 + Delta xDS 双管齐下**：单波推送数据量从 30.0 GB 骤降至 2.0 MB，持续出口带宽压低至 1.6 Mbps（相对无裁剪 SotW 降低 15,000 倍），单波 CPU 耗时仅 0.050 s，即便集群扩至 20,000 Envoy 也仅占 3.2 Mbps，使控制面得以在 100 ms–1 s 内完成亚秒级收敛，无需再靠拉长 `debounce_max` 牺牲流量无损性。

生产中推荐在根命名空间（`istio-system`）下发全局默认 `Sidecar` 策略，先将默认出口收紧至同命名空间与控制面自身，再由各业务命名空间按实际调用拓扑显式声明依赖的白名单命名空间 [[11]](https://istio.io/latest/docs/reference/config/networking/sidecar/)：

```yaml
apiVersion: networking.istio.io/v1
kind: Sidecar
metadata:
  name: default-egress-scope
  namespace: istio-system
spec:
  egress:
  - hosts:
    - "./*"
    - "istio-system/*"
```

此外，在 Istio `MeshConfig` 中配合 `discoverySelectors` 按标签过滤完全不需要进入网格的命名空间（如离线批处理、CI 构建与监控存储命名空间），可以连 API Server 到 Istiod 的源头 Informer 监听一并削减 [[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。

---

## 第 4 章 · CoreDNS 插件陷阱、陈旧缓存与 xDS NACK 重试风暴

清除了常态查询放大与全量推送瓶颈之后，大规模集群在极端故障期仍可能被两类「保护机制反噬」拖入级联停机：一是 CoreDNS 插件配置不当在瞬态抖动中自我放大，二是控制面下发非法配置触发上万个 Envoy 同步 NACK 重试循环。

### 4.1 CoreDNS `Corefile` 四大生产陷阱与 RFC 8767 陈旧续命

审视大规模集群的 CoreDNS `Corefile`，以下四个插件配置直接决定故障边界 [[13]](https://coredns.io/plugins/cache/)：

1. **`autopath` 插件的内存陷阱**：早期社区常推荐开启 `autopath @kubernetes` 让 CoreDNS 在服务端代 Pod 一次性走完 `search` 列表以节省客户端往返。但 `autopath` 为识别请求来自哪个命名空间，必须全量 Watch 集群内所有 Pod 的 IP 与命名空间映射表；在 100,000 Pod 集群中，这会让每个 CoreDNS 副本额外背负数百 MiB 到数 GiB 内存并加重 API Server 负载，遇到 Pod 批量重建时极易引发 CoreDNS OOM。在已部署 `ndots:2` 与 `NodeLocal DNSCache` 的集群中应明确禁用 `autopath`。
2. **负缓存（RFC 2308 `denial`）与云 VPC 解析器 1,024 PPS 配额红线**：CoreDNS 的 `cache` 插件默认缓存正记录与负记录（`NXDOMAIN`/`NODATA`）[[13]](https://coredns.io/plugins/cache/) [[15]](https://datatracker.ietf.org/doc/html/rfc2308)。如果运维人员为追求「域名刚上线立即生效」而贸然关闭负缓存（或把 `denial` 设为 0），在 `ndots:5` 集群里大量无效外部后缀查询会直穿 CoreDNS 打向上游云 VPC DNS 解析器。以 AWS Route 53 Resolver 为例，其官方文档明确规定单张弹性网卡（ENI）发往 Amazon DNS Server 的硬配额为 1,024 PPS（packets per second），超出即静默丢包 [[16]](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-dns.html)。按 `calc/23.py` Model 4 核算：若 10 个 CoreDNS Pod 在无负缓存且未调优 `ndots:5` 时直接向上游转发 1,200,000 QPS 外部查询，单 Pod 所在 ENI 需承受 120,000 PPS，超出 1,024 PPS 上限 117.2 倍，瞬间触发云平台侧静默限流；而在落实 `ndots:2` + `NodeLocal`（90% 命中）+ CoreDNS 缓存（90% 命中）后，集群向外转发量压低至 2,400 QPS，单 Pod 仅 240 PPS，留有 76.56% 的安全余量。
3. **`bufsize 1232` 防 EDNS0 分片黑洞**：EDNS0 允许 UDP DNS 报文突破传统 512 字节限制（默认常协商至 4,096 字节），但云环境 Overlay 隧道（VXLAN/GENEVE，见 [NET-01](./01-l2-l3-mtu.md)、[NET-08](./08-overlay-evpn-dpu.md)）常导致路径 MTU 缩至 1,450 字节以下，超大 DNS 响应（如携带几十个 SRV 记录或 DNSSEC 签名）在 UDP 层发生 IP 分片后极易被中间安全组丢弃。遵循 DNS Flag Day 2020 建议，在 Corefile 中显式配置 `bufsize 1232` 可确保 IPv4/IPv6 双栈下均不触发底层分片，超长响应则规范打标 `TC=1` 触发客户端平滑回退至 TCP。
4. **`serve_stale`（RFC 8767）遮蔽上游中断窗口**：CoreDNS 默认 `cache 30` 将集群内外的缓存 TTL 上限压在 30 s 以保证服务发现新鲜度 [[13]](https://coredns.io/plugins/cache/)。但当上游 DNS、VPC 专线或 kube-apiserver 发生 120 s 瞬态中断时，未开启陈旧续命的 CoreDNS 会在第 30 s 缓存全部过期后，在剩余的 90 s（占整个故障窗口的 75.0%）内向全集群返回 `SERVFAIL`，把短暂的控制面抖动放大为全站业务中断。依据 RFC 8767 在 `cache` 插件中开启 `serve_stale 300s verify`（或 `immediate`），允许缓存过期后在上游失联时继续返回陈旧记录并在后台异步刷新，可把这 120 s 上游故障对已缓存域名的黑洞时长压缩至 0 s（`calc/23.py` Model 4）[[13]](https://coredns.io/plugins/cache/) [[14]](https://datatracker.ietf.org/doc/html/rfc8767)。

一份面向大规模生产集群的推荐 `Corefile` 核心片段如下：

```text
.:53 {
    errors
    health {
        lameduck 15s
    }
    ready
    kubernetes cluster.local in-addr.arpa ip6.arpa {
        pods insecure
        fallthrough in-addr.arpa ip6.arpa
        ttl 30
    }
    prometheus :9153
    forward . /etc/resolv.conf {
        max_concurrent 1000
        prefer_udp
    }
    cache 30 {
        success 9984 30
        denial 9984 10
        serve_stale 300s immediate
    }
    loop
    reload
    loadbalance
    bufsize 1232
}
```

其中 `lameduck 15s` 与业务优雅停机同理：在 CoreDNS 自身滚动升级收到 `SIGTERM` 时，先让就绪探针失败但保持 15 s 继续处理在途解析请求，等待所有节点的 `kube-proxy` 和 `NodeLocal DNSCache` 摘除该后端，防止升级 CoreDNS 本身制造 5 秒 DNS 超时。

### 4.2 Istiod OOM 与 xDS NACK 重试风暴

在 Envoy xDS 协议规范中，当 Envoy 收到一份无法解析或语义冲突的 `DiscoveryResponse`（例如错误的正则重写、非法 `EnvoyFilter` Lua/Wasm 补丁、重复监听端口或未知集群引用）时，Envoy 会丢弃该次更新、继续保留上一份合法快照以维持数据面转发，并向控制面回传一个携带 `error_detail` 与旧 `version_info` 的 `DiscoveryRequest`——即 NACK [[8]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)。

问题在于 NACK 往往伴随规模化重试放大：如果控制面未能正确识别 NACK 原因并在下一次防抖周期或流重连时反复把同一份非法快照重新推给所有 Envoy，或者 Envoy 因控制面 OOM 重启发生全量断连重连，便会演变为惊群式的 NACK / Reconnect 风暴：

![配置校验与陈旧缓存阻断 DNS 与 xDS 级联雪崩回路](assets/23-cluster-dns-xds-storms/fig-07.svg)

按 `calc/23.py` Model 4 核算：当集群存在 10,000 个 Envoy 与 5 个 Istiod 副本时，若非法配置导致每个代理以 2.0 req/s 的频率无退避反复触发 NACK 或流重建，全集群瞬间向控制面灌入 20,000 req/s（单 Istiod 副本承受 4,000 req/s），迅速拖垮控制面 gRPC 线程池并令全部 5 个副本陷入连锁 OOM 重启；每次重启又迫使已连接的 2,000 个 Envoy 迁移至剩余存活副本，进一步加速雪崩。

阻断这一正反馈回路依赖三道防线：
1. **准入校验前置拦截**：强制开启 `istiod` 的 ValidatingAdmissionWebhook（`failurePolicy: Fail`），并结合 CI 阶段的 `istioctl analyze` 在 CRD 写入 etcd 之前直接拒绝语法与语义冲突的 `VirtualService`、`DestinationRule` 与 `EnvoyFilter`，使配置错误根本无法进入 xDS 生成管线。
2. **数据面重连指数退避加抖动**：控制 Envoy 与控制面建连的重试策略采用 0.5 s 起步、上限 30 s 的截断指数退避叠加随机抖动（平均重连间隔 15 s）。如 `calc/23.py` Model 4 所示，即便控制面全体冷启动，10,000 个代理的重连速率也被削平至 666.7 req/s（单副本仅 133.3 req/s，较 20,000 req/s 削减 96.67%），确保控制面有充足余量按序恢复推送。
3. **版本隔离与金丝雀控制面**：为 Istiod 划分独立的控制面修订版（Revision，如 `canary` 与 `stable`），高危 `EnvoyFilter` 与网格升级先在 1% 灰度命名空间验证 `pilot_total_xds_rejects` 为 0 后再推广全网。

---

## 第 5 章 · 公开事故复盘：DNS 与控制面级联失效的真实教训

上述定量算术在 Kubernetes 社区与超大规模集群的公开复盘中多次以真实故障形式重现。以下梳理三类经一手公开资料核实的典型教训。

### 5.1 【公开复盘】Weaveworks 与社区的 Linux `conntrack` UDP DNS 5 秒超时排查

2019 年，Weaveworks 工程师 Martynas Pumputis 发表 *Racy Conntrack and DNS Lookup Timeouts*，系统还原了大量生产 Kubernetes 集群长期遭遇的「偶发整 5 秒 DNS 延迟」[[5]](https://github.com/kubernetes/kubernetes/issues/56903)。业务 Pod 常态解析仅 1–2 ms 且 CoreDNS 服务端无延迟异常，但每小时仍随机冒出整 5,000 ms 或 10,000 ms 的超时毛刺。团队通过追踪 `net/netfilter/nf_conntrack_core.c` 证实：glibc 复用同源 UDP 端口并发发出的 `A` 与 `AAAA` 在多核并行 DNAT 指向不同 `kube-dns` 副本后，后到包在 `__nf_conntrack_confirm()` 触发正向五元组冲突被丢弃，且 `conntrack -S` 的 `insert_failed` 同步跳涨 [[5]](https://github.com/kubernetes/kubernetes/issues/56903) [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。该复盘直接催生了三项行业标准落地：Linux 5.6 合入 `IPS_NAT_CLASH` 缓解补丁 [[6]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)、Kubernetes 推广 `NodeLocal DNSCache`（KEP-1024）以 `NOTRACK` 加 TCP 回源实现跨内核根治 [[4]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)，以及 Cilium 等 eBPF CNI 以 Socket-Level LB 绕开 Netfilter 转发 [[7]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。

### 5.2 【公开复盘】OpenAI 扩展至 7,500 节点集群的服务发现与控制面瓶颈

2021 年，OpenAI 在 *Scaling Kubernetes to 7,500 Nodes* 中披露了单集群从 2,500 节点扩至 7,500 节点时暴露的服务发现与控制面教训 [[18]](https://openai.com/index/scaling-kubernetes-to-7500-nodes/)：第一，数千节点下传统 `Endpoints` 与 `kube-proxy` 规则同步会给 API Server 和节点网络栈带来沉重扇出压力，必须切至 `EndpointSlice` 并评估轻量转发数据面 [[10]](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/) [[18]](https://openai.com/index/scaling-kubernetes-to-7500-nodes/)；第二，大批量工作负载并发调度启动时，集群 DNS 与 API Server Watch 会产生叠加潮汐，需靠本地缓存、分离高频负载与客户端退避削峰 [[18]](https://openai.com/index/scaling-kubernetes-to-7500-nodes/)；第三，API Server 延迟、Watch 队列与 etcd 吞吐必须在扩容前完成压测标定，而非在数千节点线上期被动触顶 [[18]](https://openai.com/index/scaling-kubernetes-to-7500-nodes/)。

### 5.3 控制面与 DNS 循环自依赖引发的级联黑洞模式

DNS 与 xDS 控制面之间存在一条隐蔽的循环自依赖链：Sidecar 启动依赖集群 DNS 解析 `istiod.istio-system.svc.cluster.local`；CoreDNS 自身依赖 `kube-apiserver` 的 Watch 维持服务索引（若误开 `autopath` 全量 Watch Pod 会反压 API Server）；而 API Server 若挂载了依赖集群 DNS 的外部或网格 Webhook，一旦 CoreDNS 因 `ndots:5` 洪峰、VPC 单 ENI 1,024 PPS 限流或缓存过期（未开 `serve_stale`）响应超时，API Server 准入与调度同步停滞，导致 CoreDNS 与 Istiod 自身也无法新建副本，陷入死锁。打破死锁须坚持三条原则：关键 Webhook 用 `namespaceSelector` 排除 `kube-system` 与 `istio-system`；CoreDNS 与 `NodeLocal DNSCache` 绑定 `system-cluster-critical` / `system-node-critical` 优先级并开启 `serve_stale`；数据面在 xDS 断连时保留存量路由快照继续转发，严禁在探针中将「xDS 失联」设为重启 Envoy 的条件。

---

## 第 6 章 · 值班 Runbook 检查清单

遇到偶发 5 秒 DNS 超时、CoreDNS CPU 飙升、云 VPC 丢包或 Istiod 推送堆积与 NACK 突增时，按图 8 与以下 12 项逐条收敛：

![DNS 与 xDS 异常按放大、竞态、推送与缓存四路定界](assets/23-cluster-dns-xds-storms/fig-08.svg)

- [ ] **1. 核查 Pod `/etc/resolv.conf` 与 `NXDOMAIN` 占比**：在业务 Pod 查 `cat /etc/resolv.conf` 并统计 `sum(rate(coredns_dns_responses_total{rcode="NXDOMAIN"}[5m])) / sum(rate(coredns_dns_responses_total[5m]))`。判据：`ndots:5` 且 `NXDOMAIN` 超 50%（基线可达 72.60%）时灰度降至 `ndots:2` 或为外域加尾点，并剔除冗余 VPC 搜索域。
- [ ] **2. 采样宿主机 `conntrack -S` 确认 UDP 确认竞态**：在 5,000 ms 毛刺节点连续两次执行 `sudo conntrack -S`（间隔 10 s）。判据：`insert_failed` 或 `drop` 递增即确诊并发 `A/AAAA` 竞态；禁止单靠扩容 CoreDNS 缓解（$`(R-1)/R`$ 会推高冲突率），立即转第 3–4 项根治。
- [ ] **3. 核查节点 `nf_conntrack` 水位与 DNS 槽位**：查 `sysctl net.netfilter.nf_conntrack_count net.netfilter.nf_conntrack_max` 与 `conntrack -L -p udp --dport 53 | wc -l`。判据：表占用率须 < 70%、`dmesg` 无 `table full`；单节点 DNS UDP 条目超 10,000 时应上 `NodeLocal DNSCache` 或 Cilium Socket-LB。
- [ ] **4. 验证 `NodeLocal DNSCache` 的 `NOTRACK` 与 `force_tcp`**：核查 `sudo iptables -t raw -S | grep 169.254.20.10` 与 `coredns_cache_hits_total` 命中率。判据：`PREROUTING` 与 `OUTPUT` 均有端口 53 `NOTRACK`、回源段已配 `force_tcp`，且稳态本地命中率 ≥ 80%。
- [ ] **5. 核验 Cilium 无 `kube-proxy` 集群的 Socket-LB 状态**：执行 `cilium status | grep KubeProxyReplacement` 与 `cilium bpf lb list | grep 10.96.0.10`。判据：`KubeProxyReplacement` 为 `True` 且 `Socket LB` 生效，宿主机无残留 iptables DNS DNAT 链。
- [ ] **6. 审计 CoreDNS `Corefile` 缓存、`serve_stale`、`bufsize` 与 `autopath`**：查 `kubectl -n kube-system get cm coredns -o yaml`。判据：须配 `cache 30`、保留负缓存 `denial`、启用 RFC 8767 `serve_stale 300s`、`bufsize 1232` 与 `health { lameduck 15s }`；万 Pod 级集群禁用 `autopath`。
- [ ] **7. 核查云 VPC 解析器单 ENI 1,024 PPS 配额**：查网卡 `linklocal_allowance_exceeded` 与 CoreDNS 上游 `SERVFAIL` 率。判据：超限计数增量须为 0，单 CoreDNS 副本向上游转发控制在 1,024 PPS 的 50% 以内（优化后约 240 PPS）。
- [ ] **8. 确认 Alpine `musl` 镜像与应急 `dnsConfig` 边界**：用 `ldd --version` 识别 `musl`。判据：`glibc` 可临时注入 `ndots:2`、`timeout:1`、`attempts:2`、`single-request-reopen` 止血；`musl` 忽略后两者，须优先覆写节点本地缓存或 Socket-LB。
- [ ] **9. 核查 `EndpointSlice` 全面替代传统 `Endpoints` Watch**：执行 `kubectl get endpointslices -A | wc -l` 并审计 `apiserver_watch_events_sizes`。判据：切片上限保持 100 端点，无第三方控制器持续全量 Watch 大服务的传统 `Endpoints`。
- [ ] **10. 核验 Istiod xDS 推送延迟、防抖参数与 `preStop` 宽限期**：查 `istioctl proxy-status`、`pilot_xds_push_time`（P99 < 1 s）与 Istiod 出网卡流量。判据：代理均为 `SYNCED` 无成片 `STALE`，已合理设置 `PILOT_DEBOUNCE_AFTER=100ms` / `PILOT_DEBOUNCE_MAX=10s` / `PILOT_PUSH_THROTTLE`，业务 `preStop` ≥ 15 s。
- [ ] **11. 落实全局 `Sidecar` CRD 裁剪并启用 Delta xDS**：查 `istioctl proxy-config cluster <pod> | wc -l`、`kubectl get sidecar -A`、`ISTIO_DELTA_XDS=true` 与 `discoverySelectors`。判据：单代理仅加载实际依赖的数十个上游 Cluster，消除千服务集群 SotW 出口超 10G 风险。
- [ ] **12. 监控 xDS NACK 拒绝计数与准入校验，阻断循环自依赖**：查 `pilot_total_xds_rejects` 与 Istio ValidatingWebhook 配置。判据：稳态 NACK 为 0，Webhook 处于 `failurePolicy: Fail` 且排除 `kube-system`/`istio-system`，严禁将「xDS 失联」设为重启 Envoy 的探针条件。

## 延伸阅读

- [NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)：递归与权威 DNS 报文结构、EDNS0 与 UDP/TCP 回退基础机制。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：`nf_conntrack` 哈希表结构、锁竞争与高并发连接跟踪表调优。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：`kube-proxy` 四种转发实现对比、`EndpointSlice` 规则刷新与 Cilium Socket-LB 钩子原理。
- [NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)：Envoy 线程本地存储快照、ADS 热身顺序、`Sidecar` 内存税与 Ambient 分层网格演进。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：`conntrack` 丢包微观内核追踪、`pwru` 与 Hubble 零侵入丢包定位实战。
- [NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库](./21-runbook-outage-index.md)：跨层排障 Runbook 速查索引与公开网络事故横向对照。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：全书定量模型汇总与 `calc/` 脚本使用指南。

## 参考文献

[1] Kubernetes Documentation. DNS for Services and Pods (2025) [https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)

[2] Linux Manual Pages. resolv.conf(5) — ndots, timeout, attempts, single-request-reopen, use-vc [https://man7.org/linux/man-pages/man5/resolv.conf.5.html](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)

[3] Marco Pracucci. Kubernetes DNS Resolution, ndots Options and Why It May Affect Application Performances (2018) [https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)

[4] Kubernetes Documentation. Using NodeLocal DNSCache in Kubernetes Clusters (KEP-1024) (2025) [https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)

[5] Martynas Pumputis / Weaveworks. Racy Conntrack and DNS Lookup Timeouts (2019) [https://github.com/kubernetes/kubernetes/issues/56903](https://github.com/kubernetes/kubernetes/issues/56903)

[6] Linux Kernel Source. net/netfilter/nf_conntrack_core.c — __nf_conntrack_confirm and IPS_NAT_CLASH [https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)

[7] Cilium Documentation. Kubernetes Without kube-proxy (eBPF Socket-Level Load Balancing) [https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)

[8] Envoy Proxy Documentation. xDS REST and gRPC Protocol — State of the World vs Delta xDS and NACK Semantics [https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)

[9] Istio Documentation. pilot-discovery Command Reference — PILOT_DEBOUNCE_AFTER, PILOT_DEBOUNCE_MAX and PILOT_PUSH_THROTTLE [https://istio.io/latest/docs/reference/commands/pilot-discovery/](https://istio.io/latest/docs/reference/commands/pilot-discovery/)

[10] Kubernetes Documentation. EndpointSlices — Scaling Service Endpoints [https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)

[11] Istio Documentation. Sidecar Configuration Resource — Limiting Egress Scope [https://istio.io/latest/docs/reference/config/networking/sidecar/](https://istio.io/latest/docs/reference/config/networking/sidecar/)

[12] Istio Documentation. Performance and Scalability — Control Plane Push Latency and Proxy Footprint [https://istio.io/latest/docs/ops/deployment/performance-and-scalability/](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)

[13] CoreDNS Documentation. cache Plugin — Positive/Negative Caching and serve_stale [https://coredns.io/plugins/cache/](https://coredns.io/plugins/cache/)

[14] D. Lawrence, W. Kumari & P. Sood. RFC 8767: Serving Stale Data to Improve DNS Resiliency (IETF, 2020) [https://datatracker.ietf.org/doc/html/rfc8767](https://datatracker.ietf.org/doc/html/rfc8767)

[15] M. Andrews. RFC 2308: Negative Caching of DNS Queries (DNS NCACHE) (IETF, 1998) [https://datatracker.ietf.org/doc/html/rfc2308](https://datatracker.ietf.org/doc/html/rfc2308)

[16] AWS Documentation. DNS Attributes for Your VPC — Amazon DNS Server 1,024 Packets per Second per Network Interface Quota [https://docs.aws.amazon.com/vpc/latest/userguide/vpc-dns.html](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-dns.html)

[17] P. Mockapetris. RFC 1035: Domain Names — Implementation and Specification (IETF, 1987) [https://datatracker.ietf.org/doc/html/rfc1035](https://datatracker.ietf.org/doc/html/rfc1035)

[18] OpenAI Engineering. Scaling Kubernetes to 7,500 Nodes (2021) [https://openai.com/index/scaling-kubernetes-to-7500-nodes/](https://openai.com/index/scaling-kubernetes-to-7500-nodes/)

---

上一篇：[NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md) · [目录](./README.md)
