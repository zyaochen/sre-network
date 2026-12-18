# NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB

> `ClusterIP` 从不绑定在任何真实物理或容器网卡上，而是下发到全集群节点的分布式目的地址转发规则。规模突破 `1,000` 节点与 `10,000` 个 Service 时，控制面靠 `EndpointSlice`（上限 `100` 端点/片）消除 $`O(N^2)`$ 广播放大，数据面需要从线性查链与全表重刷的 `iptables` 演进至 `nftables` `vmap` 或 Cilium eBPF `connect()` 套接字层直接改写；滚动发布报 `502` 与 gRPC 负载偏斜则分别源于异步摘流竞态与四层仅按新建连接选路的协议边界。
>
> 本篇从 `ClusterIP` 虚地址原理与 `EndpointSlice` 控制面切片出发，横向对比 `kube-proxy` 三代内核后端（`iptables`、`IPVS`、`nftables`），拆解 Cilium eBPF Socket LB 与南北向 DSR 源地址保留、Pod 滚动下线竞态与陈旧 UDP `conntrack` 黑洞，以及 HTTP/2 与 gRPC 负载偏斜治理与 12 项排障清单。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **控制面瓶颈先于数据面爆发，`EndpointSlice` 按 `100` 端点分片把五千节点单次推送流量压低 `98%`**。单体 `Endpoints` 把同一 Service 的全部后端塞进单个对象，按每端点约 `300 B` 估算（示意算例），在 `5,000` 节点、`5,000` 副本场景下，1 个 Pod 状态翻转就会向全网广播约 `1.5 MB` 对象（合计 `7,500 MB`）。`EndpointSlice`（KEP-752）将其切为每片上限 `100` 端点的独立切片 [[2]](https://www.kubernetes.dev/resources/keps/752/) [[3]](https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/)，同口径下单次仅推送约 `30 KB` 增量分片（全网 `150 MB`）。
- **在 `10,000+` Service 规模下，`iptables` 受制于 $`O(N)`$ 线性查链与大表重刷，内核原生替代首选 `nftables` 模式（K8s `v1.33` GA）**。`iptables` 首包平均遍历约 `5,000` 条服务链，且 `iptables-restore` 更新规模随服务数呈 $`O(N)`$ 增长，大规模集群常需配 `minSyncPeriod` 节流 [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy)。`IPVS` 虽降为 $`O(1)`$ 哈希 [[6]](https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/)，却伴随 `kube-ipvs0` 虚拟接口污染与旧内核 `TIME_WAIT` 复用 `1 s` 丢包问题 [[7]](https://docs.kernel.org/networking/ipvs-sysctl.html) [[21]](https://github.com/kubernetes/kubernetes/issues/81775)。`nftables` 借助判决映射表（`vmap`）实现 $`O(1)`$ 分发与增量原子事务更新 [[5]](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)。
- **Cilium eBPF 在 `connect()` 系统调用期改写目标套接字地址，使东西向流量在线缆上实现零 NAT 与零 ClusterIP `conntrack`**。数据包级 DNAT 须在正反向路径逐包改写 IP/端口并维护连接跟踪；挂载于 cgroup v2 的 `cgroup/connect4` 与 `cgroup/sendmsg4` 在发起系统调用时直接把 `sockaddr_in` 从 `ClusterIP:Port` 换成 `PodIP:targetPort`，首个 `SYN` 直接发往真实后端 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/) [[11]](https://docs.kernel.org/bpf/libbpf/program_types.html)。
- **南北向保留源 IP 切忌盲开 `externalTrafficPolicy: Local`，高吞吐入口优先采用 eBPF DSR（直接服务器返回）**。`Cluster` 策略跨机转发多 `1` 跳且强制 `SNAT` 抹掉真实源 IP；`Local` 策略实现 `0` 跨机跳并保源 IP，但无本地副本节点直接丢包，未联动 `healthCheckNodePort` 会导致黑洞或单副本过载 [[12]](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/)。Cilium eBPF DSR 用 IPv4 选项或 Geneve 头部透传客户端地址，由后端节点以 VIP 为源直回客户端 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。
- **滚动发布报 `502` 与 gRPC 负载偏斜要分别靠 `preStop` 延迟摘流与七层请求级均衡治理**。删除 Pod 时 Kubelet 发 `SIGTERM` 与全网 `EndpointSlice` 摘流并行执行，后者收敛通常滞后数秒，过早关端口易让在途请求撞上 `RST` [[14]](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) [[15]](https://learnk8s.io/graceful-shutdown)。而所有四层 Service 仅在新建连接时选路，单连接复用 `10,000 RPS` 的 gRPC 必须改用 `dns:///` 直连 Headless Service、配置 `MAX_CONNECTION_AGE` 周期重连或接入七层网格 [[16]](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/)。

本文按四个网络运维维度拆解 Kubernetes 服务转发。连通与寻址说明无网卡、不回 ARP 的虚拟 `ClusterIP` 如何在内核钩子或套接字入口翻译为 `PodIP:targetPort` 并维持回程路径对称；容量与排队核算 `5,000` 副本控制面 Watch 广播带宽、`10,000` 服务规则同步耗时与 `nf_conntrack` 内存占用；故障域与收敛量化滚动缩容异步窗口、UDP 陈旧状态锁死与 HTTP/2 长连接粘滞引发的单点过载；可观测与校验建立从 `EndpointSlice` 三态条件、内核映射表核验到 `preStop` 生命周期的完整排查步骤。

![服务转发四代演进把地址翻译从逐包链推到套接字层](assets/15-k8s-service-ebpf/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与内核接口 | 首选排障与核验命令 |
|---|---|---|---|
| 第 1 章 · 虚地址与 EndpointSlice | 为何 `ping ClusterIP` 不通？大服务发版为何打满 API Server 带宽？ | 虚拟 VIP、Watch $`O(N^2)`$ 放大、`100` 端点分片 | `kubectl get endpointslices -l kubernetes.io/service-name=<svc>` |
| 第 2 章 · `kube-proxy` 三代实现 | 万级服务建连慢、新副本数秒才接流、偶发整 `1 s` 超时从何而来？ | `1/k` 概率链、`kube-ipvs0`、`conn_reuse_mode`、`nft vmap` | `iptables-save`、`ipvsadm -Ln`、`nft list ruleset` |
| 第 3 章 · eBPF Socket LB 与 DSR | 如何省去东西向逐包 NAT？南北向怎样兼顾真实源 IP 与负载均衡？ | `cgroup/connect4`、BPF Map、`externalTrafficPolicy`、DSR | `cilium service list`、`bpftool cgroup tree` |
| 第 4 章 · 滚动发布 `502` 与 UDP 黑洞 | 配了就绪探针为何发版仍报 `502`？CoreDNS 重启后为何持续超时？ | `SIGTERM` 竞态、`preStop`、KEP-1669、UDP `conntrack` | `kubectl describe pod`、`conntrack -L/-D -p udp` |
| 第 5–6 章 · gRPC 倾斜与 Runbook | 为何新扩容副本分不到 gRPC 流量？线上异常按哪 12 步收敛？ | HTTP/2 多路复用、`Headless`、`MAX_CONNECTION_AGE` | `ss -tni`、`cilium monitor`、12 项核查清单 |

## 第 1 章 · ClusterIP 是个不存在于任何网卡上的虚拟地址：Endpoints 到 EndpointSlice 的控制面演进

登录节点敲 `ping 10.96.0.10`（集群 DNS 的 `ClusterIP`），在默认的 `iptables` 或 `nftables` 模式下会看到 `100% packet loss`，查 `ip addr` 与 `arp -an` 也找不到任何接口持有该 IP，但紧接着敲 `dig @10.96.0.10` 却毫秒级返回 [[1]](https://kubernetes.io/docs/reference/networking/virtual-ips/)。这一现象直接揭示了 `ClusterIP` 与传统网关 VIP 的核心区别。

### 1.1 为什么 `ClusterIP` 没有网卡、不回 ARP，默认也 `ping` 不通

传统负载均衡通过 Keepalived（VRRP）把 VIP 真实绑在中心网关网卡上并广播免费 ARP（见 [NET-01](./01-l2-l3-mtu.md)）。Kubernetes 则摒弃了中心网关跳，将 `ClusterIP` 设计为仅在节点内核钩子中生效的逻辑四层匹配键（`IP + Protocol + Port` 三元组） [[1]](https://kubernetes.io/docs/reference/networking/virtual-ips/)：

1. **无接口实体、靠默认路由送入宿主机钩子**：控制面从 `--service-cluster-ip-range`（如 `10.96.0.0/12`）分配虚地址写入 etcd。在 `iptables`、`nftables` 或 Cilium Socket LB 模式下，没有任何物理口或 `veth` 绑定它；容器数据包顺默认网关跨出 `veth`（或刚发起 `connect()` 调用）即被宿主机拦截并改写目的地址。
2. **强绑定四层端口导致三层 ICMP 无人认领**：转发规则严格匹配协议与端口（如 `-p tcp --dport 53`）。`ping` 发出的 `ICMP Echo Request` 无四层端口，穿透 Netfilter 后按默认路由发往上游物理交换机并因私网虚地址不可达被丢弃。唯一例外是 `IPVS` 模式：为触发 `LOCAL_IN` 钩子，`kube-proxy` 把所有 `ClusterIP` 绑在虚拟网卡 `kube-ipvs0` 上，宿主机自身会代回 `ping`，哪怕后端 `0` 个可用 Pod 也照常响应 [[6]](https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/)。

因此，检验 `Service` 可用性必须携带协议与端口（如 `curl`、`nc -zv` 或 `dig`），不要用 `ping` 判活。

### 1.2 单体 `Endpoints` 对象的 $`O(N^2)`$ 控制面 Watch 广播放大效应

东西向转发下沉到每台节点本地后，控制面要把每个 `Service` 的健康 `PodIP:targetPort` 集合实时同步给全网节点的 `kube-proxy` 与网关组件。早期承担该职责的 `v1.Endpoints` 采用单体聚合结构：同一 `Service` 下所有副本信息全部塞进同一个对象，任意 1 个 Pod 状态变动都会触发 `kube-apiserver` 将整份对象序列化广播给全部 $`N`$ 台节点 [[2]](https://www.kubernetes.dev/resources/keps/752/) [[3]](https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/)。

按每端点序列化体积 $`b \approx 300\text{ B}`$ 核算这场 $`O(N^2)`$ 控制面放大（示意算例）：

- **单体体积触顶 etcd 上限**：当后端副本数 $`M = 5,000`$ 时，单个 `Endpoints` 体积达 $`5,000 \times 300\text{ B} = 1,500,000\text{ B} \approx 1.5\text{ MB}`$，逼近 etcd 默认 `1.5 MiB`（`1,572,864 B`）单请求上限。
- **单次变更的 API Server 出口流量** $`B_{\text{single}} = N \times M \times b`$：在 `1,000` 节点 / `1,000` 副本下，单 Pod 翻转广播 `300 MB`；在 `2,500` 节点 / `2,500` 副本下升至 `1,875 MB`；到了 `5,000` 节点 / `5,000` 副本集群，仅 1 个 Pod 探针翻转就要广播 $`5,000 \times 1.5\text{ MB} = 7,500\text{ MB}`$（`7.5 GB`）。官方博文以 `3,000` 节点 / `5,000` 副本（单对象 `1.5 MB`）为例，算得单次 `4.5 GB`、整轮滚动超 `22 TB` [[3]](https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/)。
- **完整滚动发布一轮累计广播量**：`5,000` 副本完整发版一轮（保守计至少 `5,000` 次端点变更），控制面出口累计推送：

$$
B_{\text{rollout}} \ge 5,000 \times 7,500\text{ MB} = 37,500,000\text{ MB} = 37.5\text{ TB}
$$

按 `10 Gbps` 带宽折算传输 `37.5 TB` 需约 `8.3` 小时，极易打满控制面出口带宽并引发 `kube-apiserver` 与节点侧资源过载。

![EndpointSlice 分片把五千节点单次推送压低 98%](assets/15-k8s-service-ebpf/fig-02.svg)

### 1.3 `EndpointSlice`（KEP-752）分片模型与三态生命周期标记

Kubernetes 在 `v1.21` 正式 GA 了 `discovery.k8s.io/v1` `EndpointSlice`（KEP-752） [[2]](https://www.kubernetes.dev/resources/keps/752/)，用三项机制消除了广播风暴：

1. **默认上限 `100` 端点/片，单次推送开销直降 `98%`**：控制器按标签 `kubernetes.io/service-name: <svc>` 切分后端（默认 `--max-endpoints-per-slice=100`）。`5,000` 副本被拆为 `50` 个约 `30 KB`（`0.03 MB`）的切片，单 Pod 变更仅重推所属的 1 个切片。在上述 `1,000`、`2,500`、`5,000` 节点示意算例下，单次广播流量分别从 `300 MB`、`1,875 MB`、`7,500 MB` 压低至 `30 MB`、`75 MB`、`150 MB`（机制依据见 [[2]](https://www.kubernetes.dev/resources/keps/752/) [[3]](https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/)）。
2. **贪心装箱防写放大**：删除端点时不跨片挪动合并，仅在新增端点时优先填入未满切片。
3. **显式三态条件（`ready` / `serving` / `terminating`）与可用区拓扑字段**：区分未就绪新实例与优雅退出中的兜底实例，支撑 KEP-1669 与本可用区优先路由 [[2]](https://www.kubernetes.dev/resources/keps/752/) [[13]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/1669-proxy-terminating-endpoints)：

```bash
$ kubectl get endpointslices -n prod -l kubernetes.io/service-name=checkout-api -o yaml
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: checkout-api-7x9qm
  labels: { kubernetes.io/service-name: checkout-api }
addressType: IPv4
ports: [{ name: grpc, protocol: TCP, port: 8080 }]
endpoints:
- addresses: ["10.244.2.8"]
  conditions:
    ready: true         # 常规新流量首选（!terminating && ready）
    serving: true       # 进程健康可服务（无视删除态，供 KEP-1669 兜底）
    terminating: false  # Pod deletionTimestamp 是否已置位
  nodeName: worker-node-14
  zone: ap-southeast-1a
```

注意兼容红线：控制面虽仍同步镜像旧 `v1.Endpoints`，但设有 `1000` 端点硬截断上限（超限打上 `endpoints.kubernetes.io/over-capacity: truncated` 注解并丢弃多余 Pod IP）。若有老旧自研网关仍订阅旧接口，服务扩过 `1000` 副本时多出的实例将永远分不到流量 [[2]](https://www.kubernetes.dev/resources/keps/752/)。

## 第 2 章 · kube-proxy 三代内核实现对比：iptables 线性链、IPVS 哈希表与 nftables（K8s v1.33 GA）

拿到 `EndpointSlice` 后，节点 `kube-proxy` 需将转发规则写入 Linux 内核。官方树内先后演进了三代内核后端：`iptables` 模式、`IPVS` 模式，以及经 `v1.29` Alpha、`v1.31` Beta 演进并在 `v1.33` 正式 GA 的 `nftables` 模式（KEP-3866） [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy) [[5]](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)。

### 2.1 `iptables` 模式：递减概率链（`1/k`）、$`O(N)`$ 查表与全表锁重刷瓶颈

`kube-proxy` 借用 Netfilter `nat` 表的 `PREROUTING`（容器入宿主机）与 `OUTPUT`（宿主机自发包）钩子，把线性跳转链与随机数模块拼成四层分发器 [[1]](https://kubernetes.io/docs/reference/networking/virtual-ips/)：

![iptables 靠递减概率链均摊流量，规则随规模线性膨胀](assets/15-k8s-service-ebpf/fig-03.svg)

以 `10.96.0.10:80` 挂载 `3` 个健康副本（`10.244.1.5`、`10.244.2.8`、`10.244.3.12:8080`）为例，`iptables-save -t nat` 关键规则如下：

```text
-A PREROUTING -m comment --comment "kubernetes service portals" -j KUBE-SERVICES
-A OUTPUT     -m comment --comment "kubernetes service portals" -j KUBE-SERVICES
-A KUBE-SERVICES -d 10.96.0.10/32 -p tcp -m tcp --dport 80 -j KUBE-SVC-42742BS75E72323Z

-A KUBE-SVC-42742BS75E72323Z -m statistic --mode random --probability 0.33333333349 -j KUBE-SEP-AA11
-A KUBE-SVC-42742BS75E72323Z -m statistic --mode random --probability 0.50000000000 -j KUBE-SEP-BB22
-A KUBE-SVC-42742BS75E72323Z -j KUBE-SEP-CC33

-A KUBE-SEP-AA11 -s 10.244.1.5/32 -j KUBE-MARK-MASQ
-A KUBE-SEP-AA11 -p tcp -m tcp -j DNAT --to-destination 10.244.1.5:8080
```

三个核心细节决定了它的行为与规模上限：

1. **递减条件概率 `1/k` 保证均摊**：规则顺序短路求值，第 $`i`$ 条面对前 $`i-1`$ 条漏下的流量，截留概率必设为 $`p_i = \frac{1}{K - i + 1}`$。$`K=3`$ 时依次填 `0.3333`（$`1/3`$）、`0.5`（$`1/2`$）与无条件命中（$`1`$），第 2 副本全局命中率即 $`(1 - 1/3) \times 1/2 = 1/3`$，严格等权。
2. **Hairpin 自访问与 `0x4000` 标记**：若 `10.244.1.5` 访问 `ClusterIP` 恰好分回自身，无源地址伪装会导致网桥同口拒发或容器 TCP 栈因回包源地址不符原目标 `10.96.0.10` 而发 `RST`。`KUBE-MARK-MASQ` 为自访问包打上 `0x4000` 标记（对应 `kube-proxy --iptables-masquerade-bit` 默认值 `14`），由 `POSTROUTING` 执行 `MASQUERADE` 迫使回包经宿主机还原。
3. **首包 $`O(N)`$ 线性遍历与 `iptables-restore` 锁表开销**：`nat` 表仅首包（TCP `SYN` 或 UDP 首包）遍历，后续包直查 `nf_conntrack`（每流约 `320 B`，见 [NET-05](./05-linux-netstack.md)）。在 `10,000` 个 Service 集群中，每个新 `SYN` 在 `KUBE-SERVICES` 链平均需线性比对 `5,000` 条规则。更关键的是传统 `iptables` 缺乏真正的增量事务接口：早期 `kube-proxy` 每次改动都需重写全表；自 K8s `v1.26`（KEP-3453）起虽跳过大部分未变更规则，送入 `iptables-restore` 的更新仍随服务数呈 $`O(N)`$ 增长，且 `iptables-legacy` 内核侧仍需争抢 `xtables.lock` 整表替换，大规模集群往往不得不配 `minSyncPeriod` 节流 [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy) [[5]](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)。

### 2.2 `IPVS` 模式：$`O(1)`$ 哈希调度器、`kube-ipvs0` 副作用与 `TIME_WAIT` 1 秒超时问题

Kubernetes `v1.11` GA 的 `IPVS` 模式基于内核 LVS 哈希表，把首包查表复杂度压到 $`O(1)`$，支持轮询（`rr`）、最少连接（`lc`）、源哈希（`sh`）等调度器及 Netlink 增量更新 [[6]](https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/)：

```bash
$ ipvsadm -Ln -t 10.96.0.10:80
Prot LocalAddress:Port Scheduler Flags
  -> RemoteAddress:Port           Forward Weight ActiveConn InActConn
TCP  10.96.0.10:80 rr
  -> 10.244.1.5:8080              Masq    1      42         118
  -> 10.244.2.8:8080              Masq    1      41         125
  -> 10.244.3.12:8080             Masq    1      43         110
```

但 `IPVS` 在生产实践中留下了三处遗留包袱 [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy) [[7]](https://docs.kernel.org/networking/ipvs-sysctl.html)：

1. **`kube-ipvs0` 绑满全网虚地址污染路由**：IPVS 挂载于 `LOCAL_IN`，须先让内核认定目的 IP 属本机路由（`RTN_LOCAL`），故创建虚拟接口 `kube-ipvs0` 绑定全部数万个 `ClusterIP`。这不仅拖慢扫接口的监控组件，若宿主机 BGP 守护进程（FRR/BIRD）漏配接口过滤，还会把虚地址误宣告进物理交换机。
2. **残留 `iptables` 补丁与双份连接表**：SNAT、Hairpin 与端口白名单仍依赖 `ipset` + `KUBE-FIREWALL` 等 `iptables` 链，且开启 `net.ipv4.vs.conntrack=1` 后需同时维护 IPVS 与 `nf_conntrack` 两套状态表 [[6]](https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/)。
3. **`conn_reuse_mode` 引发 `1 s` 建连超时毛刺**：高并发短连接开启 `tcp_tw_reuse=1` 复用源端口时，若命中 IPVS 尚处 `120 s` `TIME_WAIT` 的旧表项，在 Linux `4.6–5.8` 主线内核及回补提交 `f719e3754ee2` 的旧发行版内核中，`conn_reuse_mode=1` 与 `net.ipv4.vs.conntrack=1` 组合会因旧 Netfilter 连接跟踪尚未过期而静默丢弃首个 `SYN`。客户端不得不等待 `1 s`（初始 RTO）重传才建连成功；该问题已在 Linux `5.9+` 提交 `f0a5e4d7a594` 中修复 [[7]](https://docs.kernel.org/networking/ipvs-sysctl.html) [[21]](https://github.com/kubernetes/kubernetes/issues/81775)。

### 2.3 `nftables` 模式（KEP-3866）：判决映射表（`vmap`）与原子增量更新

为兼得 $`O(1)`$ 查表与干净的架构，Kubernetes 推出 `nftables` 模式（`v1.29` Alpha → `v1.31` Beta → `v1.33` GA，需内核 `≥ 5.13`） [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy) [[5]](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)。它把规则隔离在独立表 `ip kube-proxy` 内，无需虚拟网卡，直接用内核判决映射表（`vmap`）一步哈希定位服务链与随机端点 [[8]](https://www.netfilter.org/projects/nftables/manpage.html)：

```nft
table ip kube-proxy {
  map service-ips {
    type ipv4_addr . inet_proto . inet_service : verdict
    elements = { 10.96.0.10 . tcp . 80 : goto service-ULMVA6XW-http }
  }
  chain service-ULMVA6XW-http {
    ip daddr 10.96.0.10 tcp dport 80 ip saddr != 10.244.0.0/16 jump mark-for-masquerade
    numgen random mod 3 vmap { 0 : goto endpoint-1, 1 : goto endpoint-2, 2 : goto endpoint-3 }
  }
  chain endpoint-1 {
    ip saddr 10.244.1.5 jump mark-for-masquerade
    meta l4proto tcp dnat to 10.244.1.5:8080
  }
}
```

扩缩容时 `kube-proxy` 通过 `nft` 原子事务（底层由 `libnftables` 经 Netlink 下发）仅提交变更服务与端点的增量更新，避免全局锁争用且更新规模仅与变更数成正比 [[4]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy) [[5]](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)。迁移前须验证第三方 CNI 不依赖旧 `KUBE-SERVICES` 链，并执行 `kube-proxy --cleanup` 清空旧 `iptables` 残留以防双重匹配。

![四代服务转发实现在查表复杂度与更新开销上拉开代差](assets/15-k8s-service-ebpf/fig-04.svg)

## 第 3 章 · eBPF kube-proxy 替换（Cilium Socket-Level LB）：在 connect() 那一刻就把目的地址换掉

第 2 章的三代 `kube-proxy` 实现，无论 `iptables`、`IPVS` 还是 `nftables`，都在网络层对已成型的 `sk_buff` 数据包做目的地址转换（Packet-Level DNAT）。只要在包级转换，就免不了逐包改写、双向路径对称要求与连接跟踪表开销。Cilium 的 eBPF 数据面换了切入点：既然虚拟 `ClusterIP` 只面向应用，直接在系统调用 `connect()` 入口把目标地址换成真实 `PodIP`，就能省去数据包级 NAT [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/) [[10]](https://github.com/cilium/cilium/blob/main/bpf/bpf_sock.c)。

### 3.1 为什么数据包级 DNAT 每跳都会引入额外开销

拆解传统包级 DNAT 的东西向轨迹：节点 1 上的 `Pod-A`（`10.244.1.4`）请求 `10.96.0.10:80`，命中节点 2 上的 `Pod-B`（`10.244.2.8:8080`）：

1. **客户端协议栈面向虚地址建连**：`Pod-A` 内核创建 `{10.244.1.4:51234 -> 10.96.0.10:80}` 套接字，构造 `SYN` 经 `veth` 进入宿主机命名空间（见 [NET-14](./14-container-cni.md)）。
2. **去程逐包改写与插表**：宿主机 `PREROUTING` 执行 DNAT 把目的改为 `10.244.2.8:8080`、重算校验和，并在 `nf_conntrack` 插入正反向五元组（约 `320 B`）。此后该流发送的每个数据包都要查 `nf_conntrack` 并改写包头。
3. **回程强制逆向还原**：`Pod-B` 返回 `SYN+ACK` 回到节点 1 时，宿主机 Netfilter 要逐包把源地址从 `10.244.2.8:8080` 改回 `10.96.0.10:80`，否则 `Pod-A` 的 TCP 栈收到陌生源地址回包会回复 `RST` 断连。

整条链路上，除了 `Pod-A` 套接字结构体以为对端是 `10.96.0.10:80` 外，物理网络与后端 `Pod-B` 都不需要感知 `ClusterIP`。

### 3.2 `cgroup/connect4` 与 `cgroup/sendmsg4`：在系统调用入口无感替换

Linux 陆续提供了挂载于 cgroup v2 的 `bpf_sock_addr` 钩子：`cgroup/connect4` 始于 `4.17`、`cgroup/sendmsg4` 始于 `4.18`、`cgroup/recvmsg4` 始于 `5.2`、`cgroup/getpeername4` 始于 `5.8` [[11]](https://docs.kernel.org/bpf/libbpf/program_types.html)。开启 `kubeProxyReplacement=true` 后，Cilium 将 eBPF 程序挂在宿主机根 cgroup v2 目录（如 `/run/cilium/cgroupv2`）上，接管全机所有容器发起的套接字调用 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)：

![Cilium 在 connect 阶段改地址，线缆全程零 NAT](assets/15-k8s-service-ebpf/fig-05.svg)

- **TCP 流量（一次改写，全程零 NAT）**：
  1. 进程调用 `connect(fd, 10.96.0.10:80)`，内核刚进入 `sys_connect()`，尚未分配 `sk_buff` 或发 `SYN`。
  2. `cgroup/connect4` 拦截 `struct bpf_sock_addr *ctx`，以 $`O(1)`$ 查 BPF 哈希表 `cilium_lb4_services_v2`。未命中则放行；命中则从后端表选出 `10.244.2.8:8080` [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/) [[10]](https://github.com/cilium/cilium/blob/main/bpf/bpf_sock.c)。
  3. 程序原地覆写 `ctx->user_ip4 = 10.244.2.8` 与 `ctx->user_port = 8080`，并以 64 位 `bpf_get_socket_cookie(ctx)` 为键在 `cilium_lb4_reverse_sk` 记录原虚地址，供 `getpeername4` 向用户态透明返回 `10.96.0.10:80`。
  4. 容器 TCP 栈直接建立 `{10.244.1.4:51234 <-> 10.244.2.8:8080}` 原生连接。线缆上跑的首个 `SYN` 到末尾 `FIN` 全是原生 Pod-to-Pod 报文，零逐包改写、零 `ClusterIP` 连接跟踪；Hairpin 自访问也自然退化为普通本地自连，无需 `0x4000` 伪装 SNAT [[10]](https://github.com/cilium/cilium/blob/main/bpf/bpf_sock.c)。
- **UDP 流量（`sendmsg4` + `recvmsg4` 成对还原）**：
  无连接 UDP 客户端（如 `glibc` DNS 解析器）常不调 `connect()` 而直接调 `sendto()`。Cilium 用 `cgroup/sendmsg4` 将每次发包目标改为 CoreDNS `PodIP:53` 并记录 `socket_cookie`；回包被 `recvfrom()` 读取时，由 `cgroup/recvmsg4` 把源地址还原为 `10.96.0.10:53`，防止 DNS 客户端因响应源 IP 不符而拒收 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。

线上核验 Cilium 服务表与 cgroup 钩子只需两条命令：

```bash
$ cilium service list
ID   Frontend          Service Type   Backend
14   10.96.0.10:80     ClusterIP      1 => 10.244.1.5:8080 (active)
                                      2 => 10.244.2.8:8080 (active)
                                      3 => 10.244.3.12:8080 (terminating)

$ bpftool cgroup tree /run/cilium/cgroupv2 | grep -E 'connect4|sendmsg4|recvmsg4'
    6182  cgroup_inet4_connect      multi   cil_sock4_connect
    6185  cgroup_udp4_sendmsg       multi   cil_sock4_sendmsg
    6187  cgroup_udp4_recvmsg       multi   cil_sock4_recvmsg
```

注意适用边界：Socket LB 仅拦截本机受管 cgroup 内的标准 Socket API；若容器用 `AF_PACKET` / `SOCK_RAW` 原始套接字发包，或流量从集群外部物理网口进入，仍需网卡驱动层 XDP 或 `tc` eBPF 数据包级转发兜底 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。

### 3.3 南北向入站（`NodePort` / `LoadBalancer`）：`Cluster`、`Local` 与 eBPF DSR 权衡

外部流量到达节点物理口时已是成型数据包，必须在客户端源 IP 保留、跨节点均衡度与回程跳数间做取舍 [[12]](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/)：

![外部流量入站选型在源 IP 保留与跨节点均衡间权衡](assets/15-k8s-service-ebpf/fig-06.svg)

1. **`externalTrafficPolicy: Cluster`（默认：全节点均摊，丢源 IP，多 1 跳）**：
   任意节点均可接流并跨机转发给远端 `Node-2` 上的 `Pod-B`（跨机转发多 1 跳）。若入口 `Node-1` 不改源 IP，`Pod-B` 会将公网客户端回包直接从 `Node-2` 发走，客户端因源 IP 对不上当初请求的 `Node-1` 而回 `RST`（见 [NET-02](./02-ip-routing-ecmp.md)）。因此 `Node-1` 强制执行 `SNAT` 将源 IP 伪装成自身节点 IP，迫使回包绕经 `Node-1` 还原。代价是后端丧失真实客户端源 IP，且入口机承受双向带宽瓶颈 [[12]](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/)。
2. **`externalTrafficPolicy: Local`（本地直达：保源 IP，0 跨机跳，强依赖探针）**：
   严禁跨机转发（0 跨机跳），仅交本机 Pod 处理，无需 `SNAT` 即可保留源 IP [[12]](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/)。但有两处局限：① 无本地副本的节点收到包直接丢弃，外部 LB 要对接自动生成的 `healthCheckNodePort`（有就绪副本回 `200`，无则回 `503`），裸机静态 ECMP 未配探针会导致大面积黑洞；② 外部 LB 按节点等权轮询，跑 `1` 个副本的节点与跑 `4` 个副本的节点分到相等流量，导致前者单 Pod 负载高达后者的 `4 倍`，须配 `topologySpreadConstraints` 拉齐每节点副本数。
3. **Cilium eBPF XDP / TC + DSR（直接服务器返回：全节点接流 + 保源 IP + 旁路回程）**：
   入口 `Node-1` 在 XDP 或 `tc` 层选定 `Node-2` 的 `Pod-B` 后不做 SNAT。路由模式下它把原始 `VIP:Port` 写入 IPv4 Option（或 IPv6 扩展头），隧道模式下写入 Geneve 可变长 TLV 头（`dsrDispatch=geneve`，因此隧道 DSR 需将定长 VXLAN 换为 Geneve，见 [NET-08](./08-overlay-evpn-dpu.md)），单跳发往 `Node-2`。`Node-2` 剥离元数据记入本地表并交给 `Pod-B`（看到真实客户端 IP），回包时由 `Node-2` eBPF 将源地址改写为 `VIP:Port` 发回外部客户端，绕开 `Node-1` [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。注意公有云 VPC 若开启源地址防欺骗拦截以 VIP 为源的 DSR 回包，需关闭弹性网卡 Source/Dest Check，或退回默认的 `loadBalancer.mode=snat`；`loadBalancer.mode=hybrid` 仅将 UDP 改为 SNAT、TCP 仍走 DSR，无法绕过 VPC 源地址检查。

## 第 4 章 · Pod 滚动发布的「零停机」为什么还是报 502 / Connection Reset

即便 `Deployment` 配齐了 `maxUnavailable: 0` 与 `readinessProbe`，业务代码也实现了 `SIGTERM` 优雅关停，不少团队每次执行 `kubectl rollout restart` 时，网关仍会稳定冒出一批 `502 Bad Gateway` 或 `Connection reset by peer` [[14]](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) [[15]](https://learnk8s.io/graceful-shutdown)。

### 4.1 并行异步竞态：Kubelet 发 `SIGTERM` 比全网摘流快了 `1–3 秒`

根源在于：删除旧 Pod 的时刻（设为 $`t = 0\text{ s}`$），集群同时触发两条互不等待的异步链路 [[14]](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) [[15]](https://learnk8s.io/graceful-shutdown)：

![滚动发布报错源于 SIGTERM 早于全网摘流完成](assets/15-k8s-service-ebpf/fig-07.svg)

对照时序轴（示意时序，横轴 `0 s` 至 `16 s`，刻度 `0`、`3`、`8`、`12`、`16 s`）：

- **本机杀进程链路（百毫秒级）**：宿主机 `kubelet` Watch 到 Pod 进入 `Terminating`，若未配 `preStop`，立即向容器 `PID 1` 发送 `SIGTERM`。主流框架（Nginx、Tomcat、Go `http.Server.Shutdown`）收到信号在 $`t = 0..1\text{ s}`$ 内立即关闭监听套接字，拒绝新建连接。
- **全网数据面摘流链路（耗时约 `3 s`）**：`endpointslice-controller` 将该端点标为 `ready: false, terminating: true` 写回 etcd（约至 $`t = 1\text{ s}`$），随后全集群节点的 `kube-proxy`、Cilium 以及直接订阅 `EndpointSlice` 的 Ingress / Envoy 网关经节流窗口异步更新规则，直到约 $`t = 3\text{ s}`$（示意耗时）全网才摘除该旧 `PodIP` [[15]](https://learnk8s.io/graceful-shutdown)。

在 $`t = 1\text{ s}`$ 到 $`t = 3\text{ s}`$ 这 `2 s` 空窗期内，尚未同步完规则的远端节点和入口网关继续把新建 `SYN` 或复用请求打向已关闭监听端口的旧 Pod，直接撞上内核 `TCP RST`，网关随即抛出 `502`。

### 4.2 实现零报错下线的三项保障措施

1. **配置 `preStop: sleep 5–10 s`（图中取 `sleep 8 s`）推迟关栈**：
   `kubelet` 保证先跑完 `preStop` 再发 `SIGTERM`，而控制面摘流在 $`t = 0\text{ s}`$ 已同步启动 [[14]](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)。在 $`t = 0..8\text{ s}`$ 内进程未收信号，照常接纳并处理 $`t = 0..3\text{ s}`$ 到达的在途请求；到 $`t = 8\text{ s}`$ 发 `SIGTERM` 时全网已摘流完毕，随后经 $`t = 8..12\text{ s}`$ 至 $`t = 14\text{ s}`$ 排空存量长连接（发 HTTP/2 `GOAWAY` 或 `Connection: close`），于 $`t = 14..16\text{ s}`$ 零报错退出。
2. **留足总宽限期并严防 `/bin/sh` 吞信号**：
   `terminationGracePeriodSeconds`（默认 `30 s`）从 $`t = 0\text{ s}`$ 起算，要大于 `preStop + 最大慢请求排空耗时`。同时容器 `command` 应使用 exec 数组格式 `["/app/server"]` 让业务进程直接作为 `PID 1` 接收信号，避免经 `sh -c` 启动时壳进程不转发 `SIGTERM`、等满 `30 s` 后被 `SIGKILL` 强制终止。
3. **启用 KEP-1669（`ProxyTerminatingEndpoints`）兜底空窗**：
   在 `externalTrafficPolicy: Local` 节点最后一个副本进入 `Terminating`、而外部云 LB 探针（需 `10 s`）尚未摘流时，KEP-1669（K8s `v1.28` GA）让 `kube-proxy` 自动回退使用 `serving: true && terminating: true` 的退出中 Pod 继续接流，堵住云 LB 探针延迟黑洞 [[13]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/1669-proxy-terminating-endpoints)。

```yaml
spec:
  terminationGracePeriodSeconds: 45   # 必须 > preStop(8s) + 最大请求排空耗时(25s)
  containers:
  - name: api-server
    command: ["/app/api-server"]      # 数组形式确保业务直任 PID 1 接收 SIGTERM
    readinessProbe:
      httpGet: { path: /readyz, port: 8080 }
      periodSeconds: 3
      failureThreshold: 2
    lifecycle:
      preStop:
        exec: { command: ["sh", "-c", "sleep 8"] }
```

### 4.3 无状态 UDP 服务（CoreDNS / QUIC）重启后的陈旧 `conntrack` 黑洞

UDP 无连接状态机。若客户端复用固定源端口向 `ClusterIP:53` 高频发包，双向通信持续活跃后，宿主机 `nf_conntrack` 会将该五元组升为 `[ASSURED]`，超时从默认 `nf_conntrack_udp_timeout = 30 s` 拉长至 `nf_conntrack_udp_timeout_stream = 120 s`（旧内核曾为 `180 s`）[[18]](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)。在旧内核中首次响应即置位，现行内核 `net/netfilter/nf_conntrack_proto_udp.c` 则要求流建立超过 `2 s` 仍活跃。当后端 CoreDNS Pod 重建消亡后，只要客户端重试间隔短于 `120 s`，每次重试包都会命中旧 `conntrack` 条目发往死亡 IP，同时把该死亡条目的倒计时重新刷满 `120 s`，形成持续自锁黑洞。新版 `kube-proxy` 会在端点移除时调 Netlink 删表，异常残留时可手动执行 `conntrack -D -p udp` 清除。Cilium 对无连接 UDP 经 `cgroup/sendmsg4` 每次发包实时查 BPF Map，可避开该问题；若客户端通过 `connect()` 建立已连接 UDP 套接字，则仍在 `cgroup/connect4` 绑定后端，后端销毁时需依赖 Cilium Socket Termination 清理 [[9]](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)。

### 4.4 【公开事故】OpenAI 遥测变更打满 Kubernetes API Server 与节点 DNS 缓存遮蔽中断 `4 h 22 min`（`2024-12-11`）

`2024-12-11 15:16`–`19:38 PST`（总时长 `4 h 22 min`），OpenAI 旗下 API、ChatGPT 与 Sora 全部服务发生严重降级或完全不可用（ChatGPT 与 Sora 于 `19:01 PST` 完全恢复，API 全模型于 `19:38 PST` 完全恢复） [[22]](https://status.openai.com/incidents/ctrsv3lwd797)。

`15:12 PST`，工程团队向全球数百个 Kubernetes 集群发布一套用于采集控制面细粒度指标的新遥测服务。由于配置缺陷，该服务令集群内每台节点同时执行高开销的 Kubernetes API 查询，且查询成本随集群规模扩大而增长；在拥有数千节点的大型生产集群中，并发 API 请求迅速压垮 Kubernetes API Server 并拖垮控制面 [[22]](https://status.openai.com/incidents/ctrsv3lwd797)。尽管 Kubernetes 数据面理论上可独立于控制面运行，但集群内服务发现依赖读取控制面状态的 DNS；更具迷惑性的是，变更虽已在预发小集群验证通过，但该过载只在超大规模集群显现，且每台节点的本地 DNS 缓存靠陈旧记录继续应答、把可见故障遮蔽了约 `20 min`，令发布得以推满全网，直至缓存集中过期后全集群服务间通信大面积失效 [[22]](https://status.openai.com/incidents/ctrsv3lwd797)。团队通过并行缩小集群规模降低聚合 API 负载、从网络层封堵对 Kubernetes 管理 API 的访问以切断异常请求，以及扩容 API Server 完成恢复。这一复盘表明，发布集群级 DaemonSet 时不能只盯节点 CPU/内存与短期可用性，还须把 API Server 负载纳入灰度健康门禁，并防节点本地缓存掩盖早期雪崩。

## 第 5 章 · 四层连接复用导致负载严重倾斜：gRPC / HTTP/2 长连接为什么打不匀 ClusterIP

即便升级到 `nftables` 或 Cilium Socket LB，gRPC 服务在大促扩容后仍常出现一类告警：下游从 `1` 副本扩至 `3` 副本后，存量 `Pod-1` 独自承接 `10,000 RPS`（CPU `100%` 跑满），而新扩容的 `Pod-2`、`Pod-3` 新建连接为 `0`、持续 `0 RPS` 空转 [[16]](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/)。

### 5.1 协议层错配：四层 Service 只均衡「连接」，不均衡「请求」

无论 `iptables` 首包 DNAT、`IPVS` 哈希还是 Cilium `connect4` 改写，所有四层 `ClusterIP` 仅在建立 TCP 连接时选一次后端，后续绝不拆解应用层协议帧 [[16]](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/)：

![四层转发只按新建连接分流，HTTP/2 多路复用会锁死单副本](assets/15-k8s-service-ebpf/fig-08.svg)

HTTP/1.1 因单连接串行处理，高并发连接池需频繁建立成百上千条连接，能被四层均匀打散。而 gRPC 基于 HTTP/2 多路复用，单个 `grpc.ClientConn` 默认只建立并复用 1 条 TCP 长连接，通过 `Stream ID` 在单连接上并发承载 `10,000 RPS` 并靠 `PING` 帧保活数天。一旦下游扩容或滚动重启时连接集中落到 `Pod-1`，只要旧连接不断，客户端就不会触发新 `connect()`，流量便一直固定在 `Pod-1` 上。

### 5.2 三种工程破局方案对比

1. **Headless Service（`clusterIP: None`）+ 客户端 `dns:///` 轮询**：
   无头服务让 CoreDNS 直接返回全部就绪 `PodIP` 的 `A` 记录集合 [[20]](https://kubernetes.io/docs/concepts/services-networking/service/#headless-services)；gRPC 客户端必须显式声明 `round_robin`（默认 `pick_first` 仍只连首 IP），由 SDK 为每个 `PodIP` 建独立子连接按请求轮询 [[16]](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/) [[17]](https://grpc.io/docs/guides/custom-load-balancing/)：

```go
conn, err := grpc.NewClient(
    "dns:///payment-grpc-headless.prod.svc.cluster.local:8080",
    grpc.WithDefaultServiceConfig(`{"loadBalancingConfig": [{"round_robin":{}}]}`),
)
```

2. **服务端配置 `MAX_CONNECTION_AGE` 周期平滑换连（零客户端改造首选）**：
   保留普通 `ClusterIP`，在 gRPC 服务端设置 `MaxConnectionAge`（如 `2–5 分钟`，内置 `±10%` 抖动防惊群）[[19]](https://github.com/grpc/proposal/blob/master/A9-server-side-conn-mgt.md)。到期后服务端发送 `HTTP/2 GOAWAY` 帧，客户端无损排空在途 RPC 后自动重调 `connect(ClusterIP)`，触发内核按最新 `EndpointSlice` 重新均摊：

```go
srv := grpc.NewServer(grpc.KeepaliveParams(keepalive.ServerParameters{
    MaxConnectionAge:      3 * time.Minute,  // 约每 3 分钟发 GOAWAY 触发客户端重建连接选路
    MaxConnectionAgeGrace: 15 * time.Second, // 留 15 秒无损排空在途慢请求
}))
```

3. **接入七层代理或服务网格（Envoy / Cilium L7 / Ambient Mesh）**：
   要求扩容秒级接流、按最少在途请求（Least Request）均衡及 gRPC 状态码重试的核心服务，需由七层代理终结并拆解 HTTP/2 Stream 分发至后端全连接池 [[16]](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/)（详见 [NET-16](./16-gateway-service-mesh.md)）。

## 第 6 章 · Runbook：Kubernetes Service 转发不通、源 IP 丢失与滚动发布报错排障清单

遇到 `Service` 访问不通、源 IP 丢失、发版偶发 `502` 或长连接偏斜时，严格按以下四路排障决策树与 12 项核查清单逐层定界：

![Service 故障按端点、数据面、源地址与生命周期四路排查](assets/15-k8s-service-ebpf/fig-09.svg)

- [ ] **1. 核查控制面 `EndpointSlice` 就绪切片与端口对齐**：执行 `kubectl get endpointslices -n <ns> -l kubernetes.io/service-name=<svc> -o yaml`。判据：至少存在 `conditions.ready: true` 的地址，且 `ports[].port` 与容器内 `ss -lntup` 监听端口一致；副本数 `> 1000` 时确认自研组件未读取被截断在 `1000` 上限的旧 `v1.Endpoints`。
- [ ] **2. 校验 `selector` 标签匹配与就绪探针抖动**：用 `kubectl get svc <svc> -o wide` 取出选择器，核对 `kubectl get pods -l <selector>` 及 `kubectl describe pod` 事件。判据：命中 Pod 数 `> 0`，且无 `Readiness probe failed` 周期性翻转。
- [ ] **3. 审计 `kube-proxy` 模式与规则同步延迟**：节点执行 `curl -s http://127.0.0.1:10249/proxyMode` 与 `/metrics | grep network_programming_duration`。判据：同步延迟 P99 必须 `< 1 s`；若服务破 `10,000` 且 `iptables` 同步常超 `3–5 s`，升级至 K8s `v1.33+` `nftables` 模式或 Cilium eBPF。
- [ ] **4. 按生效后端核验宿主机内核映射表**：`iptables` 查 `iptables-save -t nat | grep <ClusterIP>`；`nftables` 查 `nft list table ip kube-proxy`；`IPVS` 查 `ipvsadm -Ln -t <ClusterIP>:<Port>`；Cilium 查 `cilium service list`。判据：内核活跃后端必须与 `EndpointSlice` 就绪集 1:1 一致。
- [ ] **5. 检查 Cilium Socket LB 的 cgroup v2 挂载树**：执行 `cilium status` 与 `bpftool cgroup tree /run/cilium/cgroupv2 | grep cil_sock`。判据：确认 `cil_sock4_connect`、`cil_sock4_sendmsg`、`cil_sock4_recvmsg` 均在根 cgroup 生效，防止挂载点漂移导致 `ClusterIP` 直走默认路由超时。
- [ ] **6. 排查 `IPVS` 整 `1 s` 建连毛刺与 `kube-ipvs0` 路由泄露**：检查 `sysctl net.ipv4.vs.conn_reuse_mode`、`uname -r` 与主机 BGP 配置。判据：低于 `5.9` 内核需规避 `TIME_WAIT` 端口复用触发的首包 `SYN` 静默丢弃（`1000 ms` 毛刺）；FRR/BIRD 必须过滤 `kube-ipvs0` 禁宣虚地址。
- [ ] **7. 验证 Pod 自访问（Hairpin NAT）连通性**：在 Pod 内请求自身所属 `ClusterIP:Port`，宿主机核查 `/sys/class/net/veth*/brport/hairpin_mode` 与 `net.bridge.bridge-nf-call-iptables`。判据：网桥 CNI 必须开启 `hairpin_mode=1` 或启用 `0x4000` 伪装回环，避免 `1/k` 概率命中自身时挂死。
- [ ] **8. 定界南北向源 IP 丢失与 `Local` 空节点丢包**：执行 `kubectl get svc <svc> -o jsonpath='{.spec.externalTrafficPolicy}{"\t"}{.spec.healthCheckNodePort}\n'`。判据：`Cluster` 必因跨机 SNAT 覆盖源 IP；切 `Local` 必须确保外部 LB 探测 `healthCheckNodePort` 且配 `topologySpreadConstraints` 均摊副本，高吞吐入口优先开 Cilium eBPF DSR。
- [ ] **9. 根治滚动发布偶发 `502` 摘流竞态**：核查 Deployment 的 `preStop`、`terminationGracePeriodSeconds` 与容器 `PID 1`。判据：配置 `preStop: sleep 5–10 s`（如 `8 s`，晚于全网约 `3 s` 摘流收敛），确保业务直任 `PID 1` 处理 `SIGTERM`，且总宽限期大于 `preStop + 最大请求排空时间`。
- [ ] **10. 拔除 UDP 服务重启残留的陈旧 `conntrack` 黑洞**：在客户端宿主机敲 `conntrack -L -p udp --orig-dst <ClusterIP>`。判据：若发现映射仍指向已销毁 `PodIP` 且被重试包续期在 `30–120 s`，立即执行 `conntrack -D -p udp --orig-dst <ClusterIP> --dst-nat <DeadPodIP>` 清除。
- [ ] **11. 治理 HTTP/2 与 gRPC 长连接负载倾斜**：对比各后端容器 `ss -tan state established | wc -l` 与 CPU。判据：若单副本 `100%` 满载而新扩容副本 `0` 连接闲置，短期在服务端配 `MaxConnectionAge = 2–5 min` 发 `GOAWAY` 重连，长期切 `clusterIP: None` + `dns:///` `round_robin` 或七层网格。
- [ ] **12. 跨层抓包与 eBPF 丢包原因码终极取证**：同步执行 `tcpdump -nn -i any '(host <ClusterIP> or host <PodIP>) and port <Port>' -c 50`，或运行 `pwru` / `cilium monitor --type drop,trace`。判据：定位首包未改写、回包未还原或触发 `RST` 的精确内核钩子位置（详见 [NET-17](./17-netpol-ebpf-observability.md)）。

## 延伸阅读

- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：深入 Netfilter 五钩子优先级、`nf_conntrack` 哈希桶锁竞争、利特尔法则内存核算与 `TIME_WAIT` 端口复用。
- [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)：数据包完成 `ClusterIP -> PodIP` 地址转换后穿过 `veth`、IPVLAN 或 Cilium Host-Routing 的底层路径。
- [NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)：四层 `Service` 之上，七层 Gateway API、Envoy 与无 Sidecar 网格如何接管 HTTP/2 请求级均衡与灰度治理。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：CoreDNS 五秒超时竞态源码剖析、NetworkPolicy 与 Service DNAT 的先后交互及 `pwru`/Hubble 排障实战。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：连接跟踪容量、吞吐排队与扇出算术公式汇总及 `tools/arith.py` 复算工具。
- [SRE-RunBook｜第 18 章：Kubernetes 集群稳定性与滚动发布工程护栏](https://zyaochen.github.io/sre-runbook/18-kubernetes-sre/)：应用探针、PDB、HPA 冷却窗口与控制面限流保护的跨层稳定性实践。

## 参考文献

[1] Kubernetes Documentation. Virtual IPs and Service Proxies (2025) [https://kubernetes.io/docs/reference/networking/virtual-ips/](https://kubernetes.io/docs/reference/networking/virtual-ips/)

[2] Rob Scott & freehan. KEP-752: EndpointSlice API (Kubernetes Enhancement Proposals, 2019–2021) [https://www.kubernetes.dev/resources/keps/752/](https://www.kubernetes.dev/resources/keps/752/)
[3] Rob Scott. Scaling Kubernetes Networking With EndpointSlices (Kubernetes Blog, 2020) [https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/](https://kubernetes.io/blog/2020/09/02/scaling-kubernetes-networking-with-endpointslices/)

[4] Dan Winship. KEP-3866: Add an nftables-based kube-proxy backend (Kubernetes Enhancements, 2023–2025) [https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/3866-nftables-proxy)

[5] Dan Winship. NFTables mode for kube-proxy (Kubernetes Blog, 2025) [https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/](https://kubernetes.io/blog/2025/02/28/nftables-kube-proxy/)

[6] Jun Du, Haibin Xie & Wei Liang. IPVS-Based In-Cluster Load Balancing Deep Dive (Kubernetes Blog, 2018) [https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/](https://kubernetes.io/blog/2018/07/09/ipvs-based-in-cluster-load-balancing-deep-dive/)

[7] Linux Kernel Organization. IPVS Sysctl Variables — conn_reuse_mode and expire_nodest_conn (2024) [https://docs.kernel.org/networking/ipvs-sysctl.html](https://docs.kernel.org/networking/ipvs-sysctl.html)

[8] Netfilter Project. nft(8) — Administration Tool of the Packet Filtering and Classification Framework (Verdict Maps) (2024) [https://www.netfilter.org/projects/nftables/manpage.html](https://www.netfilter.org/projects/nftables/manpage.html)

[9] Cilium Documentation. Kubernetes Without kube-proxy — Socket-Level LB, XDP Acceleration and DSR (2025) [https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/)

[10] Cilium Authors. bpf/bpf_sock.c — Socket-Level Load Balancing eBPF Implementation (GitHub, Cilium) [https://github.com/cilium/cilium/blob/main/bpf/bpf_sock.c](https://github.com/cilium/cilium/blob/main/bpf/bpf_sock.c)
[11] Linux Kernel Organization. Program Types and ELF Sections — BPF_PROG_TYPE_CGROUP_SOCK_ADDR (Linux Kernel Documentation) [https://docs.kernel.org/bpf/libbpf/program_types.html](https://docs.kernel.org/bpf/libbpf/program_types.html)

[12] Kubernetes Documentation. Create an External Load Balancer — Preserving the Client Source IP (2025) [https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/](https://kubernetes.io/docs/tasks/access-application-cluster/create-external-load-balancer/)

[13] Andrew Sy Kim. KEP-1669: Proxy Terminating Endpoints (Kubernetes Enhancements, 2020–2023) [https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/1669-proxy-terminating-endpoints](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/1669-proxy-terminating-endpoints)

[14] Kubernetes Documentation. Pod Lifecycle — Pod Termination and preStop Hooks (2025) [https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)

[15] Daniele Polencic. Graceful shutdown in Kubernetes (LearnKube / Learnk8s, 2024) [https://learnk8s.io/graceful-shutdown](https://learnk8s.io/graceful-shutdown)

[16] William Morgan. gRPC Load Balancing on Kubernetes without Tears (Kubernetes Blog, 2018) [https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/](https://kubernetes.io/blog/2018/11/07/grpc-load-balancing-on-kubernetes-without-tears/)

[17] gRPC Project. Custom Load Balancing Policies (gRPC Documentation) [https://grpc.io/docs/guides/custom-load-balancing/](https://grpc.io/docs/guides/custom-load-balancing/)

[18] Linux Kernel Organization. Netfilter Conntrack Sysfs variables (Linux Kernel Documentation) [https://docs.kernel.org/networking/nf_conntrack-sysctl.html](https://docs.kernel.org/networking/nf_conntrack-sysctl.html)

[19] gRPC Project. gRPC Proposal A9: Server-side Connection Management [https://github.com/grpc/proposal/blob/master/A9-server-side-conn-mgt.md](https://github.com/grpc/proposal/blob/master/A9-server-side-conn-mgt.md)

[20] Kubernetes Documentation. Service — Headless Services [https://kubernetes.io/docs/concepts/services-networking/service/#headless-services](https://kubernetes.io/docs/concepts/services-networking/service/#headless-services)

[21] Kubernetes Issue #81775 & Linux Kernel Commit f0a5e4d7a594. IPVS conn_reuse_mode 1s SYN delay on TIME_WAIT port reuse (2019–2020) [https://github.com/kubernetes/kubernetes/issues/81775](https://github.com/kubernetes/kubernetes/issues/81775)

[22] OpenAI. Incident Report: API, ChatGPT & Sora Facing Issues (December 11, 2024) [https://status.openai.com/incidents/ctrsv3lwd797](https://status.openai.com/incidents/ctrsv3lwd797)

---

上一篇：[NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md) · [目录](./README.md) · 下一篇：[NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)


