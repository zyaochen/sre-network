# NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型

> 容器网络并非独立于操作系统的黑盒虚拟层。它以 Linux 网络命名空间（`netns`）隔离协议栈，用 `veth`、`netkit`、`IPVLAN` 或 SR-IOV VF 连通宿主机边界，再通过 Overlay 隧道、Underlay BGP 直通或云厂商弹性网卡（ENI），将“任意 Pod 免 NAT 互通”映射到物理网络与云基础设施上。
>
> 本篇从 `iproute2` 手工搭建容器网络出发，依次拆解 `veth` 软中断开销与 Linux `6.7+` `netkit` / `bpf_redirect_peer` 快径、`MACVLAN` / `IPVLAN` / Multus 双网卡隔离、Overlay / BGP / 云 VPC ENI 三种跨节点数据面选型、CNI `v1.1.0` 生命周期与 IPAM 泄漏治理，以及 `nsenter` 与 `@if` 双点无侵入抓包清单。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **Kubernetes“免 NAT 三不变量”消除了端口冲突，也将十倍级寻址压力下沉给 CNI**。任意 Pod 间免 NAT 直通、Node 与同机 Pod 免 NAT 直通、Pod 自见与他见 IP 一致[[1]](https://kubernetes.io/docs/concepts/services-networking/#the-kubernetes-network-model)，使集群路由规模从千节点级跃升至十万 Pod `/32` 级。
- **传统 `veth` 跨命名空间必经软中断二次入队，Linux `6.7+` `netkit` 与 eBPF 将其压成同核直推**。经典 `veth` 调用 `enqueue_to_backlog` 触发 `NET_RX_SOFTIRQ` 二次过栈。入向由 Cilium `bpf_redirect_peer` 从物理口直投容器；出向由 Linux `6.7+` 内核 `netkit` 在容器发送栈内直接执行 eBPF 查表与重定向推入物理口发送环，绕开 backlog 与冗余 Netfilter[[4]](https://lwn.net/Articles/949960/) [[5]](https://docs.cilium.io/en/stable/operations/performance/tuning/)。
- **大规模直通优先选 `IPVLAN L3/L3S` 而非 `MACVLAN`，高带宽负载用 Multus 拆出 `net1` 专网**。`MACVLAN` 每 Pod 随机 MAC 在云端会撞防欺骗丢包，在裸金属机房易占满 ToR MAC 表。`IPVLAN` 共享宿主机 `eth0` 单 MAC，`L3S` 兼顾零广播转发与 `conntrack` 兼容[[6]](https://docs.kernel.org/networking/ipvlan.html)。AI 训练可用 Multus 保持 `eth0` 走管理网，`net1` 独占 `200/400 Gbps` SR-IOV RoCEv2 专网[[8]](https://github.com/k8snetworkplumbingwg/multus-cni)。
- **跨节点数据面各有代价：Overlay 付 `50 B` 封装开销换解耦，BGP 占用物理路由表换线速，云 ENI 受制于配额与限流**。`1500 B` 物理链路下 VXLAN/GENEVE 内层 MTU 降至 `1450 B`（载荷率 `91.68%`）[[10]](https://datatracker.ietf.org/doc/html/rfc7348)；BGP 直通实现 `0 B` 封装与真实 Pod IP 可见[[12]](https://docs.tigera.io/calico/latest/networking/determine-best-networking)。AWS ENI 在 `m5.large`（`3×9 = 27` 个辅助 IP）上会限制密度，需结合 `/28` 前缀委派（单槽 `16` 个 IP，最高 `432` 个 IP）与 `WARM_IP_TARGET`，在扩容速度与 `/24` 子网可用地址（AWS 保留 `5` 个地址，可用 `251` 个 IP）损耗间取平衡[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)。
- **生产排障不要向精简镜像装包，应借 `nsenter` 挂载 Netns 并按 `@if` 索引双点抓包**。通过 `crictl inspectp` 取宿主 PID 后执行 `nsenter -t <pid> -n`，或用 `kubectl debug --profile=netadmin` 挂临时容器[[19]](https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/)，再凭 `eth0@if42` 锁定宿主机 `cali*`/`lxc*` 定界。

本文承接 [NET-05](./05-linux-netstack.md) 与 [NET-08](./08-overlay-evpn-dpu.md)，按四个网络运维维度展开容器网络。连通与寻址拆解 Pod `/32` 路由、代理 ARP、隧道/BGP/ENI 寻址与双栈；容量与排队核算 `veth` backlog 开销、`50 B / 20 B` 封装载荷率、ENI 槽位上限与 API 限流；故障域与收敛剖析节点硬掉电 IPAM 泄漏、`/24` 子网枯竭与双网卡隔离；可观测与排查建立 `CNI GC` 自愈核查、`nsenter` 进入 Netns 与 `@if` 对照抓包规程。

![Pod 网络把无 NAT 三不变量拆进四层内核与底座协同](assets/14-container-cni/fig-01.svg)

| 章节 | 回答的线上问题 | 关键机制与标准 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · Netns 与 veth/netkit | 容器网卡怎样隔离？为何传统 `veth` 吃软中断？`netkit` 快在哪？ | `ip-netns`、`bpf_redirect_peer`、Linux `6.7+` `netkit` | `ip netns`、`bpftool net`、`/proc/net/softnet_stat` |
| 第 2 章 · MACVLAN / IPVLAN / Multus | 何时绕开 `veth`？为何公有云禁 `MACVLAN`？GPU Pod 怎样挂双网卡？ | `IPVLAN L2/L3/L3S`、Multus NAD、SR-IOV VF | `ip -d link`、`kubectl get net-attach-def` |
| 第 3 章 · 跨节点数据面选型 | Overlay、BGP 直通与云 VPC ENI 怎么选？小机型为何跑不满 `110` Pod？ | VXLAN `4789`、IPIP `4`、BGP RR、ENI `/28` 前缀 | `calicoctl node status`、`cilium status`、`aws ec2` |
| 第 4 章 · CNI 生命周期与 IPAM | 新 Pod 卡在 `ContainerCreating` 谁之过？节点掉电为何漏 IP？ | CNI Spec `v1.1.0` (`ADD/DEL/GC`)、Dual-Stack | `crictl pods`、`/var/lib/cni/networks`、`kubectl get ciliumnodes` |
| 第 5–6 章 · 无侵入抓包与 Runbook | Distroless 容器没 `tcpdump` 怎么抓包？宿主机几百张 `cali*` 哪张是它？ | `nsenter -t <pid> -n`、`@if` 索引、`kubectl debug` | `lsns -t net`、`nsenter`、`tcpdump -ni` |

## 第 1 章 · 容器网络内核机制：Linux netns、veth pair、Linux Bridge 与逐跳开销

剥离 kubelet、containerd 与各类 CNI 守护进程的外壳后，单机容器网络的底层全部由标准 Linux 内核网络原语拼装而成。理解这些原语在内核协议栈中的函数调用链，是定位同机高延迟与软中断上升的前提。

### 1.1 Kubernetes 网络模型三不变量：为什么抛弃 Docker 端口映射

早期单机容器引擎默认用 `docker0` 网桥加宿主机 `iptables MASQUERADE` 端口映射：容器藏在 `172.17.0.0/16` 后方，对外争抢宿主机端口（`-p 8080:80`）。扩展至千节点级微服务时，端口协调、容器自见 IP 与外部所见宿主机 IP 分裂以及双向 NAT 状态膨胀使运维失控。Kubernetes 由此确立扁平免 NAT 模型（IP-per-Pod），要求所有 CNI 满足三条不变量[[1]](https://kubernetes.io/docs/concepts/services-networking/#the-kubernetes-network-model)：

1. **Pod 间免 NAT 直通**：同机或跨节点任意两个 Pod 直接以对端 Pod IP 通信，中途无 SNAT/DNAT。
2. **Node 与 Pod 免 NAT 直通**：宿主机守护进程（`kubelet` 探针、监控代理）免 NAT 直连本机任意 Pod，反之亦然（出公网仍可按需 SNAT）。
3. **自见与他见地址一致**：Pod 内进程查到的自身 IP 与对端收包看到的源 IP 完全一致。

Pod 是最小网络分配单元：主容器、日志采集与 Mesh Sidecar 共享由 Pause 沙箱持有的同一个 `netns`，共用 `lo`、`eth0` 与端口空间，同 Pod 跨容器走 `127.0.0.1` 内存回环，无虚拟网卡开销。

### 1.2 徒手用 `iproute2` 拼出两套同机容器网络：Linux Bridge 交换 vs 纯三层 `/32` 路由

在没有 Kubernetes 和任何 CNI 插件的裸 Linux 主机上，仅凭 `iproute2` 的 10 条命令即可重现主流 CNI 的两种单机数据面形态[[3]](https://man7.org/linux/man-pages/man8/ip-netns.8.html) [[7]](https://developers.redhat.com/blog/2018/10/22/introduction-to-linux-interfaces-for-virtual-networking)。

#### 形态 A：虚拟网桥二层交换模式（Flannel `bridge` / Cilium 网桥遗留模式原理）

Linux 网络命名空间（`netns`）会将网络设备列表、IPv4/IPv6 协议栈、路由表（FIB）、ARP/NDP 邻居表、`iptables/nftables` 规则集、`conntrack` 状态表、Socket 哈希表以及 `/proc/sys/net/*` 内核参数隔离出独立实例[[3]](https://man7.org/linux/man-pages/man8/ip-netns.8.html)。要连通隔离的 `netns` 与宿主机根命名空间（Root Netns），最常见的管道是 `veth pair`（Virtual Ethernet Pair），即一对成对创建的虚拟网口，从一端写入的以太网帧会从另一端发出：

```bash
# 1. 创建两个 Pod netns 与宿主机二层网桥 cni0 (10.244.1.1/24)
ip netns add pod-a && ip netns add pod-b
ip link add cni0 type bridge && ip addr add 10.244.1.1/24 dev cni0 && ip link set cni0 up

# 2. 创建 veth pair，容器端入 netns 改名 eth0，宿主端挂入 cni0
ip link add veth-a type veth peer name eth0 netns pod-a
ip link add veth-b type veth peer name eth0 netns pod-b
ip link set veth-a master cni0 up && ip link set veth-b master cni0 up

# 3. 各 Pod netns 内配地址并把默认网关指向 cni0
ip -n pod-a link set lo up && ip -n pod-a addr add 10.244.1.10/24 dev eth0 && ip -n pod-a link set eth0 up
ip -n pod-a route add default via 10.244.1.1
ip -n pod-b link set lo up && ip -n pod-b addr add 10.244.1.11/24 dev eth0 && ip -n pod-b link set eth0 up
ip -n pod-b route add default via 10.244.1.1
```

此时 `pod-a`（`10.244.1.10`）访问 `pod-b`（`10.244.1.11`）走 `/24` 直连路由触发 ARP 广播，经 `veth-a` 进 `cni0` 网桥按 FDB（`bridge fdb show br cni0`）二层转发。注意：若加载了 `br_netfilter` 且 `net.bridge.bridge-nf-call-iptables = 1`（防同桥 Pod 访问自身 ClusterIP 回环死锁），纯二层过桥帧也会被拉入宿主机三层 `iptables/conntrack`，产生额外状态开销。

#### 形态 B：无网桥每 Pod `/32` 纯三层路由模式（Calico `cali*` / Cilium `lxc*`）

大规模 CNI（Calico、Cilium、AWS VPC CNI）普遍废除 Linux Bridge，由宿主机直接持有每张 `veth`（`cali*` / `lxc*`）的 `/32` 主机路由[[12]](https://docs.tigera.io/calico/latest/networking/determine-best-networking) [[13]](https://docs.cilium.io/en/stable/network/concepts/routing/)：

```bash
# 1. 创建无网桥路由式 Pod netns 与 veth pair
ip netns add pod-routed
ip link add cali01 type veth peer name eth0 netns pod-routed

# 2. 宿主机侧 cali01 不配任何业务 IP！仅开启代理 ARP 或固定虚拟网关 MAC（如 ee:ee:ee:ee:ee:ee）
ip link set cali01 address ee:ee:ee:ee:ee:ee up
sysctl -w net.ipv4.conf.cali01.rp_filter=2
sysctl -w net.ipv4.conf.cali01.proxy_arp=1

# 3. 容器内配置 /32 地址，并用哑网关 169.254.1.1 + onlink 引导所有出向流量进 eth0
ip -n pod-routed link set lo up
ip -n pod-routed addr add 10.244.2.25/32 dev eth0
ip -n pod-routed link set eth0 up
ip -n pod-routed route add 169.254.1.1 dev eth0 scope link
ip -n pod-routed route add default via 169.254.1.1 dev eth0 onlink

# 4. 宿主机根命名空间写入一条指向 cali01 的精确 /32 主机路由
ip route add 10.244.2.25/32 dev cali01 scope link
```

该设计同时解决两件事：一是消除二层广播与 MAC 伪造，容器配 `/32` 掩码，连访问同机 `10.244.2.26` 都走虚构下一跳 `169.254.1.1`，宿主机 `cali01` 借 `proxy_arp=1` 代答自身 MAC `ee:ee:ee:ee:ee:ee`，数百张 `cali*` 不消耗网关 IP；二是契合三层策略与路由聚合，进出包必经三层引擎或 eBPF TC 钩子，宿主机对外仅通告 `/24` 或 `/26` 聚合块，对内按 `/32` 分流。

### 1.3 传统 `veth` 的性能开销：二次入队与 `NET_RX_SOFTIRQ` 软中断

传统 `veth`（`drivers/net/veth.c`）在高 PPS 微服务下存在可观的内核路径损耗[[4]](https://lwn.net/Articles/949960/) [[5]](https://docs.cilium.io/en/stable/operations/performance/tuning/)。结合 [NET-05](./05-linux-netstack.md) 追踪一次容器出向发包（`Pod eth0 -> Host cali01 -> Host eth0`）：

1. **第一遍过栈（Pod Netns）**：`sendmsg()` 完成容器内 TCP 分段、路由与 Netfilter 检查，调用 `veth_xmit()`。
2. **跨界异步入队（`enqueue_to_backlog`）**：`veth_xmit()` 翻转设备指针为 `cali01`，调 `__netif_rx() -> enqueue_to_backlog()` 塞入当前 CPU 的 `softnet_data.input_pkt_queue`（受 `netdev_max_backlog` 限制），唤醒 `NET_RX_SOFTIRQ` 软中断。
3. **第二遍过栈（Host Root Netns）**：软中断 `process_backlog()` 取出 `skb`，在宿主机重走完整三层栈，依次穿越 `PREROUTING`（`conntrack/iptables`）、FIB 查表、`FORWARD` 与 `POSTROUTING`，最后送入物理口 `eth0` TX Ring。

仅跨出本机沙箱，每个包就要承受两次协议栈遍历、两次 Netfilter 匹配及一次异步 backlog 软中断切换，高并发下 `/proc/net/softnet_stat` 第 `2` 列易丢包且破坏 CPU 缓存局部性。

### 1.4 破局：`bpf_redirect_peer` 与 Linux `6.7+` `netkit` 可编程设备

为了省去这段软中断回环路径，Cilium 与 Linux 内核网络维护者分两代完成了内核旁路快径演进[[4]](https://lwn.net/Articles/949960/) [[5]](https://docs.cilium.io/en/stable/operations/performance/tuning/)：

- **第一代（Linux `5.10+`，Cilium eBPF Host-Routing）**：入向在物理口 TC ingress 调用 `bpf_redirect_peer()`，一步跨过宿主机协议栈与 `veth` backlog 直投容器 `eth0`。出向在宿主机侧 `lxc*` TC ingress 调用 `bpf_fib_lookup()` 查 FIB 改写 MAC 后，由 `bpf_redirect_neigh()` 直送物理口 `eth0` 发送环，短路宿主机上层协议栈与 `iptables`。此时入向不再走 `veth` backlog，但出向仍需先经 `veth_xmit` 跨入宿主机侧[[5]](https://docs.cilium.io/en/stable/operations/performance/tuning/)。
- **第二代（Linux `6.7+`，内核原生 `netkit` 设备）**：传统 `veth` 出向仍需跨过 `veth_xmit` 才触发对端钩子。Linux `6.7` 合入专为容器设计的 `netkit` 设备（Cilium 的 netkit 模式要求内核 `6.8+`）[[4]](https://lwn.net/Articles/949960/)，直接在容器内 `eth0` 发送函数原地执行宿主机管理的 eBPF 程序（`netkit_xmit`），且非特权容器无法篡改。它在应用发包同一 CPU 调用栈内完成策略、NAT 与物理网卡重定向，实现零 backlog 入队与零软中断切换，TCP 传输性能接近宿主机原生进程[[4]](https://lwn.net/Articles/949960/) [[5]](https://docs.cilium.io/en/stable/operations/performance/tuning/)。

![netkit 与 bpf_redirect_peer 绕开宿主机软中断二次排队](assets/14-container-cni/fig-02.svg)

## 第 2 章 · MACVLAN、IPVLAN 与 SR-IOV：绕开虚拟网桥与 veth 的二三层直通

除采用 eBPF 加速成对虚拟网口外，Linux 内核还原生提供将一块物理网卡（Parent Interface，如 `eth0` 或 `bond0`）切分出多个子接口并移入不同 Pod `netns` 的直通驱动，即 `MACVLAN`、`IPVLAN` 与硬件级 `SR-IOV`[[6]](https://docs.kernel.org/networking/ipvlan.html) [[7]](https://developers.redhat.com/blog/2018/10/22/introduction-to-linux-interfaces-for-virtual-networking)。三者的核心分水岭在于如何向物理网络暴露 MAC 地址，以及是否经过宿主机内核栈。

### 2.1 `MACVLAN`：每 Pod 独立 MAC 的便利、交换机表溢出与云防欺骗限制

`MACVLAN` 允许在一块物理父网卡上派生出多个子虚拟网卡，每个子网卡拥有全球唯一（或随机生成）的独立二层 MAC 地址，并可直接移入各自的容器 `netns`：

```bash
# 在物理网卡 eth0 上创建 bridge 模式的 macvlan 子接口并移入 pod-a
ip link add mv0 link eth0 type macvlan mode bridge
ip link set mv0 netns pod-a name eth0
```

`MACVLAN` 支持 `private`、`vepa`、`bridge` 与 `passthru` 四种模式[[7]](https://developers.redhat.com/blog/2018/10/22/introduction-to-linux-interfaces-for-virtual-networking)；其中 `bridge` 模式支持同机子口驱动层二层直通，但宿主机自身需另建 `macvlan` 子口才能访问本机 Pod。物理口按目的 MAC 哈希直投容器 `netns`，绕过宿主三层栈。但其在大规模生产中有两处局限：
1. **常规公有云虚拟主机触发防欺骗丢包（MAC Anti-Spoofing）**：AWS/GCP/Azure 默认虚拟交换机严格绑定云网卡唯一 MAC，容器 `MACVLAN` 发出的陌生源 MAC 帧会被底层虚拟交换层静默丢弃。
2. **裸金属撑满 ToR MAC 表与网卡单播过滤槽**：单机 `200` 个 Pod 灌入 `201` 个 MAC，整柜 `40` 台即近万动态 MAC；同时填满物理网卡单播过滤表迫使其退化为硬件混杂模式。

### 2.2 `IPVLAN`（`L2 / L3 / L3S`）：全节点复用单一 MAC 的大规模云原生直通

为解决多 MAC 污染，Linux 内核（`3.19+`）推出了 `IPVLAN` 驱动[[6]](https://docs.kernel.org/networking/ipvlan.html)。其核心设计是：所有派生进入 Pod `netns` 的子虚拟网卡严格共享父物理网卡 `eth0` 的同一个 MAC 地址，内核驱动改为拆开二层头、按三层 IP 地址哈希分流报文。

根据内核文档 `ipvlan.rst`，`IPVLAN` 提供三种工作模式[[6]](https://docs.kernel.org/networking/ipvlan.html)：

1. **`IPVLAN L2` 模式**：行为近似网桥，仍收发 ARP 与二层广播（应答中 Sender MAC 全填父口 `eth0` 同一 MAC）；兼容二层网关，但大子网仍有广播干扰且绕过宿主 `iptables`。
2. **`IPVLAN L3` 模式**：父网卡化作纯三层路由器，容器口置 `NOARP` 禁止二层广播；出向按三层目的 IP 查表，入向在宿主 `NF_INET_PRE_ROUTING` 之前即截走投递进 Pod `netns`，延迟接近裸卡。
3. **`IPVLAN L3S`（L3-Symmetric）模式**：纯 `L3` 因跳过宿主 Netfilter 会令依赖 `iptables/conntrack` 的 Service 或安全钩子失效；`L3S` 将挂钩点移回 `NF_INET_LOCAL_IN/OUT`，让容器流量受控于宿主 `conntrack` 与防火墙，兼顾单 MAC 零广播与生态兼容[[6]](https://docs.kernel.org/networking/ipvlan.html)。

```bash
# 创建大规模容器直通推荐的 IPVLAN L3S 子接口并验证单 MAC 共享
ip link add ipv0 link eth0 type ipvlan mode l3s
ip link set ipv0 netns pod-a name eth0
ip -n pod-a addr add 10.244.3.50/32 dev eth0
ip -n pod-a link set eth0 up
ip -n pod-a route add default dev eth0
```

与 `MACVLAN` 相同，宿主机根命名空间不能直接通过父口 `eth0` 访问本机 `ipvlan` 子口 IP。采用 IPVLAN 数据面的 CNI 插件（如阿里云 Terway IPVLAN 模式；Cilium 已于 v1.12 移除 IPVLAN 模式）需在宿主机侧配置辅助接口或路由策略打通 Node-to-Pod 链路，以满足第 1.1 节第二条不变量。

![IPVLAN 复用宿主机单 MAC，规避交换机表溢出与云端防欺骗](assets/14-container-cni/fig-03.svg)

### 2.3 Multus CNI 双平面架构：`eth0` 管控保活 + `net1` SR-IOV / RDMA 百 G 直通

标准 CNI 仅插单块 `eth0`。在高性能存储、NFV 与大模型训练（见 [NET-18](./18-ai-collective-traffic.md)、[NET-19](./19-rdma-rocev2-pfc.md)）中，管理面需 `10/25 Gbps` TCP 跑 DNS、Service 与探针，参数面则需 `200/400 Gbps` 无损 RoCEv2 或 DPDK 零内核干扰。

Kubernetes Network Plumbing Working Group 维护的 Multus CNI 以“元插件”解耦双平面[[8]](https://github.com/k8snetworkplumbingwg/multus-cni)：先调主 CNI（Cilium/Calico）建 `eth0` 与默认路由保障标准管控语义；再按 Pod 注解 `k8s.v1.cni.cncf.io/networks` 关联的 `NetworkAttachmentDefinition`（NAD）CRD 调辅 CNI（`sriov-cni`、`rdma-cni` 或 `ipvlan`）[[8]](https://github.com/k8snetworkplumbingwg/multus-cni) [[9]](https://github.com/k8snetworkplumbingwg/sriov-network-device-plugin)，向同一 `netns` 插入 `net1`（乃至 `net1..net8`）。配合 SR-IOV 将 `200/400 Gbps` 物理网卡（PF）在 PCIe 层切出多个虚拟功能（VF）[[9]](https://github.com/k8snetworkplumbingwg/sriov-network-device-plugin)，`sriov-cni` 把 VF 直移容器 `netns` 作 `net1`。NCCL 或 DPDK 经 PCIe 直驱硬件队列，`net1` 跑满 `400 Gbps` 集合通信也不抢占 `eth0` 的 `kubelet` 心跳。

![Multus 双网卡把控制面保活与百 G 数据面彻底物理隔离](assets/14-container-cni/fig-04.svg)

## 第 3 章 · CNI 三种跨节点数据面选型：Overlay 封装、BGP 路由直通与云厂商 VPC ENI

打通宿主机内部命名空间边界后，数据包跨出物理网卡 `eth0` 进入机房交换网或公有云基础设施时，面临容器网络最核心的选型问题：底层网络究竟认不认识 Pod IP？围绕这一分界线，业界收敛出 Overlay 隧道封装、Underlay BGP 路由直通与云厂商 VPC Native（ENI）三种方案。

### 3.1 Overlay 隧道封装（VXLAN / GENEVE / IPIP）：以封装开销换底层解耦

当底层物理机房不开放 ToR BGP 对等、节点跨越多层异构三层子网，或在公有云上自建与云商解耦的混合云集群时，Overlay 是兼容性最强的保底方案：只要宿主机 Node IP 之间三层互通，就能在上方架起全集群扁平 Pod 网络[[10]](https://datatracker.ietf.org/doc/html/rfc7348) [[13]](https://docs.cilium.io/en/stable/network/concepts/routing/)。主流 CNI 采用两类隧道协议：

1. **UDP 封装族（Flannel VXLAN、Calico VXLAN、Cilium VXLAN `UDP 4789` / GENEVE `UDP 6081`）**：
   如 [NET-08](./08-overlay-evpn-dpu.md) 所述，IPv4 VXLAN 与无选项 GENEVE 压入 `14 B` 内层二层头 + `8 B` 隧道头 + `8 B` UDP 头 + `20 B` 外层 IPv4 头，固定消耗 `50 B` MTU[[10]](https://datatracker.ietf.org/doc/html/rfc7348) [[11]](https://datatracker.ietf.org/doc/html/rfc8926)。Cilium 现行 VXLAN 默认端口仍为 `8472`，跨系统互通时可按需改为 IANA 标准端口 `4789`。外层 UDP 源端口按内层五元组哈希填充以用满 Spine ECMP；若宿主机漏开硬件隧道 TSO（`tx-udp_tnl-segmentation`），`25G` 网卡单流吞吐会因软切分跌破 `5 Gbps`。
2. **IP-in-IP 轻量封装（Calico `IPIP`，外层 IP 协议号 `4`）**：
   路由式 `veth` 无需传二层头，Calico 直接套一层 `20 B` 外层 IPv4 头（协议号 `4`）经 `tunl0` 收发，并支持实用的 `CrossSubnet` 模式（同二层子网 `0 B` 直通，仅跨子网节点对走 `20 B` IPIP）[[12]](https://docs.tigera.io/calico/latest/networking/determine-best-networking)。其三处注意事项是：公有云安全组与硬件防火墙常默认拦截协议号 `4`；无外层端口熵难以打散老交换机 ECMP；`tunl0` 收包易撞非对称校验，宿主机 `rp_filter` 必须由严格模式 `1` 改为 `0` 或 `2`。

用 `tools/arith.py` 对比 `1500 B` 标准物理网下三种封装深度的内层 MTU、TCP MSS 与物理线路有效载荷率：

```bash
$ python3 tools/arith.py mtu 1500 50    # VXLAN / GENEVE (50 B 封装头)
inner MTU 1450 B, TCP MSS 1410 B, wire payload efficiency 91.68%
$ python3 tools/arith.py mtu 1500 20    # Calico IPIP 隧道 (20 B 封装头)
inner MTU 1480 B, TCP MSS 1440 B, wire payload efficiency 93.63%
$ python3 tools/arith.py mtu 1500 0     # BGP 直通 / 云厂商 VPC ENI (0 B 封装)
inner MTU 1500 B, TCP MSS 1460 B, wire payload efficiency 94.93%
```

一旦 CNI 配置漏改内层 MTU（例如物理网仅 `1500 B`，Pod 内 `eth0` 却误配为 `1500 B` 而非 `1450 B`），小包 `ping` 和 HTTP 短请求一切正常。但只要服务返回大于 `1410 B` 的 TLS 证书链或 JSON 大响应（且置 `DF=1`），大包就会在隧道入口遭丢弃；若沿途再拦截 ICMP Type `3` Code `4` 差错报文，即演变为 `1450 B` 分片黑洞（见 [NET-01](./01-l2-l3-mtu.md)）。

### 3.2 Underlay BGP 路由直通：零封装线速、路由反射器与 `/26` 动态块借用

在裸金属集群中，Underlay BGP 路由直通（Calico Pure BGP、Cilium BGP Control Plane / FRR）兼顾线速与物理网透明[[12]](https://docs.tigera.io/calico/latest/networking/determine-best-networking) [[13]](https://docs.cilium.io/en/stable/network/concepts/routing/)：线上跑 `0 B` 封装的原生 `1500 B`（或 `9000 B`）Pod IP 报文，用满网卡硬件 TSO/GRO 卸载；物理防火墙与交换机 sFlow 直接看见真实源目 Pod IP，无需剥离 `UDP 4789/6081` 外壳。

规模化落地须跨过两道控制面门槛：
1. **打破 Node-to-Node Full Mesh 的 $`O(N^2)`$ 会话墙**：Calico 默认全互联 iBGP 会话数按 $`S = N(N-1)/2`$ 增长，`100` 节点为 `4,950` 条，`500` 节点涨至 `124,750` 条，单机抖动即引发全网 `UPDATE` 风暴。逾 `100` 节点应关闭 Full Mesh，改用双活 BGP 路由反射器（RR）降为 $`O(N)`$，或按 [NET-07](./07-dc-bgp-bfd.md) 直连头顶双 ToR 跑 eBGP（见 [Calico BGP 配置文档](https://docs.tigera.io/calico/latest/networking/configuring/bgp)）。
2. **动态 `/26` 地址块借用省 ToR FIB**：静态每节点切 `/24`（`256` IP）在 `2,000` 节点下会锁死 `51.2` 万地址；Calico 改按 `/26`（`64` 个 IP）动态分配 `IPAMBlock` 向 ToR 通告紧凑前缀，跑满 `64` 个 Pod 再借新块（见 [Calico IPPool 文档](https://docs.tigera.io/calico/latest/reference/resources/ippool)）。公有云同子网无封装直通则须对节点云网卡关闭 `SourceDestCheck`（源/目的检查）。

![跨节点 CNI 数据面用底座耦合换取零封装线速](assets/14-container-cni/fig-05.svg)

### 3.3 云厂商 VPC Native / ENI 直通：硬件线速背后的子网枯竭与 API 限流

公有云托管集群（EKS、GKE、AKS 等）默认采用 VPC 原生路由或弹性网卡（ENI）直通，包括 AWS VPC CNI（L-IPAMD）[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)、GKE Alias IP[[16]](https://cloud.google.com/kubernetes-engine/docs/how-to/alias-ips)、Azure CNI Pod Subnet[[17]](https://learn.microsoft.com/en-us/azure/aks/concepts-network-cni-overview) 及 Cilium / Terway ENI 模式[[13]](https://docs.cilium.io/en/stable/network/concepts/routing/)。它们直接从 VPC 子网向宿主机的多块 ENI 绑定辅助私网 IP（Secondary IP）或次级网段分配给 Pod，由云端 DPU（AWS Nitro、Google Titanium）以 `0 B` 封装硬件线速转发并直通云安全组与流日志。但这也将三项云配额约束直接传导至应用层[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html) [[15]](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/AvailableIpPerENI.html)：

#### 陷阱一：VPC 子网可用 IP 快速枯竭（`/24` 仅剩 `252` 个 IP）

云 VPC 子网除网络与广播地址外还保留网关与 DNS 等系统地址（通用云子网至少保留 `4` 个，AWS 保留 `5` 个）。用 `tools/arith.py` 核算容量：

```bash
$ python3 tools/arith.py cidr 24        # /24 小子网：总 256，仅 252 个可用 IP
total 256 IPs, usable 252 (reserved 4)
$ python3 tools/arith.py cidr 20        # /20 中型子网：4,092 个可用 IP
total 4,096 IPs, usable 4,092 (reserved 4)
$ python3 tools/arith.py cidr 16        # /16 独立大网段：65,532 个可用 IP
total 65,536 IPs, usable 65,532 (reserved 4)
$ python3 tools/arith.py cidr 28 0      # AWS /28 前缀委派块：每槽位整块 16 个 IP
total 16 IPs, usable 16 (reserved 0)
```

在 ENI 直通模式下，`10` 台节点每机跑 `30` 个 Pod 连同热备池就会快速耗尽整个 `/24` 子网（AWS 保留 `5` 个地址，仅 `251` 个可用 IP；GCP 保留 `4` 个，为 `252` 个）。滚动发布（RollingUpdate `maxSurge: 25%`）期间新旧副本并存，子网一旦见底，新扩容 Pod 将全数挂在 `ContainerCreating`。生产上通常需要通过 VPC 附加次要网段（Secondary CIDR，如挂载整段 `100.64.0.0/16` Carrier-Grade NAT 空间）并开启 CNI 自定义网络（Custom Networking），把节点主机 IP 与海量易变的 Pod IP 拆进两套独立子网[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)。按 AWS 保留 `5` 个地址计算，单 `/16` 子网可提供 `65,531` 个可用 IP，多子网切分时每个子网各再扣 `5` 个。

#### 陷阱二：小规格机型的单机 `ENI × 辅助 IP` 密度上限与 `/28` 前缀委派

云主机按规格限制最大 ENI 数与每卡私网 IP 数（第 `1` 槽位固定归主 IP）[[15]](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/AvailableIpPerENI.html)。以 AWS `m5` 系列为例：
- **`m5.large`（`2` vCPU / `8 GiB`）**：`3` ENI × `9` 辅助槽（总 `10` IP/卡）= `27` 个辅助 IP（含 `2` 个 `hostNetwork` 守护 Pod 时 `maxPods = 29`），不足 `kubelet` 默认 `maxPods = 110` 的四分之一；
- **`m5.xlarge`（`4` vCPU / `16 GiB`）**：`4×14 = 56` 个辅助 IP，跑轻量服务常出现 CPU 闲置过半却因 IP 槽满拒调；需 `m5.4xlarge`（`8×29 = 232` 个辅助 IP）等大机型才破 `110`。

AWS VPC CNI（Nitro 机型）通过 `/28` 前缀委派（`ENABLE_PREFIX_DELEGATION=true`）突破这一限制[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)：每个辅助槽位改挂整段 `/28` 前缀（`16` 个连续 IP）。`m5.large` 每卡仅挂 `1` 个前缀即得 `3×16 = 48` 个 IP，挂满 `9` 槽理论可达 `3×9×16 = 432` 个 IP，小机型得以达到 EKS 对 `30` vCPU 以下实例设定的 `110` Pod 上限（`250` Pod 上限仅适用于超过 `30` vCPU 的大规格实例）。注意 `/28` 要求子网内存在对齐的连续 `16` 地址块，碎片化老子网即使面板剩 `80` 个零散 IP 也会报 `InsufficientCidrBlocks`，须搭配独立纯净 Pod 子网启用（见 [EKS Prefix Delegation 指南](https://docs.aws.amazon.com/eks/latest/best-practices/prefix-mode-linux.html)）。

![AWS /28 前缀委派突破小规格机型 27 个辅助 IP 瓶颈](assets/14-container-cni/fig-06.svg)

#### 陷阱三：热备池（`WARM_IP_TARGET`）与 `500` 副本扩容云 API 限流

若每次启动 Pod 都同步调云侧 `CreateNetworkInterface` / `AssignPrivateIpAddresses`，单次耗时常在秒级（经验量级），且 HPA 同时弹出 `500` 个副本必撞云账户 API 令牌桶限流（`RequestLimitExceeded`）。各节点热备池调优准则如下[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)：子网吃紧时禁开整卡预热 `WARM_ENI_TARGET=1`（`100` 台 `m5.4xlarge` 空载即锁死 `100×29 = 2,900` 个 IP），改配 `MINIMUM_IP_TARGET=15` 加 `WARM_IP_TARGET=5`，兼顾毫秒级本地出沙箱与低闲置损耗；前缀模式下设 `WARM_PREFIX_TARGET=1`，单次 API 批取 `16` 个 IP，将云控制面调用频次降至 `1/16`。

## 第 4 章 · CNI 插件生命周期与 IPAM 地址泄漏/耗尽事故

为什么节点明明没有跑几个业务容器，监控却告警地址池 `100%` 满载？答案藏在 CNI 插件的“无守护进程、一次性短进程调用”契约与 IPAM 状态同步模型中。

### 4.1 CNI Spec `v1.1.0` 契约剖析：`ADD / DEL / CHECK / GC` 四步生命周期

与直觉不同，CNCF CNI 规范（现行 `v1.1.0`）并非后台常驻 gRPC 服务，而是简洁的一次性标准输入/输出进程协议[[2]](https://www.cni.dev/docs/spec/)：

1. **同步调用链**：`kubelet` 调 CRI `RunPodSandbox` 时，运行时建好 Pause 容器与空 `netns`（`/var/run/netns/cni-xxx`），读取 `/etc/cni/net.d/` 首份配置（如 `10-cilium.conflist`）并 fork `/opt/cni/bin/` 二进制进程。运行时以环境变量传入 `CNI_COMMAND`、`CNI_CONTAINERID`、`CNI_NETNS`、`CNI_IFNAME=eth0`，从 `stdin` 喂入 JSON 配置，阻塞等待 `stdout` 返回 IP 与路由结果[[2]](https://www.cni.dev/docs/spec/)。
2. **链式组合（`.conflist`）**：支持串联多插件，例如主插件建口配 IP -> `bandwidth` 插件设 `tc` 限速 -> `portmap` 写 `hostPort`；销毁时严格逆序回调。
3. **四类标准动作**：
   - **`ADD`**：建网卡并向 IPAM 申领 IP；非 `0` 退出即中止沙箱，Pod 卡在 `ContainerCreating` 抛 `FailedCreatePodSandBox`。
   - **`DEL`**：销毁沙箱归还 IP；规范强制 `DEL` 幂等，即使 `netns` 已消失或重复调用，也须清掉残余 IPAM 记录并返回 `0`[[2]](https://www.cni.dev/docs/spec/)。
   - **`CHECK`**：核验存量沙箱网卡与路由完整性。
   - **`GC`（`v1.1.0` 新增）**：专门解决运行时崩溃或节点硬掉电未跑 `DEL` 遗留的孤儿泄漏。运行时启动时将存活附件表（`cni.dev/valid-attachments`）传给插件，一次性清掉不在表内的僵尸网卡与泄漏 IP[[2]](https://www.cni.dev/docs/spec/)。

![CNI ADD 串行阻塞沙箱启动，节点硬掉电易泄漏 IP](assets/14-container-cni/fig-07.svg)

### 4.2 三类 IPAM 实现机制与线上地址泄漏事故定位

CNI 将“建网卡连通路”与“管地址池（IPAM，IP Address Management）”解耦，生产中常见的三类 IPAM 各自对应不同的故障模式：

1. **`host-local` 本地文件锁 IPAM（Flannel、轻量 Bridge CNI 默认）**：
   节点领固定 `/24`，每分配一个 IP 就在 `/var/lib/cni/networks/<net>/` 写一个同名文件（内容为沙箱 ID）。宿主机断电或运行时崩溃后若未启用 `CNI v1.1.0 GC`，可能出现节点仅跑 `25` 个活跃 Pod 而 `/24` 的 `253` 个可分配地址全被残留文件占满的情形（示意），新 Pod 报 `no IP addresses available`，需比对 `crictl pods -q` 清理孤儿文件。
2. **集群级 CRD 动态 IPAM（Calico `IPAMBlock` / Cilium `Multi-Pool`）**：
   控制器按 `/26` 或自定义掩码切块写入 CRD。当故障节点被强删（`kubectl delete node --force`）或驱逐期 API 超时致 `DEL` 未落盘，会遗留孤儿 `IPAMHandle`，需由 `calico-kube-controllers` 巡检或跑 `calicoctl ipam check --show-problem-ips` 审计释放（见 [calicoctl ipam check 文档](https://docs.tigera.io/calico/latest/reference/calicoctl/ipam/check)）。
3. **云控制面联动 IPAM（AWS L-IPAMD / Azure CNS / Terway）**：
   真相源在云 VPC。若独立生命周期的辅助 ENI 在守护进程异常或实例硬回收后滞留为未挂载 `available` 状态，会持续占用子网 IP 与账户 ENI 配额，需配置云侧孤儿 ENI 标签巡检回收。

### 4.3 根治 RFC 1918 私网枯竭：IPv4/IPv6 双栈与纯 IPv6 集群

多集群互联与跨 VPC 对等常撞上 `10.0.0.0/8`（`16,777,216` 个地址）重叠与枯竭。Kubernetes `v1.23+` GA 的双栈（Dual-Stack）与纯 IPv6 数据面给出了治本路径[[18]](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)：
- **双栈平滑演进**：配置 `--cluster-cidr=10.244.0.0/16,fd00:10:244::/56` 后，CNI 单次 `ADD` 为 Pod `eth0` 同绑 IPv4/IPv6 写入 `status.podIPs`，Service 按 `PreferDualStack` 双发记录[[18]](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)。
- **纯 IPv6 Pod 网 + 边界 NAT64/DNS64**：双栈仍每 Pod 耗 `1` 个 IPv4。超大规模集群（如 AWS EKS IPv6 模式）直接为每块 ENI 委派 `/80` IPv6 前缀，单槽可达 $`2^{48} \approx 2.81 \times 10^{14}`$ 个地址，从而消除 IPv4 下的 `WARM_IP_TARGET` 调优与子网耗尽问题[[14]](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)（`/80` 前缀规格见 [EC2 Prefix Delegation 文档](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-prefix-eni.html)）。入口挂双栈网关，出向访问纯 IPv4 外部接口走 CoreDNS `dns64`（`64:ff9b::/96`）与 NAT64 网关。

### 4.4 【公开事故】Datadog 宿主机自动安全更新重启 `systemd-networkd` 清空 `5` 大区域 Cilium 路由（`2023-03-08`，`26 h 55 min`）

`2023-03-08 06:03 UTC` 起，Datadog 横跨三大云厂商、数十个可用区的 `US1`、`EU1`、`US3`、`US4`、`US5` 五大区域全部服务中断，直至 `03-09 08:58 UTC` 全区服务才恢复可用（历时 `26 h 55 min`；历史积压数据回填持续至 `03-10 06:25 UTC`） [[20]](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)。

直接触发动作是 `06:00 UTC` 在运行 Ubuntu 22.04（`systemd v249`）的大量节点上自动应用了一则 `systemd` 安全更新并重启 `systemd-networkd`。正常冷启动时 `systemd-networkd` 先于 Cilium 启动因而相安无事，但在运行态节点上原地重启 `systemd-networkd` 后，其强行删除了由 Cilium CNI 插件写入并维护的容器路由表项，导致 `06:00`–`07:00 UTC` 间数万台节点离线（`06:31 UTC` 规模已传导至客户不可用） [[20]](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)。事态跨区放大的根因在于基础 OS 镜像遗留了一条未纳管蓝绿变更管道的自动安全更新通道，默认统一在 `06:00`–`07:00 UTC` 窗口执行，瞬间击穿了原本物理隔离的五大区域；且在恢复算力阶段，部分云厂商自动缩容替换机制一次性重建数万台节点，触发区域级云 API 限流惊群 [[20]](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)。事后团队彻底禁用基础镜像中的遗留自动更新通道，修改 `systemd-networkd` 配置确保重启时保留外部路由表项，并审计全网消除隐性变更旁路。

## 第 5 章 · 进入容器网络命名空间抓包与排障方法

线上连接超时或重传上升时，严禁 `kubectl exec` 进业务容器执行 `apt-get install tcpdump`。生产镜像普遍为 Distroless/`scratch`、只读根文件系统且无 `CAP_NET_RAW`，改镜像重启更会直接销毁故障现场。

### 5.1 零侵入双路径：宿主机 `nsenter -n` 与 `kubectl debug` 临时容器

#### 路径一：登录节点，以 `crictl` / `lsns` 查 PID 后跑 `nsenter -t <pid> -n`

Linux 现行八类命名空间（cgroup、ipc、network、mount、pid、time、user、uts）可独立切入（见 [namespaces(7)](https://man7.org/linux/man-pages/man7/namespaces.7.html)）。执行 `nsenter -t <pid> -n <cmd>` 仅切入目标容器网络命名空间（`-n`），挂载命名空间仍留在宿主机根文件系统。这样既能直接复用宿主机的 `ss`、`ip`、`nstat`、`tcpdump`，又能把 `-w /tmp/pod.pcap` 直接落盘在宿主机磁盘而不占容器存储配额：

```bash
# 1. 在目标宿主机按 Pod 名查沙箱 ID，或用 lsns -t net 一览全机网络命名空间
POD_ID=$(crictl pods --name payment-api-7c8d9 -q | head -n1)
PID=$(crictl inspectp "$POD_ID" | jq -r '.info.pid')
echo "Pod Sandbox Host PID = $PID"

# 备选：直接列出宿主机所有活跃 netns 及其首进程
lsns -t net

# 2. 切入该 Pod 的 netns，查看 TCP 拥塞窗口、RTO、重传计数与协议栈错包统计
nsenter -t "$PID" -n ss -ti state established
nsenter -t "$PID" -n nstat -az | grep -E 'TcpRetransSegs|TcpExtTCPSynRetrans|IpOutNoRoutes'

# 3. 在容器视角抓取 eth0 明文包并直接落盘到宿主机 /tmp（限制单文件 100 MiB 防打满磁盘）
nsenter -t "$PID" -n tcpdump -ni eth0 -s 128 -C 100 -W 2 -w /tmp/payment-pod.pcap 'tcp port 8080'
```

#### 路径二：无节点 SSH 权限时，用 `kubectl debug --profile=netadmin` 挂载临时容器

在不可变操作系统（Bottlerocket、Talos）或收回节点 SSH 的托管集群中，使用原生 Ephemeral Containers 动态共享目标 Pod 的 `netns` 并注入 `CAP_NET_ADMIN / CAP_NET_RAW`[[19]](https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/)：

```bash
kubectl debug -it payment-api-7c8d9-x4k2p \
  --image=nicolaka/netshoot:v0.13 --target=payment-api --profile=netadmin
```

因同 Pod 容器共享 Pause 沙箱持有的同一 `netns`，`netshoot` 启动即见业务容器的 `eth0` 与全部活跃 TCP 套接字，全程无需重启业务进程[[19]](https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/)。

### 5.2 百张宿主机虚拟口中定位目标 Pod：`@ifXX` 对端 `ifindex` 映射法

高密宿主机上常并排挂着上百张 `cali*` 或 `lxc*` 虚拟口，利用内核为每对 `veth` / `netkit` 维护的双向 `ifindex`，两行命令即可建立一对一确定性映射：

```bash
# 1. 容器内查 eth0 标题行的 @if<N>（或 ethtool -S eth0 查 peer_ifindex）
$ nsenter -t "$PID" -n ip link show eth0
2: eth0@if42: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1450 qdisc noqueue state UP mode DEFAULT
    link/ether 8a:3f:c2:19:04:7b brd ff:ff:ff:ff:ff:ff link-netnsid 0

# 2. 宿主机根命名空间按对端索引 42 反查，@if2 反向指回容器内编号 2 的 eth0：
$ ip -d link show | grep -A 2 '^42:'
42: cali8f3a1b2c9d0@if2: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1450 qdisc noqueue state UP
    link/ether ee:ee:ee:ee:ee:ee brd ff:ff:ff:ff:ff:ff link-netns cni-4d91a8ef
    veth
```

即便采用无对端虚拟口的 `IPVLAN`，宿主机 `ip -d link show` 中的 `link-netns` 字段同样会直接标出接口归属的沙箱命名空间。

![借 nsenter 与 @if 索引无需改镜像即可双点定位丢包](assets/14-container-cni/fig-08.svg)

### 5.3 多观测点对照抓包定界：精准定位丢包层级

拿到容器 `eth0`、宿主对端 `cali*`/`lxc*` 与物理口 `eth0` 后，双点对照抓包可在 `60 s` 内定界：
1. **容器 `eth0` 有包，宿主 `cali*` 无包**：虚拟口异常或 `netkit`/TC egress eBPF 策略原地拦截（配合 `cilium monitor --type drop` 查丢包码，见 [NET-17](./17-netpol-ebpf-observability.md)）。
2. **宿主 `cali*` 有包，隧道口（`tunl0`/`cilium_vxlan`）或物理口无包**：丢在宿主转发层，需查 `rp_filter=1` 误杀、NetworkPolicy 丢弃、缺路由，或包长 `> 1450 B` 且 `DF=1` 超 MTU 丢弃。
3. **发端物理口已出封装包（`udp port 4789/6081` 或 `proto 4`），对端物理口未收**：底层网络拦截，需查安全组漏放 `UDP 4789/6081` 或协议号 `4`、云网卡未关 `SourceDestCheck`、ToR 缺 `/26` BGP 路由，或 `MACVLAN` 撞防欺骗。
4. **对端物理口已收封装包，对端容器 `eth0` 无明文包**：丢在收端解封阶段，需查宿主 `INPUT` 链拦 `UDP 4789/6081`、VNI 失配、收端 `rp_filter=1` 或固件内层校验和错乱（`TcpInCsumErrors` 递增）。

![按沙箱卡死、连通中断与吞吐劣化三路定界容器网络故障](assets/14-container-cni/fig-09.svg)

## 第 6 章 · Runbook：Pod 网络不通、CNI 地址耗尽与跨节点吞吐劣化排障清单

遇到新建 Pod 卡在 `ContainerCreating`、跨节点通信中断或高并发吞吐劣化时，按以下 12 条清单自上而下逐项核验：

- [ ] **1. 定界沙箱事件与 CNI 退出码**：对卡在 `ContainerCreating` 的 Pod 跑 `kubectl describe pod <pod>` 并查 `journalctl -u containerd -u kubelet --since "10 min ago" | grep -i cni`。判据：区分 `no IP addresses available`（池满）、`RequestLimitExceeded`（云 API 限流）与 `/etc/cni/net.d/` 缺失。
- [ ] **2. 审计并回收 `host-local` 或 CRD 泄漏地址**：`host-local` 核对 `ls -1 /var/lib/cni/networks/<net>/ | grep -E '^[0-9]+\.' | wc -l` 与 `crictl pods --state Ready -q | wc -l`；Calico 跑 `calicoctl ipam check`；Cilium 查 `kubectl get ciliumnode <node> -o jsonpath='{.status.ipam}'`。判据：已分配 IP 与活跃非主机网络 Pod 偏差 `<= 2`；升级至 CNI `v1.1.0` 开启自动 `GC`。
- [ ] **3. 监控 VPC 子网余量与 `/28` 连续块**：云 ENI 模式查 `aws ec2 describe-subnets --subnet-ids <id>` 的 `AvailableIpAddressCount`。判据：AWS `/24` 子网（保留 `5` 个地址，可用 `251` 个 IP）剩余 `< 15%` 立即告警并扩 Secondary CIDR（如 `/16` 单子网含 `65,531` 个可用 IP）；`/28` 前缀委派必须使用无碎片的专属 Pod 子网。
- [ ] **4. 校验小机型 `ENI × 辅助 IP` 上限与前缀委派**：核查机型配额与 `kubectl describe node <node> | grep pods`。判据：`m5.large`（`3×9 = 27` 辅助 IP）或 `m5.xlarge`（`4×14 = 56` 辅助 IP）若需跑满 `maxPods = 110`，须开启 `ENABLE_PREFIX_DELEGATION=true`（单槽 `16` IP，最高 `432` IP）。
- [ ] **5. 调优 ENI 热池防 `500` 副本扩容限流**：检查 `WARM_IP_TARGET`、`MINIMUM_IP_TARGET` 与 `WARM_PREFIX_TARGET`。判据：子网紧缺禁设 `WARM_ENI_TARGET>=1`，改设 `MINIMUM_IP_TARGET=15`、`WARM_IP_TARGET=5`（前缀模式 `WARM_PREFIX_TARGET=1`），扩容期 `RequestLimitExceeded = 0`。
- [ ] **6. 核验内层 MTU 根除 `1450 B` / `1480 B` 黑洞**：跑 `nsenter -t <pid> -n ip link show eth0` 与 `nsenter -t <pid> -n ping -M do -s 1422 <remote_pod_ip>`（VXLAN/GENEVE 测 `1450 B`，IPIP 改 `-s 1452` 测 `1480 B`，BGP/ENI 改 `-s 1472` 测 `1500 B`）。判据：`0%` 丢包，内层 MTU `<= 底层 MTU - 封装头`。
- [ ] **7. 放行 Overlay 协议端口并关闭云源校验**：核对安全组与宿主 `nft list ruleset` / `iptables -S`。判据：VXLAN 放行 `UDP 4789`（或 `8472`）、GENEVE 放行 `UDP 6081`、IPIP 放行协议号 `4`、BGP 放行 `TCP 179`；云同层直通节点网卡 `SourceDestCheck = false`。
- [ ] **8. 核查宿主 `rp_filter` 反向路径校验**：跑 `sysctl -a 2>/dev/null | grep '\.rp_filter'` 与 `nstat -az IpExtInNoRoutes IpInAddrErrors`。判据：IPIP、eBPF Host-Routing 或 Multus 节点的 `all` 与对应网卡 `rp_filter` 须为 `0` 或 `2`（禁为 `1`）。
- [ ] **9. 审计软中断积压与隧道硬件 TSO**：查 `/proc/net/softnet_stat` 第 `2` 列及 `ethtool -k <phys_nic> | grep udp_tnl`。判据：第 `2` 列零增长；Overlay 节点 `tx-udp_tnl-segmentation: on`，未开时软件分段会明显拉低单流吞吐，具体降幅以本机 `iperf3` 实测为准；Linux `6.8+` 优先开启 Cilium `netkit`。
- [ ] **10. 核查 BGP 会话规模与反射器状态**：执行 `calicoctl node status` 或 `cilium bgp peers`。判据：会话全 `Established`；节点 `> 100` 必须关 Full Mesh（防 `500` 节点涨至 `124,750` 会话），切双活 RR 或 ToR eBGP。
- [ ] **11. 排查 `MACVLAN` 防欺骗与本机自互通**：跑 `ip -d link show` 查直通类型。判据：需绕开 `veth` 做二三层直通的云上或大集群场景优先用 `IPVLAN L3/L3S` 替代 `MACVLAN`（复用 `eth0` 单 MAC），并确认宿主机辅助口可免 NAT 探活本机 Pod。
- [ ] **12. 用 `nsenter` + `@if` 无侵入双点抓包**：通过 `crictl inspectp` 取 `PID` -> `nsenter -t <pid> -n ip link` 读 `eth0@if<N>` -> 宿主 `ip link` 定位 `<N>: cali*`，双端同跑 `tcpdump -ni`。判据：`60 s` 内定界丢包层。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：代理 ARP 交互与 `DF=1` 路径 MTU 黑洞。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：`enqueue_to_backlog`、`NET_RX_SOFTIRQ` 与 `softnet_stat`。
- [NET-07｜数据中心｜数据中心路由：BGP to the Host、eBGP 设计、ECMP 极化与 BFD 收敛](./07-dc-bgp-bfd.md)：裸金属 BGP 直通依赖的 ToR eBGP 与 `150 ms` BFD。
- [NET-08｜数据中心｜网络虚拟化与卸载：VXLAN、GENEVE、BGP EVPN 与 SmartNIC/DPU](./08-overlay-evpn-dpu.md)：VXLAN `4789` / GENEVE `6081` 帧头、硬件隧道卸载与 DPU。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：ClusterIP / NodePort 万级服务东西向转发演进。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：Hubble 与 `pwru` 追踪内核与 eBPF 策略丢包。
- [NET-19｜AI 基础设施｜RDMA 与无损以太网：InfiniBand、RoCEv2、PFC 死锁、DCQCN 与轨道优化拓扑](./19-rdma-rocev2-pfc.md) 与 [从 0 开始 GPU 优化 · RDMA](https://zyaochen.github.io/zero-to-gpu/17-rdma/)：Multus `net1` 挂载 `200/400 Gbps` SR-IOV RoCEv2 无损专网实践。

## 参考文献

[1] Kubernetes Authors. Services, Load Balancing, and Networking — The Kubernetes Network Model [https://kubernetes.io/docs/concepts/services-networking/#the-kubernetes-network-model](https://kubernetes.io/docs/concepts/services-networking/#the-kubernetes-network-model)

[2] Cloud Native Computing Foundation (CNCF) CNI Maintainers. Container Network Interface (CNI) Specification v1.1.0 (2024) [https://www.cni.dev/docs/spec/](https://www.cni.dev/docs/spec/)

[3] Eric W. Biederman & Nicolas Dichtel (iproute2). ip-netns(8) — process network namespace management [https://man7.org/linux/man-pages/man8/ip-netns.8.html](https://man7.org/linux/man-pages/man8/ip-netns.8.html)

[4] Jonathan Corbet. The BPF-programmable network device (LWN.net, 2023) [https://lwn.net/Articles/949960/](https://lwn.net/Articles/949960/)

[5] Cilium Authors. Tuning Guide (Cilium Documentation) [https://docs.cilium.io/en/stable/operations/performance/tuning/](https://docs.cilium.io/en/stable/operations/performance/tuning/)

[6] Mahesh Bandewar, The Linux Kernel documentation. IPVLAN Driver HOWTO [https://docs.kernel.org/networking/ipvlan.html](https://docs.kernel.org/networking/ipvlan.html)

[7] Hangbin Liu (Red Hat Developer). Introduction to Linux interfaces for virtual networking (2018, updated 2026) [https://developers.redhat.com/blog/2018/10/22/introduction-to-linux-interfaces-for-virtual-networking](https://developers.redhat.com/blog/2018/10/22/introduction-to-linux-interfaces-for-virtual-networking)

[8] Kubernetes Network Plumbing Working Group. Multus CNI: A CNI meta-plugin for multi-homed pods in Kubernetes [https://github.com/k8snetworkplumbingwg/multus-cni](https://github.com/k8snetworkplumbingwg/multus-cni)

[9] Kubernetes Network Plumbing Working Group. SR-IOV Network Device Plugin for Kubernetes [https://github.com/k8snetworkplumbingwg/sriov-network-device-plugin](https://github.com/k8snetworkplumbingwg/sriov-network-device-plugin)

[10] Mallik Mahalingam, Dinesh Dutt, Kenneth Duda et al. Virtual eXtensible Local Area Network (VXLAN): A Framework for Overlaying Virtualized Layer 2 Networks over Layer 3 Networks. RFC 7348 (2014) [https://datatracker.ietf.org/doc/html/rfc7348](https://datatracker.ietf.org/doc/html/rfc7348)

[11] Jesse Gross, Ilango Ganga & T. Sridhar (Eds.). Geneve: Generic Network Virtualization Encapsulation. RFC 8926 (2020) [https://datatracker.ietf.org/doc/html/rfc8926](https://datatracker.ietf.org/doc/html/rfc8926)

[12] Project Calico / Tigera Authors. Determine best networking option [https://docs.tigera.io/calico/latest/networking/determine-best-networking](https://docs.tigera.io/calico/latest/networking/determine-best-networking)

[13] Cilium Authors. Routing (Cilium Documentation) [https://docs.cilium.io/en/stable/network/concepts/routing/](https://docs.cilium.io/en/stable/network/concepts/routing/)

[14] Amazon Web Services. Amazon EKS Best Practices Guide: Optimizing IP Address Utilization [https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html](https://docs.aws.amazon.com/eks/latest/best-practices/ip-opt.html)

[15] Amazon Web Services. Amazon EC2 User Guide: Maximum IP addresses per network interface [https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/AvailableIpPerENI.html](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/AvailableIpPerENI.html)

[16] Google Cloud. Create a VPC-native cluster (GKE networking) [https://cloud.google.com/kubernetes-engine/docs/how-to/alias-ips](https://cloud.google.com/kubernetes-engine/docs/how-to/alias-ips)

[17] Microsoft Azure. Azure Kubernetes Service (AKS) CNI networking overview [https://learn.microsoft.com/en-us/azure/aks/concepts-network-cni-overview](https://learn.microsoft.com/en-us/azure/aks/concepts-network-cni-overview)

[18] Kubernetes Authors. IPv4/IPv6 Dual-Stack Networking in Kubernetes (2025) [https://kubernetes.io/docs/concepts/services-networking/dual-stack/](https://kubernetes.io/docs/concepts/services-networking/dual-stack/)

[19] Kubernetes Authors. Debug Running Pods [https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/](https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/)

[20] Alexis Lê-Quôc. 2023-03-08 Incident: Infrastructure connectivity issue affecting multiple regions. Datadog Blog (2023) [https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)

---

上一篇：[NET-13｜多数据中心｜边界防护与变更护栏：DDoS 清洗、SYN Proxy 与全球网络瘫痪复盘](./13-edge-ddos-outages.md) · [目录](./README.md) · 下一篇：[NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)


