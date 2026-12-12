# NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪

> **一句话**：Kubernetes 默认全互通的扁平网络使单点沦陷具备全集群横向扫描能力，而传统隔离与抓包工具在 Pod IP 秒级轮转、万级扩缩容与 `25 Gbps` 加密流量下失灵；云原生治理需以“eBPF `24-bit` 安全身份 + 三级策略护栏”收敛爆炸半径，以 `NodeLocal DNSCache`（`169.254.20.10` `NOTRACK` + TCP 回源）根治 `ndots:5` 与 `nf_conntrack` 竞态导致的 `5 s` 超时，并用内核态追踪（`pwru`、`SKB_DROP_REASON`、Hubble）与低基数指标分层防止 `Pod IP` 打爆时序库。
>
> 🎯 **这篇文档解决什么问题**：容器 CNI（[NET-14](./14-container-cni.md)）、Service 转发（[NET-15](./15-k8s-service-ebpf.md)）与网关网格（[NET-16](./16-gateway-service-mesh.md)）就绪后，线上高频疑难工单集中在四类现场：下发 `NetworkPolicy` 毫无拦截效果，或刚生效就切断全命名空间 DNS 与外部连通；业务偶发精准 `5000 ms`（`5 s`）DNS 解析毛刺，而 CoreDNS 负载与延迟均正常；容器间偶发 `SYN` 丢包，宿主机 `tcpdump` 在 `25 Gbps` 下严重丢帧、看不透 mTLS 密文，且故障 `Pod IP` 在 `10 min` 后已被其他团队复用；把流日志字段打入 Prometheus 标签在大促扩容时触发 TSDB OOM。本篇从内核源码、eBPF 钩子与时序存储数学模型逐一拆解。
>
> 使用方式：第 1 章剖析默认全互通风险、`NetworkPolicy` 三大踩坑、eBPF 安全身份与 `AdminNetworkPolicy` 护栏；第 2 章复盘 DNS `5 s` 超时的三重耦合机理与根治架构；第 3 章拆解 `pwru`、`skb:kfree_skb`、Hubble 与 TLS `uprobe` 追踪栈；第 4 章推算高基数平方级爆炸与指标/流日志分层；排障请直翻第 5 章 12 项量化 Runbook。文中公开数据核对于 2026 年 12 月。

## 导读 · 先给结论

- **标准 `NetworkPolicy` 存在“缺控制器静默失效、首条命中翻转默认拒绝、IP 集随扩缩容剧烈震荡”三大陷阱，生产隔离应采用 `AdminNetworkPolicy` 搭配 Cilium `24-bit` 安全身份**。API Server 仅持久化 YAML，底层 CNI 缺策略控制器时规则 `0` 报错却 `100%` 空转 [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)；Pod 出站一旦被 `≥1` 条策略选中，漏放 UDP/TCP `53` 端口即切断 DNS；大规模 Pod 滚动更新下基于 IP 列表的 `iptables`/`ipset` 需向全节点增量刷表，存在同步滞后窗口，而 Cilium 将标签映射为 `24-bit` 整数 ID，实现同标签扩容 `0` 次策略重算与 BPF Map $`O(1)`$ 查表 [[3]](https://docs.cilium.io/en/stable/internals/security-identities/)。
- **云原生头号工单“DNS 偶发 `5 s` 超时”源于 `ndots:5` 查询放大与 `nf_conntrack` UDP 确认竞态叠加**。默认 `ndots:5` 使外部域名（如含 `2` 个点的 `api.example.com`）先遍历全部搜索域拼接（含 1 个宿主机后缀共 `4` 条搜索域时先跑 `4` 轮无效查询，单次双栈解析发 `10` 个 UDP 包；仅 `3` 条集群默认后缀时为 `8` 个包） [[5]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/) [[8]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)；glibc 同源端口并发发出的 `A` 与 `AAAA` 报文经随机 DNAT 分流至不同 CoreDNS 副本时，后到者在 `__nf_conntrack_confirm` 因源五元组冲突被丢弃（`insert_failed` 递增），迫使客户端苦等 `5000 ms` 超时重试 [[7]](https://github.com/weaveworks/weave/issues/3287)。
- **`NodeLocal DNSCache` 监听本机 `169.254.20.10`，借 `NOTRACK` 免除连接跟踪并改走 TCP 回源**。`raw` 表对端口 `53` 标 `NOTRACK` 实现本地 `0` 跟踪，命中 `30 s` 缓存亚毫秒返回；未命中时自动升级 TCP 请求中心 CoreDNS，配合 `ndots:2` 削减 `80%` 废查询并根除竞态丢包 [[10]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。
- **万 Pod 与 `25 Gbps` 加密环境下传统全量 `pcap` 失灵，eBPF 靠内核态过滤、`SKB_DROP_REASON` 与按需 `uprobe` 精准定界**。`pwru` 挂载数百内核网络函数直印丢包函数、netns 与调用栈 [[12]](https://github.com/cilium/pwru)；Linux `5.17+` `skb:kfree_skb` 低开销输出 `NETFILTER_DROP` 等枚举码 [[13]](https://github.com/torvalds/linux/blob/master/include/net/dropreason-core.h)；Cilium Hubble 在采集当刻注入 K8s 标签并写入节点级默认 `4095` 槽位的内存环形缓冲 [[14]](https://docs.cilium.io/en/stable/observability/hubble/)。
- **严禁将 `pod_ip`、源端口或原始 URL 写入 Prometheus 标签，必须严守“低基数聚合指标 + 环形缓冲流日志”分层**。`50` 个微服务、`400` 条调用边、`5` 类状态码算例下，按 Workload 聚合恒占 `2,000` 条（`0.2` 万条）序列；混入源/目 `pod_ip` 后在 `2,500` Pod 下按 $`O(r^2)`$ 升至 `500` 万条，`2 h` 窗口发版一轮更翻 `4` 倍至 `2,000` 万条，直接打爆 TSDB 内存 [[18]](https://prometheus.io/docs/practices/naming/)。

将全书四个核心维度落到云原生安全与可观测：连通与寻址厘清三级策略裁决顺序、DNS 搜索域拼接与瞬时 IP 向标签身份的映射；容量与排队核算 `ndots:5` 带来的数倍 QPS 放大、`nf_conntrack` 水位与高基数序列对 TSDB 内存的平方级增长；故障域与收敛消除策略误断解析、扩缩容规则同步滞后窗口与横向渗透风险；可观测与护栏建立从 `conntrack -S`、`hubble observe`、`pwru` 到 `AdminNetworkPolicy` 与基数熔断的工程防线。

![云原生安全与可观测横跨策略、解析、内核与存储四层](assets/17-netpol-ebpf-observability/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与内核接口 | 首选排障与核验命令 |
|---|---|---|---|
| 第 1 章 · 身份隔离与策略护栏 | 为何下发 `NetworkPolicy` 不生效，或一生效就断掉全命名空间 DNS？ | 默认翻转机制、UDP/TCP `53` 放行、eBPF `24-bit` ID、`KEP-2091` ANP | `kubectl get netpol,anp`、`cilium policy get` |
| 第 2 章 · DNS `5 s` 延迟悬案 | 为何容器偶发精准 `5000 ms` 解析超时，而中心 CoreDNS 监控无异常？ | `ndots:5` 放大、`__nf_conntrack_confirm` 竞态、`169.254.20.10` `NOTRACK` | `conntrack -S`、`kubectl exec -- cat /etc/resolv.conf` |
| 第 3 章 · eBPF 零侵入内核追踪 | 包进了宿主机却没到容器、mTLS 看不见明文，不靠全量抓包怎么查？ | `pwru`、`skb:kfree_skb` (`SKB_DROP_REASON`)、Hubble、`SSL_write` `uprobe` | `pwru`、`hubble observe --verdict DROPPED` |
| 第 4 章 · 可观测高基数灾难 | 为何给网络指标加个 `pod_ip` 标签就把 Prometheus 内存打爆 OOM？ | 笛卡尔积 $`O(N^2)`$ 膨胀、TSDB `2 h` Head Block、指标与流日志解耦 | `promtool tsdb analyze`、`/api/v1/status/tsdb` |
| 第 5 章 · 生产排障 Runbook | 遇到 DNS 毛刺、策略误拦或内核静默丢包，按哪 12 步快速止血？ | 从计数器取证、策略裁决审计到内核函数级丢包追踪的标准化闭环 | 12 项带量化阈值的核查清单 |

## 第 1 章 · Kubernetes 默认全互通的爆炸半径与 NetworkPolicy 身份隔离

Kubernetes 网络模型立下的第一条铁律——“任意两个 Pod 无需显式 NAT 即可直接互通”（见 [NET-14](./14-container-cni.md)）——极大降低了微服务迁移门槛，但也意味着新交付的裸集群在安全上等同于一张没有任何内部防火墙的纯二层扁平局域网 [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。

### 1.1 默认全互通的横向渗透爆炸半径

在未配置隔离策略的默认集群中，一旦边缘某台前端 Pod 因漏洞沦陷，攻击者立即获得覆盖全集群东西向网络的直连视野：

1. **跨命名空间无差别扫描**：`dev` 或 `public-web` 的受控容器可直接扫描 `prod-payment`、`vault` 等核心命名空间的全部 Pod IP 段（`10.244.0.0/16`）与 `ClusterIP` 段（`10.96.0.0/12`）。
2. **直触云元数据与节点控制面**：未限出站（Egress）时，受控 Pod 可直连云实例元数据地址 `169.254.169.254` 窃取宿主机 IAM 临时凭证，或探测 Kubelet `10250` 端口及未鉴权存储实例。
3. **跨环境故障传染**：测试命名空间压测脚本配错目标地址时，流量毫无阻拦地打穿生产后端，逻辑 Namespace 边界在网络层形同虚设。

收紧安全边界依赖网络策略，但 `networking.k8s.io/v1` 标准 `NetworkPolicy` 是生产误伤率极高的 API [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。

### 1.2 标准 `NetworkPolicy` 的三大生产问题

#### 踩坑一：CNI 缺失策略控制器时，`kubectl apply` 零报错却 `100%` 静默失效

Kubernetes 控制面采用声明式解耦：执行 `kubectl apply -f netpol.yaml` 时，`kube-apiserver` 仅校验语法并写入 etcd，自身不包含下发防火墙规则的逻辑 [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。若底层 CNI 不含策略控制器（如原生 Flannel、未开策略引擎的早期云厂商 CNI），API 照常返回 `created`，但宿主机内核里 `0` 条拦截规则落地。因此，任何策略上线后需在真实容器内执行阻断探测以验证。

#### 踩坑二：首条策略命中即翻转为“默认全拒绝”，漏放 `53` 端口瞬间瘫痪

`NetworkPolicy` 采用白名单并集且按方向（`Ingress` / `Egress`）独立翻转模型 [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)：某方向被 `0` 条策略选中时保持 Default-Allow（默认全放通）；一旦被 `≥1` 条策略选中（且 `policyTypes` 含该方向），立刻翻转为 Default-Deny（默认全拒绝），仅放行命中规则的并集。

经典线上事故由此触发：SRE 为限制 `checkout` 仅访问 `mysql:3306`，下发了一条只含 `app=mysql`、`TCP 3306` 的 Egress 策略。生效时，`checkout` 出站翻转为默认全拒，发往 `kube-system` CoreDNS 的 `UDP 53` 与 `TCP 53` 解析请求中断，导致业务报 `Temporary failure in name resolution` 无法解析。正确的 Egress 基线利用不可变标签 `kubernetes.io/metadata.name: kube-system` 显式放通 `UDP/TCP 53`（大响应截断重试需 TCP，见 [NET-04](./04-udp-quic-dns-tls.md)）及 `NodeLocal DNSCache` 地址：

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: checkout-egress-allowlist
  namespace: prod
spec:
  podSelector:
    matchLabels:
      app: checkout
  policyTypes:
    - Egress
  egress:
    # 1. 显式放行集群 CoreDNS (UDP/TCP 53) 与本机 NodeLocal DNSCache
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
        - ipBlock:
            cidr: 169.254.20.10/32
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    # 2. 放行目标业务依赖 MySQL
    - to:
        - podSelector:
            matchLabels:
              app: mysql
      ports:
        - protocol: TCP
          port: 3306
```

#### 踩坑三：Service DNAT 与策略执行顺序错位，以及 `ipBlock` 遇 SNAT 失明

标准 `NetworkPolicy` 作用于真实端点的 Pod IP 与容器目标端口（`targetPort`），而非虚拟 `ClusterIP` 与服务端口 `port`。如果 `Service` 把对外端口 `80` 映射到容器 `targetPort: 8080`，策略里的 `ports[].port` 必须填 `8080` 而非 `80` [[1]](https://kubernetes.io/docs/concepts/services-networking/network-policies/)；同样，在 Ingress 方向若外部流量经过 `kube-proxy` `externalTrafficPolicy: Cluster` 跨节点 SNAT（见 [NET-15](./15-k8s-service-ebpf.md)），真实客户端源 IP 已被改写为宿主机节点 IP；此时 `NetworkPolicy` 中 `ipBlock` 对外部公网 CIDR 的过滤会失效。

![三级策略按优先级顺序裁决，首条命中即翻转为默认拒绝](assets/17-netpol-ebpf-observability/fig-02.svg)

### 1.3 IP 集合震荡 vs Cilium eBPF `24-bit` 安全身份（Security Identity）

传统主机防火墙方案将标签选择器解析为瞬时 Pod IP 列表写入每台节点的 `iptables`（规则链线性遍历为 $`O(N)`$）或 `ipset`（哈希集合匹配，但集合成员仍绑定瞬时 IP；Calico 文档指出大 IP 集匹配下 `iptables` 配合 `ipset` 的单次查表性能未必弱于 eBPF [[4]](https://docs.tigera.io/calico/latest/operations/ebpf/use-cases-ebpf)）。大规模服务滚动发布或弹性扩容时，各节点守护进程需持续拉取 IP 增量刷表，同步滞后窗口内新 Pod 发出的首包在下游节点可能因尚未入集而被误杀丢弃。

Cilium 用 eBPF 安全身份（Security Identity）将访问控制与瞬时 `Pod IP` 解耦 [[3]](https://docs.cilium.io/en/stable/internals/security-identities/)：

1. **标签映射为 `24-bit` 整数 ID**：同组安全标签（如 `namespace=prod, app=checkout`）首个 Pod 启动时分配全局唯一 `24-bit` 整数 ID（如 `42108`）；后续从 `1` 扩容至 `5,000` 副本直接复用同一 ID，触发 `0` 次策略重算。
2. **隧道头内嵌身份或 `ipcache` 查表**：VXLAN / Geneve 模式下源节点直接将 `24-bit` ID 写入 VNI 或 TLV 扩展头，跨机零反查传递真实源身份；直连路由模式则查本地 `cilium_ipcache` BPF 表映射。
3. **BPF Policy Map $`O(1)`$ 裁决**：策略编译进以 `{peer_identity, dport, protocol, direction}` 为键的内核哈希表，容器 `tc` 钩子单次 $`O(1)`$ 查表即完成裁决。

![eBPF 整数安全身份解耦 Pod IP 轮转与规则同步风暴](assets/17-netpol-ebpf-observability/fig-03.svg)

### 1.4 集群级护栏：`AdminNetworkPolicy` 与 `BaselineAdminNetworkPolicy`（KEP-2091）

标准 `NetworkPolicy` 属命名空间级对象（租户拥有 RBAC 时可自行删改）且不支持显式 `Deny`。SIG-Network `policy.networking.k8s.io`（KEP-2091）引入三级优先级漏斗补齐集群治理（v1alpha1 分为 `AdminNetworkPolicy` 与 `BaselineAdminNetworkPolicy`，2025 年 10 月 v1alpha2 按 NPEP-285 合并为单一 `ClusterNetworkPolicy`，通过 `tier` 字段区分 `Admin` 与 `Baseline` 两层，动作为 `Accept`/`Deny`/`Pass`） [[2]](https://network-policy-api.sigs.k8s.io/api-overview/)：

1. **`Admin` 层强护栏（v1alpha1 `AdminNetworkPolicy` / v1alpha2 `ClusterNetworkPolicy` `tier: Admin`）**：仅集群管理员可配，支持 `Deny`（强封高危网段/租户边界，下层不可推翻）、`Allow`/`Accept`（保底放通监控与 CoreDNS `53` 端口）与 `Pass`（下穿交由租户决定）。
2. **命名空间 `NetworkPolicy`（租户自助微隔离）**：仅处理上层未命中或 `Pass` 的流量。
3. **`Baseline` 层默认兜底（v1alpha1 `BaselineAdminNetworkPolicy` / v1alpha2 `ClusterNetworkPolicy` `tier: Baseline`）**：仅当目标 Pod 未被任何租户策略选中时生效，可一键为裸命名空间建立默认跨租户拒绝基线。

## 第 2 章 · Kubernetes DNS 五秒延迟悬案全解：ndots:5 放大、UDP conntrack 竞态与 NodeLocal DNSCache

云原生排障史上最高频的网络工单莫过于：“容器调用外部 API 或内部服务时，P999 延迟每隔几分钟跳出精准的 `5000 ms`（`5 s`）或 `10 s` 毛刺；但查中心 CoreDNS 监控，平均耗时不到 `2 ms` 且 CPU 不足 `20%`。”这是 K8s 搜索域默认配置、glibc 双栈并发发包与 Linux Netfilter `nf_conntrack`“入口无锁查找、出口加锁确认”两阶段架构三者链式碰撞的结果 [[7]](https://github.com/weaveworks/weave/issues/3287) [[8]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)。

### 2.1 第一重推手：`/etc/resolv.conf` 默认 `ndots:5` 的 `5` 倍查询流量放大

查看默认 `dnsPolicy: ClusterFirst` 容器（如 `prod` 命名空间）内的 `/etc/resolv.conf` [[5]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)：

```bash
$ kubectl exec -n prod deploy/checkout -- cat /etc/resolv.conf
search prod.svc.cluster.local svc.cluster.local cluster.local ec2.internal
nameserver 10.96.0.10
options ndots:5
```

按 `resolv.conf(5)` 规范 [[6]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)，`ndots:5` 规定：只要待解析域名所含句点 `.` 严格少于 `5` 个（且末尾无根句点 `.`），解析器就先依次拼接 `search` 列表的每个后缀查询，全部返回 `NXDOMAIN` 后才按裸域名查根域。Kubernetes 设 `5`（常规 Linux 默认 `1`）是为了兼容 `redis.data.svc` 等简写服务名，但对外部域名造成严重放大。以解析外部 `api.example.com`（含 `2` 个点，$`2 < 5`$）为例，glibc `getaddrinfo()` 发出的双栈请求序列为 [[8]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)：

1. 第 `1`–`4` 轮搜索域拼接：依次查 `api.example.com.{prod.svc.cluster.local, svc.cluster.local, cluster.local, ec2.internal}.` → 每轮并发发 `A` + `AAAA`（各 `2` 包，共 `8` 包）→ 全部返回 `NXDOMAIN`；
2. 第 `5` 轮裸域名查根：`api.example.com.` → 并发发 `A` + `AAAA`（`2` 包）→ 拿到真实 IP。

原本 `1` 轮双栈查询（`2` 个 UDP 包）即可完成的解析，在 `ndots:5` 下膨胀为 `5` 轮共 `10` 个 UDP 查询包，前 `8` 个请求 `100%` 为无效废查询。即使写全集群长域名 `mysql.prod.svc.cluster.local`（含 `4` 个点 $`< 5`$，末尾未加 `.`），也会先遍历全部 `4` 条 `search` 后缀空跑 `4` 轮再裸查根域，同样发出 `10` 个 UDP 包（仅 `3` 条集群后缀时为 `8` 个包），必须在末尾加 `.` 才跳过搜索列表。这既把 CoreDNS QPS 放大 `5` 倍，又成倍推高了内核竞态碰撞概率。

![默认 ndots:5 将单次外部双栈解析放大至 10 个 UDP 包](assets/17-netpol-ebpf-observability/fig-04.svg)

### 2.2 第二重推手：同源端口并发 `A/AAAA` 触发 Netfilter `nf_conntrack` 确认竞态

将流量放大转化为精准 `5000 ms`（`5 s`）超时的主要原因，位于 glibc 套接字复用与内核 `net/netfilter/nf_conntrack_core.c` 的交互 [[7]](https://github.com/weaveworks/weave/issues/3287) [[9]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)。

glibc（`2.9+`）默认复用同一个 UDP socket（如源端口 `48210`）通过单次 `sendmmsg()`（glibc `2.14+`）或连续两次 `send()`/`sendto()`，在同一微秒并发发出同四元组的 `A` 与 `AAAA` 请求包（`10.244.3.8:48210 -> 10.96.0.10:53`）。而 Netfilter 连接跟踪采用“入口乐观创建、出口加锁确认”的两阶段设计（见 [NET-05](./05-linux-netstack.md)）：报文入 `PREROUTING` 时仅挂载未确认（unconfirmed）临时 `nf_conn`，直到离开 `POSTROUTING` 时才调 `__nf_conntrack_confirm()` 写入全局哈希表。多核并行处理这两包时，竞态按以下五步展开（对应图 5 的七条交互）：

1. **并行入栈与双双未命中**：`Packet A` 与 `Packet AAAA` 同时入 `PREROUTING`，全局表尚无 `10.244.3.8:48210 -> 10.96.0.10:53` 已确认条目，各自建临时 `nf_conn`；
2. **随机 DNAT 分流至不同副本**：两包独立匹配转发规则（见 [NET-15](./15-k8s-service-ebpf.md)），`Packet A` 被 DNAT 至 CoreDNS 副本 `.11`（`10.244.1.11:53`），而 `Packet AAAA` 被 DNAT 至 副本 `.12`（`10.244.2.12:53`）；
3. **先到者确认入表**：`Packet A` 先抵 `POSTROUTING`，`__nf_conntrack_confirm()` 注册正向元组与回复源 `10.244.1.11:53` 并送达 `.11`；
4. **后到者冲突被丢弃（`insert_failed`）**：几微秒后 `Packet AAAA` 请求确认，发现正向五元组已被抢注且自身期望回复源 `10.244.2.12:53` 与表中记录冲突，`5.6` 之前的内核无法合并。内核直接返回 `NF_DROP` 静默丢包并累加 `insert_failed`；
5. **客户端等待 `5000 ms`**：副本 `.11` 毫秒级回了 `A` 记录，但 `getaddrinfo()` 需收齐 `A` 与 `AAAA` 才返回，只能等待默认 `timeout:5`（整 `5000 ms`）超时重试——CoreDNS 从未见过被宿主机丢弃的 `AAAA` 包 [[7]](https://github.com/weaveworks/weave/issues/3287)。

![同源端口并发 A 与 AAAA 报文撞上连接跟踪确认竞态](assets/17-netpol-ebpf-observability/fig-05.svg)

早期内核合入的 `nf_ct_resolve_clash`（Linux `4.19+`）仅能合并正反向元组完全相同的条目；直至 Linux `5.6`（commit `6a757c07e51f`）才新增 `nf_ct_resolve_clash_harder`（`IPS_NAT_CLASH`） [[9]](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)，在正向冲突但回复元组不同时仅插入 `1 s` 短超时回复条目以放行后到包。但在低于 `5.6` 的旧内核、SNAT 回复元组冲突或高并发连接跟踪表压力下，该竞态丢包仍会出现。宿主机敲一行命令即可抓获铁证（各核 `insert_failed` 非零且随流量递增）：

```bash
$ sudo conntrack -S
cpu=0   found=2481920 invalid=142 ignore=8912041 insert=0 insert_failed=387 drop=387 early_drop=0 error=0 search_restart=19204
cpu=1   found=2510442 invalid=98  ignore=9011230 insert=0 insert_failed=412 drop=412 early_drop=0 error=0 search_restart=20411
```

### 2.3 客户端应急缓解参数与 Alpine `musl` 解析器差异

存量集群未部署节点缓存前，可通过 Pod `spec.dnsConfig` 拆解并发竞态链条 [[5]](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/) [[6]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)：

```yaml
spec:
  dnsPolicy: ClusterFirst
  dnsConfig:
    options:
      - name: ndots
        value: "2"
      - name: timeout
        value: "1"
      - name: attempts
        value: "2"
      - name: single-request-reopen
```

1. **`ndots:2`（削减 `80%` 外部废查询）**：含 `≥2` 个点的外部域名直接查根，单次双栈解析从 `10` 个包降至 `2` 个包 [[8]](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)；集群跨命名空间调用统一写 `<svc>.<ns>`（`1` 个点 $`< 2`$）或完整 FQDN。
2. **`single-request-reopen` / `single-request`**：串行发送或换新源端口重发 `A` 与 `AAAA`，避开同源五元组并发确认碰撞 [[6]](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)。
3. **`use-vc`（强制 TCP `53`）**：三次握手首包 `SYN` 即完成 `nf_conntrack` 注册，后续查询段无竞态，代价是多 `1` 个 RTT 握手。
4. **Alpine `musl` 与 `autopath` 局限**：Alpine 基础镜像的 `musl libc` 完全忽略 `single-request-reopen` 与 `use-vc` 且全并发查询；CoreDNS `autopath` 插件 [[11]](https://coredns.io/plugins/kubernetes/) 虽可在服务端代追搜索域，但需全量 Watch Pod IP 消耗大量内存。因此集群级治本需下沉至宿主机本地缓存。

### 2.4 终极根治架构：`NodeLocal DNSCache`（`169.254.20.10` `NOTRACK` + TCP 回源）

Kubernetes `NodeLocal DNSCache`（KEP-1024）以 DaemonSet 在每台节点创建虚口 `nodelocaldns` 并监听链路本地网段 `169.254.0.0/16` 中的自定义地址（常用示例 `169.254.20.10`，`iptables` 模式下可同时监听 `kube-dns` ClusterIP 如 `10.96.0.10` 无感接管存量 Pod） [[10]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)。

![本地 DNS 缓存借 NOTRACK 免除跟踪并改走 TCP 回源](assets/17-netpol-ebpf-observability/fig-06.svg)

1. **`raw` 表 `NOTRACK` 实现本地 `0` 连接跟踪**：启动时自动在 `PREROUTING` 与 `OUTPUT`（优先级 `-300`，早于 `-200` 的 `nf_conntrack`）对 `169.254.20.10` 端口 `53` 注入 `NOTRACK`：

```bash
$ sudo iptables -t raw -S | grep 169.254.20.10
-A PREROUTING -d 169.254.20.10/32 -p udp -m udp --dport 53 -j NOTRACK
-A PREROUTING -d 169.254.20.10/32 -p tcp -m tcp --dport 53 -j NOTRACK
-A OUTPUT -s 169.254.20.10/32 -p udp -m udp --sport 53 -j NOTRACK
-A OUTPUT -s 169.254.20.10/32 -p tcp -m tcp --sport 53 -j NOTRACK
```

本机直达无需随机 DNAT，产生 `0` 条连接跟踪与 `0` 次确认锁竞争；命中本地缓存（默认成功 TTL `30 s`，`NXDOMAIN` 缓存 `5 s`）亚毫秒（`< 0.5 ms`）返回。

2. **未命中查询自动升级 TCP 回源**：Corefile 默认启用 `force_tcp`，复用 TCP 长连接池请求中心 `kube-dns`（`10.96.0.10:53`） [[10]](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)，既根除跨机 UDP DNAT 竞态，又借 TCP 快速重传抵御微突发（见 [NET-09](./09-microburst-kernel-bypass.md)）半路丢包。

## 第 3 章 · 为什么传统抓包在万 Pod 集群失灵，eBPF 如何做零侵入内核追踪

在单集群破万 Pod、宿主机标配 `25 Gbps` 乃至 `100 Gbps` 网卡的云原生环境中，遇到偶发 `SYN` 超时或连接重置时登录节点敲 `tcpdump -i eth0 -w dump.pcap` 的传统排障范式面临三重失灵：

### 3.1 传统 `tcpdump` 全量抓包在云原生环境的三重失灵

1. **瞬时容器 IP 极速复用致取证失真**：HPA 弹性与批处理混部下 Pod 寿命常以分钟计，日志报出的故障地址 `10.244.8.19` 在 `10 min` 后早已销毁并分给其他命名空间团队；脱离采集当刻 K8s 标签绑定的裸 IP 五元组无法还原现场 [[14]](https://docs.cilium.io/en/stable/observability/hubble/)。
2. **`25 Gbps` 高带宽下 `AF_PACKET` 拷贝丢帧**：匹配帧需跨内核/用户态拷贝写盘，`25 Gbps` 满载节点（大包超 `2 Mpps`，小包 `10+ Mpps`）全量抓包极易打满单核软中断并触发缓冲区 `packets dropped by kernel` [[15]](https://www.brendangregg.com/bpf-performance-tools-book.html)。
3. **协议栈静默丢包黑盒与 mTLS 密文盲区**：`tcpdump` 仅驻留设备收发边缘，当 `SYN` 进了 `eth0` 却未出 `veth` 时，难以区分是在 `rp_filter`、`nf_conntrack`、路由缺失还是 Socket 队列溢出；开启 TLS 1.3 或服务网格 mTLS（见 [NET-16](./16-gateway-service-mesh.md)）后载荷更全是密文。

![高吞吐集群全量抓包严重丢帧，eBPF 内核态过滤直击丢包点](assets/17-netpol-ebpf-observability/fig-07.svg)

破局之道是将观测下沉至内核态就地过滤、逐函数追踪 `sk_buff` 生命周期与套接字/加密库事件提取 [[15]](https://www.brendangregg.com/bpf-performance-tools-book.html)。

![五层 eBPF 观测钩子贯通从网卡驱动到加密前明文全路径](assets/17-netpol-ebpf-observability/fig-08.svg)

### 3.2 报文究竟死在哪一行代码：`SKB_DROP_REASON` 与 `pwru` 内核路径追踪

Linux 内核围绕 `struct sk_buff`（`skb`）提供了 `7×24` 常驻监控（`skb:kfree_skb`）与现场交互解剖（`pwru`）两把利器：

1. **常驻低开销丢包枚举 `skb:kfree_skb`（Linux `5.17+`）**：内核正常消费报文调 `consume_skb()`，异常丢弃则统一调 `kfree_skb_reason()` [[13]](https://github.com/torvalds/linux/blob/master/include/net/dropreason-core.h)。Linux `5.17+`（至 `6.x` 扩充超 `80` 项）引入 `enum skb_drop_reason` 直出语义原因码，如 `SKB_DROP_REASON_NETFILTER_DROP`（防火墙/连接跟踪拦截）、`NO_SOCKET`（端口无监听，见 [NET-15](./15-k8s-service-ebpf.md)）、`SOCKET_RCVBUFF`（接收缓冲溢出，见 [NET-05](./05-linux-netstack.md)）、`IP_RPFILTER`（反向路径校验失败，见 [NET-02](./02-ip-routing-ecmp.md)）、`BPF_CGROUP_EGRESS`/`TC_INGRESS`（eBPF 策略拒绝）。因仅在丢包慢路径触发，正常百万 pps 转发 `0` 额外开销，一行 `bpftrace` 即可实时聚合：

```bash
$ sudo bpftrace -e 'tracepoint:skb:kfree_skb { @[ args->reason ] = count(); }'
```

2. **交互式全路径追踪 `pwru`（Packet, Where Are You?）**：针对跨多个 `netns`、多层隧道与 NAT 的静默黑洞，Cilium `pwru` 扫描内核 BTF 符号表，用 `kprobe.multi`/`fentry` 批量挂载数百个含 `struct sk_buff *` 参数的内核函数，并将过滤表达式编译进探针入口 [[12]](https://github.com/cilium/pwru)：

```bash
$ sudo pwru --output-tuple --output-skb --output-meta 'src host 10.244.1.8 and dst port 3306 and tcp[tcpflags] & tcp-syn != 0'
SKB                CPU PROCESS          NETNS      IFACE       TUPLE                                    FUNC
0xffff9b24c81a4e00 3   [checkout-api]   4026532491 eth0        10.244.1.8:51822->10.244.2.15:3306(syn)  __dev_queue_xmit
0xffff9b24c81a4e00 3   [checkout-api]   4026531840 lxc8a91f    10.244.1.8:51822->10.244.2.15:3306(syn)  netif_receive_skb
0xffff9b24c81a4e00 3   [checkout-api]   4026531840 lxc8a91f    10.244.1.8:51822->10.244.2.15:3306(syn)  ip_rcv
0xffff9b24c81a4e00 3   [checkout-api]   4026531840 lxc8a91f    10.244.1.8:51822->10.244.2.15:3306(syn)  nf_hook_slow
0xffff9b24c81a4e00 3   [checkout-api]   4026531840 lxc8a91f    10.244.1.8:51822->10.244.2.15:3306(syn)  nft_do_chain
0xffff9b24c81a4e00 3   [checkout-api]   4026531840 lxc8a91f    10.244.1.8:51822->10.244.2.15:3306(syn)  kfree_skb_reason(SKB_DROP_REASON_NETFILTER_DROP)
```

同一内存地址 `0xffff9b24c81a4e00` 的 `SYN` 包从容器命名空间 `4026532491`（`eth0`）跨入宿主机 `4026531840`（`lxc8a91f`），已完成 DNAT 变为 `10.244.2.15:3306`，最终在 `nft_do_chain` 被防火墙丢弃（加 `--output-stack` 可进一步打出内核调用栈）。运行 `pwru` 需附带精确五元组过滤条件，避免全流量裸跑。

### 3.3 流级身份富化、TCP 状态遥测与按需明文捕获：Hubble、Tetragon 与 `uprobe`

1. **采集当刻绑定 K8s 身份的环形缓冲流观测（Cilium Hubble）**：复用 `XDP`/`tc` 数据面钩子，在转发或丢弃瞬间经内核事件通道将数十字节摘要送入节点 `cilium-agent` 的用户态环形缓冲（`hubble-event-buffer-capacity` 默认 `4095` 槽位，须满足 $`2^i - 1`$ 如 `16383`/`65535`，传 `4096` 或 `65536` 会被拒绝），就地关联 `Namespace/Pod`、Workload 与 `24-bit` 身份 ID [[14]](https://docs.cilium.io/en/stable/observability/hubble/)：

```bash
$ hubble observe --namespace prod --verdict DROPPED --last 5
Dec  2 07:14:22.418: prod/checkout-api-6d8f9b-x2k (ID:42108) -> kube-system/coredns-7c65d6-m9p (ID:104) policy-verdict:none EGRESS DENIED (UDP)
Dec  2 07:14:22.418: prod/checkout-api-6d8f9b-x2k:54190 (ID:42108) -> 169.254.169.254:80 (world) policy-verdict:AdminNetworkPolicy EGRESS DENIED (TCP SYN)
```

2. **免抓包 TCP 传输遥测（`tcp_retransmit_skb` 与 Tetragon）**：挂载 `tracepoint:tcp:tcp_retransmit_skb`、`sock:inet_sock_set_state` 或用 Tetragon 追踪 `tcp_connect` 等内核网络事件 [[16]](https://tetragon.io/docs/use-cases/network-observability/)，直接从内核 `struct tcp_sock` 提取平滑时延 `srtt_us`、重传数 `total_retrans` 与容器进程链。
3. **授权排障下的 mTLS 加密前明文捕获（`uprobe`）**：CNCF Pixie、eCapture 等在用户态动态库 OpenSSL `SSL_write`/`SSL_read` 或静态编译 Go 标准库 `crypto/tls.(*Conn).Write`/`Read` 符号处挂载 `uprobe`/`uretprobe`，直接读取加密前/解密后的明文缓冲区 [[17]](https://docs.px.dev/about-pixie/data-sources/)。因每次调用陷入内核会带来微秒级额外开销且涉及敏感载荷，TLS `uprobe` 不应 `7×24` 全网常驻，仅限 RBAC 审批下对单故障实例限时采样后即刻卸载。

## 第 4 章 · 云原生可观测性的基数灾难（High Cardinality）：Pod IP 与源端口打爆时序库

拿到 eBPF 采集的精细五元组网络遥测后，许多团队犯下的最昂贵架构错误，是把 `src_pod_ip`、`dst_pod_ip`、`pod_name` 甚至临时源端口 `src_port` 原封不动地塞进 Prometheus 指标标签（Labels），结果在集群第一次大促扩容或全量滚动发版时直接把监控系统内存打爆 OOM [[18]](https://prometheus.io/docs/practices/naming/)（相关时序建模规范亦可交叉对照 [SRE-RunBook SRE-05 / SRE-21](https://zyaochen.github.io/sre-runbook/21-cloud-native-observability/)）。

### 4.1 平方级笛卡尔积爆炸：为什么 `pod_ip` 与滚动发版会瞬间击穿 TSDB 内存

在 Prometheus / VictoriaMetrics 等时序数据库（TSDB）中，同一个指标名下任意一个标签键值对的微小差异，都会在内存索引中开辟一条全新的活跃时间序列（Active Time Series） [[18]](https://prometheus.io/docs/practices/naming/)。总活跃时间序列数等于各标签维度基数（独特取值个数）的乘积，而非相加。

构建一个贴近真实生产规模的示意算例进行定量复算：假设集群运行着 `50` 个微服务（Workload），平均每个微服务调用 `8` 个上下游依赖，全网共计 `400` 条有向服务调用边；每条调用边统计 `5` 类状态码维度（如 `2xx`、`3xx`、`4xx`、`5xx` 与 `grpc_error`）。对比两种标签设计方案随单服务副本数 $`r`$ 增长时的序列走势：

1. **按工作负载标签聚合（`src_workload` × `dst_workload` × `status_class`）**：由于服务拓扑边数固定为 `400`，不论每个服务扩容到多少个 Pod 副本，总活跃时间序列数恒定为：

$$
S_{\text{workload}} = 400 \times 5 = 2,000\text{ 条（即 }0.2\text{ 万条）}
$$

2. **标签混入源/目容器地址（`src_pod_ip` × `dst_pod_ip` × `status_class`）**：在轮询负载均衡下，上游服务的全部 $`r`$ 个副本会与下游服务的全部 $`r`$ 个副本两两建连，每条服务调用边分裂为 $`r \times r = r^2`$ 对 Pod IP 组合。总活跃序列数按平方级公式发散：

$$
S_{\text{pod\_ip}}(r) = 400 \times r^2 \times 5 = 2,000 r^2
$$

代入四个集群规模档位逐点核算（对照图 9）：
- **`250` Pod（`r=5`）**：$`S = 2,000 \times 25 = 50,000`$（`5` 万条）；
- **`500` Pod（`r=10`）**：$`S = 2,000 \times 100 = 200,000`$（`20` 万条）；
- **`1,000` Pod（`r=20`）**：$`S = 2,000 \times 400 = 800,000`$（`80` 万条）；
- **`2,500` Pod（`r=50`）**：$`S = 2,000 \times 2,500 = 5,000,000`$（`500` 万条，已远超单实例 Prometheus 常见的 `200` 万–`400` 万条健康水位，逼近 `600` 万条雪崩线）。

关键隐患是 TSDB `2 h` 内存头块（Head Block）驻留机制叠加滚动发版（见 [Prometheus Storage 文档](https://prometheus.io/docs/prometheus/latest/storage/)）：Prometheus 必须在内存中把最近 `2 h` 内出现过的所有活跃时间序列索引全部常驻，直到 `2 h` 周期结束才压缩落盘。如果在 `2 h` 窗口内集群执行了一轮常规全量滚动发布，每个服务先后经历了“旧一代 $`r`$ 个 Pod IP”与“新一代 $`r`$ 个 Pod IP”总计 $`2r`$ 个不同地址，源与目的两端叠加会使窗口内驻留的独立组合数再翻 `4` 倍（$`(2r) \times (2r) = 4r^2`$），在 `2,500` Pod 集群中升至 `2,000` 万条。按每条活跃序列在 Head Block 中消耗约 `4 KiB` 内存估算，`2,000` 万条序列仅此一个指标即消耗约 $`20,000,000 \times 4\text{ KiB} \approx 76.29\text{ GiB}`$ 物理内存，可能导致 `64 GiB` 规格的采集节点资源耗尽。至于误把临时源端口 `src_port`（约 `28,000` 个取值）或未归一化的 RESTful URL（如 `/api/v1/user/984120`）打入标签，更会在数分钟内制造出上亿条孤儿序列（Churn）。

![指标混入 Pod IP 使活跃时间序列随规模呈平方级爆炸](assets/17-netpol-ebpf-observability/fig-09.svg)

### 4.2 聚合指标（Metrics）与环形缓冲流日志（Flow Logs）的分层原则

治理高基数问题的正确方法是按回答问题的粒度将全量时序指标与按需明细流日志在采集端分流 [[14]](https://docs.cilium.io/en/stable/observability/hubble/) [[18]](https://prometheus.io/docs/practices/naming/)：

| 遥测模态 | 允许携带的维度标签 | 严禁混入的高危维度 | 存储引擎与保留策略 | 承担的排障职责 |
|---|---|---|---|---|
| 时序聚合指标（Prometheus Metrics） | `src_ns`、`src_workload`、`dst_ns`、`dst_workload`、`verdict`、`drop_reason`、`src_zone`、`dst_zone` | `pod_ip`、`pod_name`（含随机后缀）、`src_port`、原始 URL / 查询域名 | Prometheus / VictoriaMetrics（`15 s` 抓取，存 `15–90 d`） | 秒级发现“哪个服务对哪个服务的丢包率/重传率/跨 AZ 流量突增”并触发告警 |
| 明细网络流日志（eBPF Flow Logs） | 完整五元组（`src_ip:port -> dst_ip:port`）、`pod_name`、`24-bit` ID、DNS `qname`/`rcode`、TCP 标志位 | 全量未压缩报文载荷（Payload） | 节点内存 Ring Buffer（`4095`–`65535` 槽位，须为 $`2^i - 1`$）+ 列式日志库（ClickHouse / Loki，存 `3–7 d`） | 告警触发后下钻定位“具体哪台节点上哪个实例、哪次请求被谁拦截” |

在工程落地上，配置三道护栏：

1. **采集端锁定 Hubble Metrics 上下文粒度**：配置 Cilium Hubble 导出 Prometheus 指标时，使用 `sourceContext=workload-name|reserved-identity` 与 `destinationContext=workload-name|reserved-identity`，不开启 `pod` 或 `ip` 级上下文选项（见 [Cilium Metrics 配置文档](https://docs.cilium.io/en/stable/observability/metrics/)）：

```yaml
# Cilium Helm values.yaml：仅导出工作负载级低基数网络指标
hubble:
  metrics:
    enabled:
      - dns:query;ignoreAAAA
      - drop:sourceContext=workload-name|reserved-identity;destinationContext=workload-name|reserved-identity
      - tcp:sourceContext=workload-name|reserved-identity;destinationContext=workload-name|reserved-identity
      - flow:sourceContext=workload-name|reserved-identity;destinationContext=workload-name|reserved-identity
```

2. **流日志差异化采样导出**：对 `verdict=DROPPED`、TCP `RST` 以及 DNS `NXDOMAIN`/`SERVFAIL` 等异常流日志执行 `100%` 全量落盘；对众多的正常 `verdict=FORWARDED` 流日志仅在节点本地内存环形缓冲区保留最近数分钟供实时 `hubble observe` 检视，或按 `1:50`–`1:100` 采样（或 `30 s` 窗口五元组聚合）写入后端 ClickHouse / VPC Flow Logs。
3. **Prometheus 抓取任务级熔断与标签清洗**：在 Scrape 配置中统一设定 `sample_limit: 50000`（单目标超限直接拒绝本轮写入并告警，保住全局 TSDB 不崩），并通过 `metric_relabel_configs` 配置 `regex: "(pod_ip|src_ip|dst_ip|source_port|ephemeral_port)"` + `action: labeldrop` 兜底剥离违规标签（见 [Prometheus Configuration 文档](https://prometheus.io/docs/prometheus/latest/configuration/configuration/)）。

## 第 5 章 · Runbook：K8s DNS 5 秒毛刺、NetworkPolicy 误拦与内核丢包定位清单

线上遭遇偶发 `5 s` DNS 超时、策略误拦断连、静默丢包或监控内存上涨时，按以下 12 项核查清单逐项定界：

- [ ] **1. 核查宿主机 `nf_conntrack` 竞态与满表计数**：执行 `sudo conntrack -S` 与 `sysctl net.netfilter.nf_conntrack_count net.netfilter.nf_conntrack_max`。判据：各核 `insert_failed`、`drop`、`early_drop` 增量必须 `= 0`，表使用率 `< 75%`；`insert_failed` 递增即确诊同源端口 UDP 并发 DNAT 竞态。
- [ ] **2. 审计容器 `/etc/resolv.conf` 与 libc 解析器实现**：执行 `kubectl exec -n <ns> <pod> -- cat /etc/resolv.conf` 与 `ldd /bin/sh`。判据：高频外呼服务调至 `ndots:2`（外部双栈请求从 `10` 包压至 `2` 包），`glibc` 容器可补 `single-request-reopen timeout:1`；Alpine `musl` 忽略该选项，必须启用节点本地缓存。
- [ ] **3. 核验中心 CoreDNS 响应码分布与 P99 耗时**：查 `rate(coredns_dns_responses_total[5m])` 与 `coredns_dns_request_duration_seconds_bucket`（见 [CoreDNS metrics 插件](https://coredns.io/plugins/metrics/)）。判据：`NXDOMAIN` 占比超 `70%–85%` 证实 `ndots:5` 废查询放大；服务端 P99 应 `< 10 ms`，`SERVFAIL > 0` 则排查上游递归 DNS。
- [ ] **4. 检查 `NodeLocal DNSCache`（`169.254.20.10`）免跟踪与 TCP 回源**：执行 `ip addr show nodelocaldns` 与 `sudo iptables -t raw -S | grep 169.254.20.10`。判据：`UDP/TCP 53` 双向命中 `NOTRACK`（本地 `0` 跟踪），缓存 TTL `30 s`，且 Corefile 开启 `force_tcp` 回源。
- [ ] **5. 实测验证 CNI 策略控制器落盘生效**：检查 Cilium/Calico 组件健康度，在测试命名空间下发 `podSelector: {}` 默认拒绝策略并实测连通。判据：探测必须被拦截超时；若仍放通说明 CNI 缺策略控制器，严禁把 YAML 创建成功当成隔离生效。
- [ ] **6. 排查 `NetworkPolicy` 出站翻转误断 `UDP/TCP 53`**：执行 `kubectl get netpol -n <ns>` 检查目标 Pod 出站选中状态。判据：命中 `Egress` 策略数 `≥ 1` 时，白名单必须显式放行 `kube-system` `k8s-app: kube-dns` 及 `169.254.20.10/32` 的 `UDP 53` 与 `TCP 53`。
- [ ] **7. 核对 `Service` `targetPort` 与源 IP SNAT 错位**：比对 `Service` 与 `NetworkPolicy` 端口定义。判据：策略端口必须填容器真实监听的 `targetPort`；用 `ipBlock` 限公网源 CIDR 时需开启 `externalTrafficPolicy: Local` 或 eBPF DSR 保源 IP（见 [NET-15](./15-k8s-service-ebpf.md)）。
- [ ] **8. 审计 `AdminNetworkPolicy` 裁决与 Cilium `24-bit` 身份**：执行 `kubectl get clusternetworkpolicies`（v1alpha2）或 `kubectl get adminnetworkpolicies,baselineadminnetworkpolicies`（v1alpha1）与 `cilium endpoint list`。判据：确认未被集群级 ANP `Deny` 拦截，且端点已获正式 `24-bit` 身份（非初始化保留态 `ID=5`）。
- [ ] **9. 用 Cilium Hubble 抓取带工作负载上下文的丢包流**：执行 `hubble observe --pod <ns>/<pod> --verdict DROPPED -f` 与 `hubble status`。判据：按 `policy-verdict` 区分租户策略、ANP 或七层拒绝；高吞吐下若 Ring Buffer 溢出覆盖，将 `hubble-event-buffer-capacity`（节点级）从默认 `4095` 升至 `16383` 或 `65535`（须满足 $`2^i - 1`$）。
- [ ] **10. 常驻读取 `skb:kfree_skb`（`SKB_DROP_REASON`）定界内核丢包**：Linux `5.17+` 节点运行 `sudo bpftrace -e 'tracepoint:skb:kfree_skb { @[args->reason] = count(); }'`。判据：精准区分 `NETFILTER_DROP`、`IP_RPFILTER`（需调 `rp_filter=0` 或 `2`）与 `SOCKET_RCVBUFF`（接收缓冲满）。
- [ ] **11. 带五元组过滤运行 `pwru` 追踪跨 netns 丢包函数**：限时执行 `sudo pwru --output-tuple --output-skb --output-meta 'host <PodIP> and port <Port>'`。判据：严禁无过滤裸跑；沿同一 `SKB` 地址定位报文消失的精确内核函数；mTLS 明文排障仅限审批窗口内单实例挂载 `uprobe` 后即刻卸载。
- [ ] **12. 巡检 Prometheus TSDB 序列基数与 `labeldrop` 门禁**：调用 `/api/v1/status/tsdb` 或 `promtool tsdb analyze`。判据：严禁指标携带 `pod_ip`、`src_port` 或动态 `pod_name`，单指标活跃序列 `< 5` 万条，所有采集任务必配 `sample_limit` 熔断上限。

## 延伸阅读

- 📎 [NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)：深入 DNS 报文结构、EDNS0 `512 B` 截断回退 TCP 机制及 TLS 1.3 握手密钥协商原理。
- 📎 [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：拆解 Netfilter 五大钩子优先级、`nf_conntrack` 哈希桶锁竞争、容量估算与 Socket 缓冲区丢包机制。
- 📎 [NET-14｜云原生｜容器网络底座：Netns、veth、IPVLAN 与 CNI 数据面选型](./14-container-cni.md)：理解数据包在宿主机与容器网络命名空间之间穿越 `veth`、IPVLAN 或 eBPF Host-Routing 的底层路径。
- 📎 [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：厘清 `ClusterIP` 随机 DNAT、`externalTrafficPolicy` 源 IP 保留及陈旧 UDP `conntrack` 条目的前因后果。
- 📎 [NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md)：在三/四层网络隔离之上，探讨 Gateway API、mTLS 双向身份认证与七层微服务流量治理。
- 📎 [SRE-RunBook｜第 21 章：云原生可观测性工程与高基数治理](https://zyaochen.github.io/sre-runbook/21-cloud-native-observability/)：系统阐述 Metrics / Logs / Traces / Continuous Profiling 四大支柱的成本边界、采样率设计与 TSDB 防雪崩护栏。

## 参考文献

[1] Kubernetes Documentation. Network Policies — Default Behavior, PodSelector and Egress Rules (2025) [https://kubernetes.io/docs/concepts/services-networking/network-policies/](https://kubernetes.io/docs/concepts/services-networking/network-policies/)

[2] Kubernetes SIG-Network. Network Policy API — API Object Overview (ClusterNetworkPolicy / KEP-2091) (2025) [https://network-policy-api.sigs.k8s.io/api-overview/](https://network-policy-api.sigs.k8s.io/api-overview/)

[3] Cilium Documentation. Security Identities (2025) [https://docs.cilium.io/en/stable/internals/security-identities/](https://docs.cilium.io/en/stable/internals/security-identities/)

[4] Project Calico Documentation. eBPF use cases (2025) [https://docs.tigera.io/calico/latest/operations/ebpf/use-cases-ebpf](https://docs.tigera.io/calico/latest/operations/ebpf/use-cases-ebpf)

[5] Kubernetes Documentation. DNS for Services and Pods — Pod DNS Policy and ndots Configuration (2025) [https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)

[6] Linux man-pages Project. resolv.conf(5) — Resolver Configuration File (ndots, single-request-reopen, use-vc) (2024) [https://man7.org/linux/man-pages/man5/resolv.conf.5.html](https://man7.org/linux/man-pages/man5/resolv.conf.5.html)

[7] Martynas Pumputis et al. DNS lookup timeouts due to races in conntrack (weaveworks/weave#3287, 2018) [https://github.com/weaveworks/weave/issues/3287](https://github.com/weaveworks/weave/issues/3287)

[8] Marco Pracucci. Kubernetes pods /etc/resolv.conf ndots:5 option and why it may negatively affect your application performances (pracucci.com, 2018) [https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html](https://pracucci.com/kubernetes-dns-resolution-ndots-options-and-why-it-may-affect-application-performances.html)

[9] Linux Kernel Source. net/netfilter/nf_conntrack_core.c — __nf_conntrack_confirm and nf_ct_resolve_clash [https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c)

[10] Kubernetes Documentation. Using NodeLocal DNSCache in Kubernetes Clusters (KEP-1024) (2025) [https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/](https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/)

[11] CoreDNS Authors. CoreDNS Kubernetes Plugin and Autopath (2025) [https://coredns.io/plugins/kubernetes/](https://coredns.io/plugins/kubernetes/)

[12] Cilium Project. pwru (Packet, Where Are You?) — eBPF-based Linux Kernel Networking Debugger (2025) [https://github.com/cilium/pwru](https://github.com/cilium/pwru)

[13] Linux Kernel Source. include/net/dropreason-core.h — enum skb_drop_reason (Linux 5.17+) [https://github.com/torvalds/linux/blob/master/include/net/dropreason-core.h](https://github.com/torvalds/linux/blob/master/include/net/dropreason-core.h)

[14] Cilium Documentation. Network Observability with Hubble (2025) [https://docs.cilium.io/en/stable/observability/hubble/](https://docs.cilium.io/en/stable/observability/hubble/)

[15] Brendan Gregg. BPF Performance Tools: Linux System and Application Observability (Addison-Wesley, 2019) [https://www.brendangregg.com/bpf-performance-tools-book.html](https://www.brendangregg.com/bpf-performance-tools-book.html)

[16] Cilium Project. Tetragon Documentation — Network Observability (TCP Connect Tracing) (2025) [https://tetragon.io/docs/use-cases/network-observability/](https://tetragon.io/docs/use-cases/network-observability/)
[17] CNCF Pixie Project. Data Sources — Protocol Tracing and OpenSSL / Go TLS (2024) [https://docs.px.dev/about-pixie/data-sources/](https://docs.px.dev/about-pixie/data-sources/)

[18] Prometheus Documentation. Metric and Label Naming (2025) [https://prometheus.io/docs/practices/naming/](https://prometheus.io/docs/practices/naming/)

---

上一篇：[NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh](./16-gateway-service-mesh.md) · [目录](./README.md) · 下一篇：[NET-18｜AI 基础设施｜AI 负载改写网络：集合通信原语、同步屏障与 Scale-Up/Scale-Out 双平面](./18-ai-collective-traffic.md)


