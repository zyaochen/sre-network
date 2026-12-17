# NET-16｜云原生｜南北网关与东西网格：Gateway API、Envoy、Sidecar 与 Ambient Mesh

> 四层 `Service` 只识别 TCP 五元组，无法处理 HTTP/2 流级均衡、灰度分流、被动异常点隔离与零信任加密。南北向可用 Gateway API 按三层角色拆权并直连 `EndpointSlice` 省去 `NodePort` 额外跳数；数据面靠 Envoy 无锁工作线程、有序 xDS 热身、`1024` 默认断路器与 `66.7%` 同可用区溢出水位托底；东西向则从双跳劫持的传统 Sidecar 演进至 Istio Ambient 的节点级 `ztunnel`（HBONE 隧道）加按需 `waypoint` 七层代理架构。
>
> 本篇依次拆解 `Ingress` 局限与 Gateway API 三层分权模型、Envoy 线程架构与 xDS / 断路器 / 异常点驱逐 / 拓扑路由机制、Sidecar 与 Ambient Mesh 及 Cilium 节点级代理的取舍，以及 Envoy 访问日志 `RESPONSE_FLAGS` 速查与 mTLS 灰度迁移 12 项 Runbook。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **南北向入口应淘汰单体 `Ingress` 注解堆砌，改用 Gateway API 按角色拆权并让网关直连 `EndpointSlice` Pod IP**。`networking.k8s.io/v1` `Ingress` 将 TLS 监听、域名绑定与路由分流混在单一对象中，高级能力只能靠 `nginx.ingress.kubernetes.io/*` 等不可移植注解拼凑 [[1]](https://kubernetes.io/docs/concepts/services-networking/ingress/)。Gateway API（`v1.2` 标准通道）拆分为基础设施方的 `GatewayClass`、平台 SRE 的 `Gateway` 与应用团队的 `HTTPRoute`/`GRPCRoute`，跨命名空间引用强制经 `ReferenceGrant` 双向授权 [[2]](https://gateway-api.sigs.k8s.io/) [[3]](https://gateway-api.sigs.k8s.io/docs/concepts/security/)；数据面绕过 `NodePort` 直连真实 Pod IP，省去额外 `1` 跳 SNAT 并启用七层请求级均衡。
- **Envoy 高并发低抖动的根基是「单主线程管 xDS + 每核无锁 Worker 管转发」，无序下发与默认 `1024` 断路器最易引发隐蔽 `503`**。主线程通过线程本地存储（TLS）向 Worker 原子投递路由快照，数据面全程无互斥锁 [[5]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/intro/threading_model)。若控制面未走聚合发现服务（ADS）让 `RDS` 早于 `CDS`/`EDS` 热身送达，请求会报 `503 NC` 或 `UH` [[6]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)；而 `circuit_breakers` 的连接与挂起队列上限默认均为 `1024`，高并发网关未显式调优会静默丢弃请求并打标 `503 UO` [[7]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/circuit_breaking)。
- **同可用区优先路由（`PreferClose` / Locality LB）不可锁死为硬隔离，三可用区稳态水位跨过 `66.7%` 时需要允许跨区溢出**。Kubernetes `TrafficDistribution: PreferClose`（KEP-4444）与网格地域感知路由可将跨可用区带宽费用与毫秒级 RTT 降至最低 [[9]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/4444-service-traffic-distribution) [[10]](https://istio.io/latest/docs/tasks/traffic-management/locality-load-balancing/)。但在 3 可用区架构下，单区故障或节点缩容要求剩余两区兜底全量负载，一旦集群稳态利用率超过 $`(3-1)/3 = 66.7\%`$ 仍禁止跨区溢出，局部副本会触顶 `1024` 熔断上限导致连锁报错。
- **传统 Sidecar 每跳附加 `2` 次代理与 `4` 次内核栈穿越（Istio 1.24 官方 1 KB 基准中双端 Sidecar 使 p99 增加约 `0.5–0.7 ms`），千服务集群应配 `Sidecar` CRD 裁剪或演进至 Ambient 分层网格**。未裁剪的 `istio-proxy` 会接收全集群所有 Service 的 xDS 配置，内存随监听器、集群与路由数增长：官方 1,000 RPS 基准单 Sidecar 约 `60 MB`，大规模未裁剪时可升至百 MiB 级，在 `5,000 Pods` 规模下耗费数百 GiB 内存 [[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。Istio Ambient 用每节点 `1` 个轻量 Rust `ztunnel`（官方 1,000 RPS 基准约 `12 MB`）基于 `15008` 端口 `HBONE` 隧道实现零信任 SPIFFE mTLS，仅在确需七层治理处按命名空间部署 `waypoint` Envoy [[14]](https://istio.io/latest/docs/ambient/overview/) [[15]](https://istio.io/latest/docs/ambient/architecture/hbone/)。
- **排障 HTTP `502/503/504` 的第一现场是 Envoy 访问日志的 `RESPONSE_FLAGS`，其中 `UC` 绝大多数源于 Keep-Alive 空闲超时倒序竞态**。不看响应标志直接重启后端会掩盖根因：`UH` 指无健康实例、`UF` 指三次握手或 TLS 失败、`UO` 指触发本地熔断、`UT` 指上游响应超时，而偶发 `502/503 UC` 是因为上游应用（如 `60 s`）早于下游 Envoy 主动发 `FIN` 关闭空闲连接，与刚复用的在途请求在线缆上相撞 [[18]](https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage)。

本文按四个网络运维维度剖析南北网关与东西网格。连通与寻址解决七层路由旁路四层 VIP 直达真实 `PodIP`、Sidecar 通过 `15006`/`15001` 端口透明劫持，以及 Ambient 借 `HBONE` HTTP/2 `CONNECT` 隧道承载加密身份流；容量与排队核算 Envoy 默认 `1024` 连接池上限、重试并发 `20%` 预算与千服务集群下数千 Pod 的代理内存开销；故障域与收敛控制 xDS 异步热身顺序、连续 `5xx` 被动异常点驱逐、三可用区 `66.7%` 溢出阈值，以及节点共享七层代理与按命名空间隔离 `waypoint` 的影响范围权衡；可观测与校验依托八类 `RESPONSE_FLAGS`、`ReferenceGrant` 跨区授权与 `PERMISSIVE -> STRICT` 零信任灰度迁移建立排查防线。

![南北网关与东西网格在四层服务之上补齐七层韧性](assets/16-gateway-service-mesh/fig-01.svg)

| 章节 | 回答的线上问题 | 核心机制与协议规范 | 首选排障与核验命令 |
|---|---|---|---|
| 第 1 章 · Gateway API 与直连路径 | 为何弃用 `Ingress`？网关怎样免除额外 NAT 跳并保住真实客户端 IP？ | 三角色 CRD、`ReferenceGrant`、直连 `EndpointSlice`、PROXY v2 | `kubectl get gateway,httproute`、`endpointslices` |
| 第 2 章 · Envoy 数据面核心机制 | 发版切流为何闪现 `503`？后端低负载为何报熔断？同可用区路由何时雪崩？ | 无锁 TLS 快照、ADS 热身、`1024` 断路器、驱逐、`66.7%` 水位 | `istioctl proxy-config cluster`、`/stats/prometheus` |
| 第 3 章 · Sidecar 与 Ambient 演进 | 千服务集群代理内存为何失控？`Job` 为何退不出？无边车网格怎样做 mTLS？ | `15006`/`15001` 劫持、KEP-753、`ztunnel`、`HBONE 15008`、`waypoint` | `istioctl proxy-status`、`istioctl ztunnel-config` |
| 第 4 章 · Envoy 响应标志解码 | 监控告警 `502/503/504` 上升，如何在 `30 秒` 内分清断连、超时还是限流？ | `UH`、`UF`、`UO`、`UT`、`UC` 空闲超时竞态、`NR`、`DC`、`RL` | 访问日志 `%RESPONSE_FLAGS%`、`ss -tni` |
| 第 5 章 · 排障与 mTLS 迁移 Runbook | 线上七层异常与全集群开启强制 mTLS 按哪 12 步安全收敛？ | 同步态核查、连接池水位、超时倒序矫正、`PERMISSIVE -> STRICT` | 12 项量化核查与灰度操作清单 |

## 第 1 章 · 南北向流量入口：为什么 Ingress 走到尽头，Gateway API 按角色把权限拆开

外部客户端流量跨过边界路由器与四层负载均衡进入 Kubernetes 集群时，早期的标准答案是 `networking.k8s.io/v1` `Ingress`。然而在多租户、多协议的现代生产集群中，`Ingress` 已成为高频配置事故的温床 [[1]](https://kubernetes.io/docs/concepts/services-networking/ingress/) [[2]](https://gateway-api.sigs.k8s.io/)。

### 1.1 `Ingress` v1 的三大结构性局限：注解膨胀、协议受限与权限混同

审视一份生产环境的 `Ingress` YAML，往往会看到短短十行标准 `spec` 之上挂着二三十行特定厂商的 `metadata.annotations`：

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: checkout-ingress
  annotations:
    nginx.ingress.kubernetes.io/rewrite-target: /$2
    nginx.ingress.kubernetes.io/canary: "true"
    nginx.ingress.kubernetes.io/canary-by-header: "X-Region"
    nginx.ingress.kubernetes.io/canary-weight: "10"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "15"
spec:
  ingressClassName: nginx
  tls:
  - hosts: [api.example.com]
    secretName: prod-wildcard-tls
  rules:
  - host: api.example.com
    http:
      paths:
      - path: /checkout(/|$)(.*)
        pathType: ImplementationSpecific
        backend:
          service: { name: checkout-v2, port: { number: 8080 } }
```

这种设计在规模化运维中暴露出三个结构性问题：

1. **私有注解膨胀（Annotation Sprawl）丧失校验与可移植性**：`Ingress` 标准仅定义 Host、Path（`Prefix` / `Exact`）与 TLS Secret [[1]](https://kubernetes.io/docs/concepts/services-networking/ingress/)。金丝雀权重（`90% / 10%`）、Header 匹配、重写与超时全部塞进无 Schema 校验的 `annotations` 字符串字典。拼错键名时 API Server 照常返回 `200 OK`，直到切流失效或触发 `configuration-snippet` 注入漏洞（如 `CVE-2021-25742` 越权读取集群 TLS 私钥）才暴露问题；跨控制器（Ingress-NGINX 迁往 Envoy、Cilium 或云 ALB）时也需整体重写。
2. **协议局限于 HTTP/1.1，缺失 gRPC、TLS 透传与四层路由**：对按服务/方法路由的 gRPC、TLS SNI Passthrough 及有状态 TCP/UDP 暴露无标准字段定义。
3. **单一资源混同平台 SRE 与业务研发权限**：监听端口（如 `443`）、通配符私钥与公网域名属集群平台 SRE 管理资产，而 `/checkout` 分流属业务研发高频变更。`Ingress` 绑定两者，要么到处复制私钥，要么多团队声明同一 `host` 与重叠 `path: /` 引发路由覆盖。

### 1.2 Kubernetes Gateway API：三层角色拆权与 `ReferenceGrant` 跨命名空间安全闸门

Kubernetes SIG Network 推出的 Gateway API（`v1.2` 标准通道 GA）[[2]](https://gateway-api.sigs.k8s.io/) 将单体对象按组织架构拆为三层面向角色的资源模型，并引入双向绑定握手 [[3]](https://gateway-api.sigs.k8s.io/docs/concepts/security/)：

![Gateway API 按三层角色拆权并靠授权闸门控跨区引用](assets/16-gateway-service-mesh/fig-02.svg)

1. **`GatewayClass`（基础设施提供方管辖，集群级）**：声明底层数据面控制器（`envoy-gateway`、`istio`、`cilium` 或云负载均衡器）及全局模板。
2. **`Gateway`（集群平台 SRE 管辖，独立部署于 `infra-ns`）**：定义入口监听 `443` 端口、终结 `prod-wildcard-tls` 证书，并通过 `allowedRoutes` 限制允许挂载的命名空间与协议，业务研发无权触碰私钥。
3. **`HTTPRoute` / `GRPCRoute` 与 `TLSRoute` / `TCPRoute`（业务研发管辖，位于 `app-ns` / `pay-ns`）**：前者在标准通道已 GA，`TLSRoute` 自 `v1.5` 起进入标准通道，`TCPRoute` 处于 Experimental 通道 Alpha。它们均采用强类型字段，其中 `HTTPRoute` 原生支持 Header 匹配、流量镜像、重写与权重分流（如 `checkout-v1` `90%`、`checkout-v2` `10%`），通过 `parentRefs` 向上挂载。

跨命名空间访问控制由 `ReferenceGrant` 默认拒绝与双向授权实现 [[3]](https://gateway-api.sigs.k8s.io/docs/concepts/security/)。当 `pay-ns` 的 `GRPCRoute` 试图将 `backendRefs` 指向公共命名空间 `shared-ns` 的风控服务时，不仅源端要声明引用，目标端 `shared-ns` 管理员还须在本命名空间显式创建 `ReferenceGrant`，指名放行来自 `pay-ns` 的 `GRPCRoute`：

```yaml
# 1. 业务团队在 app-ns 声明强类型金丝雀分流（零私有注解，原生 90% / 10% 权重）
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: checkout-route
  namespace: app-ns
spec:
  parentRefs:
  - name: prod-edge-gateway
    namespace: infra-ns
  hostnames: ["api.example.com"]
  rules:
  - matches:
    - path: { type: PathPrefix, value: /checkout }
      headers: [{ name: X-Canary, value: "auto" }]
    backendRefs:
    - name: checkout-v1
      port: 8080
      weight: 90
    - name: checkout-v2
      port: 8080
      weight: 10
---
# 2. 目标端 shared-ns 显式签发 ReferenceGrant，放行 pay-ns 的 GRPCRoute 跨区挂载后端
apiVersion: gateway.networking.k8s.io/v1beta1
kind: ReferenceGrant
metadata:
  name: allow-pay-grpc-to-risk-engine
  namespace: shared-ns
spec:
  from:
  - group: gateway.networking.k8s.io
    kind: GRPCRoute
    namespace: pay-ns
  to:
  - group: ""
    kind: Service
    name: risk-engine-grpc
```

一旦缺少目标命名空间的 `ReferenceGrant`（或授权被撤销），控制器会立即将该路由分支的状态条件置为 `ResolvedRefs: False (Reason: RefNotPermitted)`，拒绝向 Envoy 下发越权转发配置，从控制面源头封死跨租户渗透通道 [[3]](https://gateway-api.sigs.k8s.io/docs/concepts/security/)。

### 1.3 南北向数据面关键准则：旁路 `kube-proxy` NodePort，网关直连 `EndpointSlice` Pod IP

搭好 Gateway API 控制面后，决定南北向吞吐、时延与排障精度的分水岭在数据面：网关 Envoy 拿到 `backendRefs` 里的 `Service` 名字后，究竟是把包发给 `ClusterIP` / `NodePort`，还是绕过 `kube-proxy` 直接连向后端真实的 `Pod IP`？

![网关直连 EndpointSlice 省去额外跳数并保留源地址](assets/16-gateway-service-mesh/fig-03.svg)

早期集群外反代不订阅 Kubernetes API，只能把 upstream 指向各节点 `NodePort`（如 `30080`）。对照 [NET-15](./15-k8s-service-ebpf.md)，经由 `NodePort` / `ClusterIP` 二次转发会带来四重损耗：

1. **多 `1` 跳跨机转发与 SNAT**：`externalTrafficPolicy: Cluster` 下打中无本地副本节点需执行 `MASQUERADE` 并跨机多跳 `1` 次，回包还须原路绕回查 `conntrack` 还原。
2. **源 IP 丢失或 `Local` 偏斜两难**：跨机 SNAT 会将源 IP 覆盖为节点地址；强切 `Local` 若未对齐 `healthCheckNodePort` 则会导致空节点丢包或流量倾斜。
3. **七层均衡退化为四层按连接盲选**：对单个虚拟 `ClusterIP` 复用少量 HTTP/2 连接时，内核仅按新建连接哈希，网关的最少请求（Least Request）调度失效。
4. **单点慢副本与 `5xx` 无法隔离**：网关眼里只有 `1` 个虚拟 VIP；`20` 个副本中若有 `1` 个持续报 `500`，网关无法单独剔除该坏实例（摘掉 VIP 即 `100%` 中断）。

现代云原生网关（Envoy Gateway、Istio、Cilium、Ingress-NGINX 默认模式）均采用旁路 `kube-proxy` 直连 `EndpointSlice` 的标准路径：

- **直订切片，`0` 额外 NAT 跳**：控制器仅借 `Service` 提取选择器元数据，直接 Watch `EndpointSlice` 抽出 `ready == true` 的真实 `PodIP:targetPort` 经 EDS 推入 Envoy，通过扁平 CNI 网络（见 [NET-14](./14-container-cni.md)）直连业务 `Pod IP`，绕开宿主机 `iptables` / `IPVS`。
- **两级透传保留真实源 IP**：云四层负载均衡（NLB）开启 PROXY Protocol v2（`PROXY v2`）[[4]](https://www.haproxy.org/download/2.9/doc/proxy-protocol.txt) 在首包注入二进制 TLV 客户端四元组；Envoy 挂载 `proxy_protocol` 监听器过滤器解析还原真实公网 IP，再按受信跳数（`xff_num_trusted_hops`）安全写入 `X-Forwarded-For` 请求头直推业务 Pod，兼顾防头部伪造与零 SNAT。
- **解锁单实例级七层韧性**：Envoy 握有全部真实 `Pod IP`，可按单 Pod 统计在途并发执行 P2C 最少请求选路，并在连续 `5xx` 时秒级驱逐单个异常副本。

## 第 2 章 · Envoy 数据面核心机制：xDS 动态下发、断路器、异常点驱逐与拓扑感知路由

南北网关与东西网格的七层数据面已高度收敛至 Envoy Proxy。要在高压流量下精准定界故障，需要掌握其无锁线程模型、xDS 更新时序与上游防护管线。

### 2.1 单主线程 + 无锁 Worker 线程模型：为什么热更新万级路由不卡顿请求

传统代理热重载配置要么频繁派生新进程堆积内存，要么因共享路由表读写锁引发多核伪共享毛刺。Envoy 采用「单主线程 + $`K`$ 个 Worker 工作线程 + 文件刷盘线程」无锁架构 [[5]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/intro/threading_model)：

1. **单主线程（控制面串行协调）**：维护 xDS gRPC 流、解析增量配置、驱动集群热身状态机并汇总全局指标，不处理业务数据包。
2. **$`K`$ 个 Worker 线程（默认等于 `--concurrency` 核数）**：各跑独立非阻塞 `libevent` 循环。下游连接一旦被某 Worker `accept()`，从 TLS 握手（见 [NET-04](./04-udp-quic-dns-tls.md)）、HTTP/2 解析、路由查表、上游连接池复用到响应回写，整个生命周期全部固定在该 Worker 内完成，线程间无锁竞争。
3. **线程本地存储（TLS）RCU 热交换**：主线程构建只读不可变路由快照后向各 Worker 投递指针闭包；Worker 在事件间隙用原子指针赋值刷新本地槽位，旧快照待在途请求排空后自动析构。

由此导出一项容量推论：Envoy 上游连接池按 Worker 线程独立隔离。若网关配 `8` 个 Worker（`--concurrency=8`），即使总并发仅 `8` RPS，也可能对单个 HTTP/1.1 后端维持 `8` 条独立连接，核算上游连接池上限时需要乘上 Worker 核数。

### 2.2 xDS 协议族（LDS/RDS/CDS/EDS）与最终一致性竞态：为什么无序推送会闪现 `503 NC/UH`

Envoy 将静态配置文件拆解为通过 gRPC 流动态订阅的 xDS 发现协议族 [[6]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)，四类核心资源依次衔接：

- **LDS（Listener Discovery Service，监听器发现）**：决定在何处收包与挂载什么过滤器链，如绑定 `0.0.0.0:443` 或 `15001`、加载 TLS 证书与 `http_connection_manager`（HCM）。
- **RDS（Route Discovery Service，路由发现）**：决定七层分流策略，在 HCM 内按域名（VirtualHost）、路径前缀、Header 与权重（如 `90% / 10%`）把请求指向逻辑上游集群名（Cluster Name）。
- **CDS（Cluster Discovery Service，集群发现）**：定义逻辑上游集群策略（如 `outbound|8080|v2|checkout.app-ns.svc.cluster.local`），含负载均衡算法、连接超时、断路器阈值与 mTLS 校验上下文。
- **EDS（Endpoint Discovery Service，端点发现）**：推送该逻辑集群下所有健康 `PodIP:Port`、所属可用区（Locality Zone）及负载均衡权重。

这四类资源若通过独立 gRPC 流并发推送，遵循最终一致性，在灰度发版新建子集（如 `checkout-v2`）时容易踩中跨流乱序竞态 [[6]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)：

![RDS 早于 CDS 热身到达会触发瞬态 503 路由黑洞](assets/16-gateway-service-mesh/fig-04.svg)

顺着上图上半段观察：研发同时提交新 Deployment `v2` 与切流 `10%` 路由规则。若 `RDS` 与 `CDS`/`EDS` 分流异步推送，且体积更小的 `RDS` 早到了 `200 ms`：

1. 主线程先刷新 Worker 路由快照，`10%` 线上请求立即寻址 `checkout-v2` 集群；
2. Worker 本地查无此集群（`CDS` 未达）或尚无健康端点（`EDS` 未达），当即返回 `HTTP 503`（日志标 `NC` 或 `UH`）；
3. `200 ms` 后 `CDS` 与 `EDS` 送达恢复正常，大盘留下一根发版必现的百毫秒 `503` 尖刺。

生产控制面应启用 ADS（聚合发现服务）并配合集群/监听器热身状态机（Warming） [[6]](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)：将全部 xDS 资源复用到单条有序 gRPC 流，按 `CDS -> EDS -> LDS -> RDS` 顺序下发。新增 `CDS` 集群先挂入 `Warming` 态等待首次 `EDS` 填入端点，新建 `LDS` 监听器同样等待 `RDS` 就绪后再原子切换指针，消除未就绪引用。

### 2.3 断路器（Circuit Breakers）、重试预算与被动异常点驱逐：默不作声的 `1024` 硬上限

选定目标集群后，请求进入 Worker 上游防护管线。不同于按滑动窗口错误率整库熔断的客户端状态机，Envoy 将容量限流与单坏点隔离拆为正交的 `circuit_breakers`（并发容量闸门）与 `outlier_detection`（被动健康驱逐） [[7]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/circuit_breaking) [[8]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/outlier)。

线上隐蔽的“无故 `503`”常源于 `circuit_breakers` 保守的内置默认值：

| 断路器参数字段 | Envoy 默认硬上限 | 作用对象与协议 | 触顶时的精确行为与观测指标 |
|---|---|---|---|
| `max_connections` | `1024` | 单上游 Cluster 的 HTTP/1.1 与 TCP 总连接数 | 拒建新连接，池满返回 `503 UO`，累加 `upstream_cx_overflow` |
| `max_pending_requests` | `1024` | 等待空闲上游连接的排队请求数 | 当场快失败返回 `503 UO`，累加 `upstream_rq_pending_overflow` |
| `max_requests` | `1024` | HTTP（含 HTTP/1.1、HTTP/2 与 gRPC）集群全局并发在途请求 | 超 `1024` 并发秒拒 `503 UO`，累加 `upstream_rq_active_overflow`（旧版为 `upstream_rq_pending_overflow`） |
| `max_retries` | `3` | 整个 Cluster 同时处于重试态的请求数 | 超 `3` 个并发重试即放弃重试，累加 `upstream_rq_retry_overflow` |

需要留意两点。第一，断路器计数器由进程内所有 Worker 通过原子整型全局共享。承载 `20,000 RPS`、后端均值耗时 `80 ms`（在途并发 $`20,000 \times 0.08 = 1,600`$）的网关若未覆写默认值，并发刚过 `1024` 就会把多出的 `576` 个请求拒掉并返回 `503 UO`，即便后端 CPU 仅 `30%`。第二，调高重试上限时需要保留 `retry_budget`（默认占活跃在途并发 `20%`），防止多层级联重试把流量放大 $`3 \times 3 = 9`$ 倍压垮下游。

紧随其后的是 `outlier_detection`（被动异常点驱逐） [[8]](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/outlier)。相比默认耗时 `30 s`（`10 s × 3`）的 K8s `readinessProbe`，Envoy 直接统计每次真实业务调用：

- **秒级隔离与线性退避**：配 `consecutive_5xx: 5` 与 `base_ejection_time: 30s` 后，单坏 Pod 连续报 `5` 次 `5xx`/超时/`RST` 即被本机移出负载均衡环 `30 s`；重复故障按驱逐次数 $`k \times 30\text{ s}`$（上限默认 `300 s`）线性递增退避。
- **防级联摘空底线（`max_ejection_percent` 与 `50%` 恐慌阈值）**：若共享 Redis 故障导致全部 `20` 个 Pod 报 `500`，全数摘除会锁死业务。`max_ejection_percent`（常设 `30%–50%`）限制最大摘除比例；一旦健康端点跌破 Panic Threshold（默认 `50%`），Envoy 自动切入「恐慌保底模式（Panic Mode）」向全量端点均摊流量，避免仅存实例被洪峰迅速压垮。

### 2.4 拓扑感知路由（`PreferClose` / Locality LB）与 `66.7%` 跨可用区溢出红线

多可用区集群跨区流量既增加 `0.5–1.5 ms` 单向传播时延，又产生约 `$0.01/GB` 云厂商跨区流量费。Kubernetes 在 `v1.31` Beta、`v1.33` GA 推出 `Service.spec.trafficDistribution: PreferClose`（`KEP-4444`，后续语义对齐 `PreferSameZone`）[[9]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/4444-service-traffic-distribution)，Istio/Envoy 则提供地域加权负载均衡（Locality LB） [[10]](https://istio.io/latest/docs/tasks/traffic-management/locality-load-balancing/)。

![三可用区稳态水位超 66.7% 时同区优先必须溢出保护](assets/16-gateway-service-mesh/fig-05.svg)

关键在于同可用区优先不可配成硬锁死。按 [NET-12](./12-multi-dc-ha.md) 与 `tools/arith.py headroom 3` 冗余公式，在 $`Z = 3`$ 可用区对称架构下，单区故障要求剩余 $`Z - 1 = 2`$ 区兜底全量负载，日常稳态利用率上限为：

$$
U_{\max} = \frac{Z - 1}{Z} = \frac{3 - 1}{3} \approx 66.7\%
$$

示意算例：设三区各跑 `10` 个 Pod（单 Pod 上限 `100 RPS`，总容量 `3,000 RPS`），高峰流量 `2,400 RPS`（水位 `80% > 66.7%`，每区网关入站 `800 RPS`）。此时 `az-a` 故障掉线 `6` 个 Pod，仅剩 `4` 个健康 Pod（残余容量 `400 RPS`）：

- **硬锁死同区**：`az-a` 网关把 `800 RPS` 全灌向仅存的 `4` 个 Pod，负载升至 `200%` 并触顶 `1024` 队列持续报 `503 UO`，而邻区余量闲置。
- **过载因子（Overprovisioning Factor，默认 `140%`）自动溢出**：按 Envoy 负载均衡过载因子机制，当可用端点比例乘以 `1.4` 低于 `100%`（本例 $`40\% \times 1.4 = 56\% < 100\%`$）时判定本区容量不足，仅留 `56%` 流量在 `az-a`，其余 `44%` 自动溢出至邻区 `az-b` 与 `az-c`。

将第 2.3 与 2.4 节浓缩为一份生产级 Istio `DestinationRule`（底层直译为 Envoy `CDS` 配置），即可同时配齐连接池扩容、重试预算、秒级驱逐与跨区故障转移：

```yaml
apiVersion: networking.istio.io/v1
kind: DestinationRule
metadata:
  name: checkout-resilience-policy
  namespace: app-ns
spec:
  host: checkout.app-ns.svc.cluster.local
  trafficPolicy:
    loadBalancer:
      simple: LEAST_REQUEST
      localityLbSetting:
        enabled: true
        failoverPriority: ["topology.kubernetes.io/zone"]
    connectionPool:
      tcp:
        maxConnections: 8192              # 显式调高默认 1024 上限，防高并发误触 UO
        connectTimeout: 2s
      http:
        http2MaxRequests: 8192            # 放开 HTTP/2 与 gRPC 并发流上限（默认 1024）
        http1MaxPendingRequests: 2048
        maxRetries: 32
    outlierDetection:
      consecutive5xxErrors: 5             # 连续 5 次 5xx 秒级驱逐异常单副本
      interval: 10s
      baseEjectionTime: 30s               # 首次隔离 30 s，重复故障按次数线性递增
      maxEjectionPercent: 50              # 最多摘除 50% 实例，防底层故障全军覆没
```

## 第 3 章 · 东西向服务网格演进：Sidecar 模式的内存/延迟税与 Ambient Mesh（ztunnel + waypoint）

南北向网关管住了进出集群的入口，但集群内部成百上千个微服务之间的东西向调用（East-West Traffic）同样需要双向零信任加密（mTLS）、HTTP/2 请求级均衡、细粒度超时重试与统一指标采集。围绕代理部署位置的选择，云原生网格从 Pod 级 Sidecar 透明劫持演进到了无边车分层网格（Ambient Mesh）。

### 3.1 传统 Sidecar 架构：双跳内核栈损耗、千服务内存膨胀与 `Job` 退出滞留

第一代服务网格（以经典 Istio `istio-proxy` 与 Linkerd2-proxy 为代表）采用「每个业务 Pod 旁挂一个专属代理容器」的架构。Pod 启动时，特权初始化容器 `istio-init` 在该 Pod 独立的网络命名空间（Netns）内注入 `iptables` `nat` 表规则，完成双向透明流量劫持 [[11]](https://istio.io/latest/docs/ops/deployment/application-requirements/)：

- **入站劫持（`15006` 端口）**：`PREROUTING` 链将网卡收到的所有入站 TCP 连接重定向至 `ISTIO_INBOUND` -> 本地回环上的 Envoy 虚拟入站监听端口 `15006`，由服务端 Envoy 终结 mTLS 并转发给同 Pod 内的业务监听端口（如 `127.0.0.1:8080`）。
- **出站劫持（`15001` 端口）**：`OUTPUT` 链拦截业务进程发起的所有出站连接重定向至虚拟出站端口 `15001`。规则同时匹配 `--uid-owner 1337`（`istio-proxy` 进程的专属 Linux UID）直接 `RETURN` 放行，防止 Envoy 自己发往上游的包再次被拦截成死循环 [[11]](https://istio.io/latest/docs/ops/deployment/application-requirements/)。部分方案如 Merbridge 或 Cilium 还可借助 eBPF `sockops` / `sk_msg` 将同 Pod 内的 `127.0.0.1` 套接字读写短路，省去局部回环栈开销。

当集群跨过百节点、千服务门槛时，Sidecar 模式会遇到三类制约：

1. **双跳代理与四次内核栈穿越的时延开销**：跨机调用挂载双端 Sidecar 后，单次 RPC 需要穿越 `2` 次用户态 Envoy 代理与 `4` 次内核 TCP/IP 协议栈，外加两次 TLS 加解密与七层帧解析。按 Istio 1.24 官方基准（HTTP/1.1 1 KB 载荷、开启 mTLS、500–1,500 QPS），无网格 p99 约 `0.18–0.22 ms`，双端 Sidecar 升至 `0.68–0.87 ms`（单跳增加约 `0.5–0.7 ms`，复杂七层策略与高并发下还会抬升）[[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。即便按该基准估算，串联 `6` 跳微服务也会额外增加约 `3–4.2 ms` 尾延迟。
2. **`1,000+` Service 全量下发引发的 $`O(N \times M)`$ 内存膨胀**：因 Kubernetes 默认不声明服务间调用拓扑，`istiod` 默认把全集群每个 Service 的 xDS 路由与端点全量推送给每一个 Sidecar，官方文档在大规模场景下明确建议做配置作用域裁剪 [[12]](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)。

![未裁剪 Sidecar 在高密节点吃掉数千 MiB 代理内存税](assets/16-gateway-service-mesh/fig-06.svg)

按 Istio 1.24 官方基准（1,000 req/s、1 KB 载荷），单 Sidecar 约占 `60 MB`、单 `ztunnel` 约占 `12 MB`。在配置状态膨胀的千服务场景下，以一组高规模假设构造示意算例（设未裁剪 `istio-proxy` 约 `120 MiB/Pod`，经 `Sidecar` CRD 裁剪后回落至 `50 MiB/Pod`，节点级 `ztunnel` 随节点连接密度在 `40–50 MiB/节点`）：

- **`20 Pods` / 节点**密度下，单机代理内存分别为 `2400 MiB`、`1000 MiB` 与 `40 MiB`；
- **`50 Pods` / 节点**密度下，拉开至 `6000 MiB`、`2500 MiB` 与 `45 MiB`；
- **`100 Pods` / 节点**高密机型上，未裁剪 Sidecar 耗单机 `12000 MiB`（约 `11.72 GiB`），裁剪后 `5000 MiB`，`ztunnel` 仅 `50 MiB`；
- 放大至 `100` 节点 × `50 Pods`（共 `5,000 Pods`）集群：未裁剪 Sidecar 总计消耗 `600,000 MiB`（约 `585.94 GiB`），而节点级 `ztunnel` 全网仅需 `4,500 MiB`（约 `4.39 GiB`），内存开销降幅超过 `99%`。

因此，超 `200` 个 Service 的传统 Sidecar 集群应在 `istio-system` 部署全局默认 `Sidecar` CRD，默认仅加载本命名空间与公共系统路由：

```yaml
apiVersion: networking.istio.io/v1
kind: Sidecar
metadata:
  name: default-egress-scope
  namespace: istio-system
spec:
  egress:
  - hosts: ["./*", "istio-system/*"]
```

3. **生命周期强耦合与批处理 `Job` 退出滞留**：在 K8s `v1.28` 前普通容器无启停序。启动时应用快于 `15001` 监听即拒连退出；结束时批处理 `Job` / `CronJob` 主容器退出 `0`，守护型 `istio-proxy` 却常驻不退，将 Pod 永久卡在 `1/2 Ready`（被迫硬编码调 `:15020/quitquitquit`）。Kubernetes `1.29+` 原生边车容器（KEP-753，`v1.29` Beta、`v1.33` GA） [[13]](https://github.com/kubernetes/enhancements/tree/master/keps/sig-node/753-sidecar-containers) 允许在 `initContainers` 声明 `restartPolicy: Always`，由 Kubelet 保证边车先通过探针再启主容器、主容器全退后自动发 `SIGTERM` 回收边车。

### 3.2 无边车演进：Istio Ambient Mesh（`ztunnel` + `waypoint`）与 Cilium 节点级代理的隔离权衡

既然多数服务只需零信任 mTLS 与四层指标，少数才需七层路由重试，Istio Ambient Mesh（GA） [[14]](https://istio.io/latest/docs/ambient/overview/) 将网格数据面解耦为四层与七层两级：

![Ambient 靠节点级隧道与按需七层代理卸下双跳损耗](assets/16-gateway-service-mesh/fig-07.svg)

1. **四层安全覆盖层（`ztunnel`：每节点 1 个轻量 Rust 守护进程）**：
   每节点运行 `1` 个由内存安全语言 Rust 编写的 `ztunnel`，剔除全部复杂七层解析。它在官方 1,000 RPS 基准中内存约 `12 MB`（随集群规模与并发连接增长），四层 p99 附加时延约 `0.1–0.2 ms`。命名空间打标 `istio.io/dataplane-mode=ambient` 即可由 `istio-cni` 零重启纳管 Pod。跨节点 `ztunnel` 之间运行 `HBONE` 协议 [[15]](https://istio.io/latest/docs/ambient/architecture/hbone/)：它放弃会破坏拥塞控制或引发 MTU 黑洞（见 [NET-01](./01-l2-l3-mtu.md)、[NET-08](./08-overlay-evpn-dpu.md)）的三层 UDP 封装，直接向对端 `15008` 端口建立双向 TLS 1.3 加密的 HTTP/2 `CONNECT` 隧道，并代持工作负载 X.509 证书传递标准 SPIFFE 身份 [[16]](https://github.com/spiffe/spiffe/blob/main/standards/SPIFFE-ID.md)：

   ```text
   spiffe://cluster.local/ns/pay-ns/sa/payment-worker
   ```

   对端 `ztunnel` 在 `15008` 端口完成身份鉴权与四层遥测后直推目标 Pod，实现零注入、零重启加密。
2. **按需七层处理层（`waypoint`：按命名空间或服务独享 Envoy）**：
   仅当某命名空间需 `HTTPRoute` 分流、gRPC 重试或七层鉴权时，执行 `istioctl waypoint apply -n checkout-ns --enroll-namespace` 按需拉起专属 `waypoint` Envoy Deployment。流量走「源 `ztunnel` -> `HBONE 15008` -> 目标专属 `waypoint` -> `HBONE 15008` -> 目标 `ztunnel`」，其余只需四层治理的服务免付七层代理开销。
3. **与 Cilium「每节点共享单 Envoy」的隔离权衡**：
   Cilium Service Mesh 用 eBPF 跑四层，并在每台宿主机运行 `1` 个全机多租户共享的 C++ Envoy 处理七层 [[17]](https://docs.cilium.io/en/stable/security/network/proxy/envoy/)。HTTP/2 HPACK 与正则解析是代理 CPU 抖动和历史内存 CVE 最密集的模块：整机共享单七层 Envoy 意味着任一租户触发慢正则或解析异常都会波及整机邻居。Istio Ambient 让节点共享的 `ztunnel` 严守精简 Rust 四层边界，把复杂的 C++ Envoy（`waypoint`）隔离在单命名空间或单服务容器内，兼顾低成本与多租户安全隔离 [[14]](https://istio.io/latest/docs/ambient/overview/)。

## 第 4 章 · 读懂 Envoy 访问日志响应标志（Response Flags）：30 秒分清网络断了还是限流熔断了

凌晨网关监控弹出 `HTTP 5xx` 告警时，不要盲目重启上游业务 Pod 或扩容网关。在 Envoy 驱动的南北网关与东西网格中，单看 HTTP 状态码（`502`、`503`、`504`）分不清故障在控制面、本地熔断器还是对端内核栈；定位依据藏在访问日志的 `%RESPONSE_FLAGS%` 与 `%RESPONSE_CODE_DETAILS%` 字段里 [[18]](https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage)。

### 4.1 关键访问日志结构与八类核心 `RESPONSE_FLAGS` 速查表

生产集群首先应确保网关与网格开启了包含响应标志、上游真实地址与各阶段耗时的结构化访问日志。一条典型的异常访问日志如下所示：

```text
[2026-12-02T07:14:22.418Z] "POST /v1/orders HTTP/2" 503 UC upstream_reset_before_response_started{connection_termination} - "-" 142 95 1 - "203.0.113.45" "grpc-go/1.66.0" "req-89ab" "checkout.app-ns:8080" "10.244.3.19:8080"
```

紧盯其中的状态码 `503`、响应标志 `UC`、详情串 `upstream_reset_before_response_started{connection_termination}` 与上游目标 `10.244.3.19:8080`，对照下图即可在 `30 秒` 内完成跨层定界 [[18]](https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage)：

![八类 Envoy 响应标志在 30 秒内区分断连与限流熔断](assets/16-gateway-service-mesh/fig-08.svg)

按数据包在 Envoy 内流转的阶段，八类高频标志对应四类不同根因：

1. **未发上物理网卡：路由与选路期拦截（`NR`、`UH`、`RL`、`UO`）**：
   - **`NR`（No route configured，`404`）与 `NC`（No cluster found，`503`）**：`NR` 表示 `Host` / `:authority` 或路径未命中任何路由规则（默认返回 `404`）；若命中路由但目标集群尚未经 `CDS` 到达（第 2.2 节竞态窗口），Envoy 实际返回 `503` 并打标 `NC`。
   - **`UH`（No healthy upstream，`503`）**：命中 Cluster 但健康端点数为 `0`，原因要么是 `EndpointSlice` 全为 `ready: false`，要么是被 `outlier_detection` 连续报错摘空。
   - **`RL`（Rate limited，`429`）**：命中本地令牌桶（`local_ratelimit`）或全局限流服务配额，属预期削峰，后端网络正常。
   - **`UO`（Upstream overflow，`503`）**：触碰本地 `circuit_breakers` 硬上限（默认 `1024` 连接或挂起流），包未出本机，直查 `upstream_cx_overflow` 与 `upstream_rq_pending_overflow`。
2. **发往对端但握手碰壁：建连期失败（`UF`）**：
   - **`UF`（Upstream connection failure，`503`，重试耗尽叠加 `UF,URX`）**：`connectTimeout` 内未收 `SYN+ACK`（路由黑洞或 `NetworkPolicy` 丢包，见 [NET-17](./17-netpol-ebpf-observability.md)）、对端崩溃回 `TCP RST`（`Connection_refused`），或强制 `STRICT` mTLS 证书校验失败（`CERTIFICATE_VERIFY_FAILED`）。
3. **连接已通但超时或被取消：响应等待期（`UT`、`DC`）**：
   - **`UT`（Upstream request timeout，`504`）**：请求已写出，但在路由超时窗口（Envoy 默认 `15 s`）内未收齐上游响应头；需警惕慢查询叠加自动重试压垮后端。
   - **`DC`（Downstream connection termination，状态码记 `0`）**：上游仍在计算，下游客户端先超时主动断连（如客户端超时 `3 s` 小于网关默认 `15 s`）。Envoy 未发出响应头即关闭连接，日志 `%RESPONSE_CODE%` 记 `0`（不记 NGINX 惯用的 `499`），并中止在途上游流。

### 4.2 偶发 `502/503 UC` 复盘：HTTP Keep-Alive 空闲超时倒序竞态

压测难以复现、偏在低峰期或固定整分钟冒出的 `503 UC`（或外层网关包装的 `502`），全称 `Upstream connection termination`，代表 Envoy 尚未收齐响应头前，上游突然单方面关闭了已建立的 TCP 长连接 [[18]](https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage)。除容器 OOMKilled 或进程异常退出外，大量偶发 `UC` 源于上下游 HTTP Keep-Alive 空闲超时倒序竞态：

1. **倒序参数组合**：Envoy 上游连接池 `idle_timeout` 默认 `1 小时`（`3600 s`），而后端框架空闲超时短得多：Node.js 默认仅 `5 s`，Tomcat、Go 或 Gunicorn 常设为 `60 s`。
2. **微秒级在途碰撞**：空闲连接静置到 `t = 60.0000 s` 时，后端定时器到期向 Envoy 发出 `TCP FIN`（见 [NET-03](./03-tcp-congestion.md)）。恰在 `FIN` 在途飞行的 `t = 59.9999 s`，Envoy 认为连接远未达 `3600 s`，从池中取出它并发出新的 `POST /v1/orders`。`0.1 ms` 后 `POST` 撞上后端已关闭套接字，被内核回以 `TCP RST`。
3. **非幂等写请求无法自动重试**：对 `POST`/`PATCH` 等非幂等方法，Envoy 无法确认后端在断连前是否已落库，为防重复写只能放弃重试，直接向客户端返回 `503 UC`。

根治原则是强制维持「下游调用方 < 网关/边车 Envoy < 上游业务后端」的空闲超时递增阶梯，始终由发起方先于接收方回收空闲连接：

```text
下游客户端 SDK (45 s)  <  网关或 Sidecar Envoy 上游池 idleTimeout (50 s)  <  后端 Tomcat / Node.js keepAliveTimeout (65 s)
```

将 Envoy 上游池 `idleTimeout` 设为 `50 s`、后端 `keepAliveTimeout` 调至 `65 s`（Node.js `headersTimeout` 设 `66 s`）后，由空闲超时倒序竞态引发的偶发 `503 UC` 即可消除。

### 4.3 【公开事故】GitHub 美中区 Istio Sidecar 并发饱和触发 `4` 台 HAProxy 耗尽与重试风暴（`2026-08-17`，`7 h 47 min`）

`2026-08-17 13:28`–`21:15 UTC`（总计 `7 h 47 min`），GitHub.com 的 Web、API、认证（SAML/OIDC、SCIM）、Actions 与 Copilot 出现大面积错误与延迟飙升，峰值期间 Web/API 报错率约 `20%`，归档与原始内容下载报错率约 `50%`（多数服务于 `16:36 UTC` 恢复，Actions 降级至约 `18:03 UTC`，Copilot Token Service 于 `21:02 UTC` 完全恢复） [[20]](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)。

直接起因发生在美中数据中心创下流量新高时：一个 Istio Sidecar Pod 触及自身并发上限，但由于自动扩缩策略只监控宿主应用服务指标、未覆盖 Sidecar 并发与容量上限，导致该 Sidecar 未能及时扩容 [[20]](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)。局部饱和迅速级联，最终使 `4` 台 HAProxy 负载均衡节点耗尽流表上限、劣化认证网关路径，并被网关侧的乐观重试进一步放大并压垮内部负载均衡器；同步暂停这 `4` 台节点上的 HAProxy 后，平台即刻出现大面积恢复 [[20]](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)。而在将流量迁往美东弗吉尼亚节点期间，单个内部端点响应延迟触发了 VS Code 客户端潜伏的重试缺陷，把 Copilot Token Service 流量从常态 `7–9K RPS` 放大约 `10` 倍至 `70–100K RPS`；团队通过临时收紧网关重试、在负载均衡层对入站令牌请求返回 `403` 截断重试循环并按站点逐步放量才彻底恢复 [[20]](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)。这起事故直指网格与网关运维的两条底线：自动扩缩指标必须纳入 Sidecar 代理自身并发上限，且网关与客户端重试必须锁定重试预算与退避防线。

## 第 5 章 · Runbook：网关与服务网格 502/503/504 排障与 mTLS 灰度迁移清单

遇到南北网关或东西网格突增 `502/503/504`、路由不生效、代理内存上涨或推进全集群零信任 mTLS 加密时，按以下四路定界树与 12 项核查清单逐项收敛：

![网关与网格故障按标志、同步态、水位与证书四路定界](assets/16-gateway-service-mesh/fig-09.svg)

- [ ] **1. 提取访问日志 `RESPONSE_FLAGS` 在 `30 秒` 内锁定故障层**：检索网关或源/目代理日志中的 `%RESPONSE_CODE%`、`%RESPONSE_FLAGS%` 与 `%RESPONSE_CODE_DETAILS%`。判据：`NR/NC/UH` 查控制面路由、集群与端点健康；`UO/RL` 查本地断路器与限流配额（免抓包）；`UF` 查网络连通、目标端口与 mTLS 证书；`UT` 查慢查询与默认 `15 s` 路由超时；`UC` 直查长连接空闲超时倒序。
- [ ] **2. 核验 Gateway API 三层资源状态条件与 `ReferenceGrant` 授权**：执行 `kubectl describe gateway <gw> -n infra-ns` 与 `kubectl describe httproute <route> -n <app-ns>`。判据：`Accepted`、`Programmed`、`ResolvedRefs` 三项条件必须全为 `True`；若报 `RefNotPermitted`，立即在目标后端所在命名空间补齐双向匹配的 `ReferenceGrant`。
- [ ] **3. 确认南北向网关已旁路 `NodePort` 直连 `EndpointSlice` 并透传真实源 IP**：执行 `istioctl proxy-config endpoint <gateway-pod> -n infra-ns --cluster "<cluster>"`。判据：上游端点列表必须为真实 `PodIP:targetPort`（严禁指向单个虚拟 `ClusterIP`），四层负载均衡与 Envoy 监听器已对齐 `PROXY v2` 及受信跳数 `xff_num_trusted_hops`。
- [ ] **4. 审计控制面 xDS 同步状态与 ADS 热身延迟**：执行 `istioctl proxy-status` 并采集控制面 `pilot_xds_push_time` 指标。判据：所有代理的 `CDS`、`LDS`、`EDS`、`RDS` 状态必须为 `SYNCED`（无 `STALE` 或 `NOT SENT`），xDS 推送耗时 P99 `< 1 s`；禁止使用无序独立流下发以免发版切流闪现 `503 NC/UH`。
- [ ] **5. 排查 Envoy 断路器默认 `1024` 阈值静默溢出**：在网关或 Sidecar 执行 `curl -s http://127.0.0.1:15000/stats/prometheus | grep -E 'upstream_cx_overflow|upstream_rq_pending_overflow|upstream_rq_active_overflow|upstream_rq_retry_overflow'`。判据：各项 `overflow` 增长率必须为 `0`；一旦出现 `overflow > 0` 伴随 `503 UO`，按利特尔法则 $`\text{RPS} \times \text{RTT}_{\text{p99}} \times 2`$ 显式上调默认 `1024` 上限，并保持 `retry_budget` 在 `20%` 以内防重试风暴。
- [ ] **6. 核查被动异常点驱逐水位与 `50%` 恐慌模式触发记录**：查询 `/stats/prometheus | grep -E 'outlier_detection.ejections_active|lb_healthy_panic|lb_local_cluster_not_ok'`。判据：单副本硬件灰故障应由 `consecutive5xxErrors: 5` 在秒级隔离（基础窗口 `30 s`）；若驱逐比例逼近 `maxEjectionPercent: 50` 或触发 Panic Mode，说明故障在下游共享存储/数据库而非单个容器。
- [ ] **7. 校验三可用区优先路由（`PreferClose`）的 `66.7%` 溢出冗余水位**：检查 `Service.spec.trafficDistribution` 与 `DestinationRule.localityLbSetting`，运行 `python3 tools/arith.py headroom 3` 核算容量。判据：3 可用区对称架构日常稳态峰值利用率必须压在 `< 66.7%` 安全线内，且必须保留过载因子（默认 `140%`）跨可用区自动溢出能力，严禁硬锁同区。
- [ ] **8. 矫正上下游 Keep-Alive 空闲超时阶梯以消灭偶发 `502/503 UC`**：核查 `/stats/prometheus | grep upstream_cx_destroy_remote_with_active_rq` 与业务容器框架配置。判据：该指标增量须为 `0`；强制执行 `下游调用方 < Envoy 上游池 idleTimeout（如 50 s） < 后端应用 keepAliveTimeout（如 65 s）`，预留 `10–15 s` 安全缓冲差。
- [ ] **9. 治理千服务集群的 Sidecar 内存开销**：执行 `istioctl proxy-config cluster <pod> | wc -l` 统计单个代理加载的上游集群数。判据：在超 `200` 个（尤其 `1,000+` 个）Service 的传统网格集群中，必须在 `istio-system` 部署全局默认 `Sidecar` CRD 裁剪 `egress.hosts`，将单 Pod 代理内存从 `120 MiB` 压回 `50 MiB` 左右，或规划迁入 Ambient 模式。
- [ ] **10. 根治批处理 `Job` / `CronJob` 挂死不退与启动 `Connection refused` 竞态**：检查集群版本 `kubectl version` 与注入模板中 `istio-proxy` 所在字段。判据：在 Kubernetes `1.29+` 集群中启用原生边车特性（`values.pilot.env.ENABLE_NATIVE_SIDECARS=true`，即在 `initContainers` 中声明 `restartPolicy: Always`），确保边车先于主容器就绪、晚于 `Job` 主容器自动退出。
- [ ] **11. 核验 Ambient Mesh 节点 `ztunnel`、`HBONE 15008` 隧道与 `waypoint` 状态**：执行 `istioctl ztunnel-config workloads` 与 `istioctl ztunnel-config services`。判据：已纳管 Pod 的协议列须显示为 `HBONE` 且绑定正确 `spiffe://` 身份，宿主机防火墙与 `NetworkPolicy` 必须双向放行 TCP `15008` 端口，需七层治理的命名空间确认 `waypoint` Deployment 副本健康就绪。
- [ ] **12. 按四步零中断规程推进 `PERMISSIVE -> STRICT` 强制 mTLS 迁移**：严禁在存量明文集群直接切全局 `STRICT` [[19]](https://istio.io/latest/docs/tasks/security/authentication/mtls-migration/)。判据：① 先下发全局 `PeerAuthentication: PERMISSIVE`（同时兼容明文与 mTLS）；② 观测 Prometheus `sum(rate(istio_requests_total{connection_security_policy="none"}[5m])) by (destination_service_name)` 找出所有未纳管明文调用方（如集群外定时脚本、未打标命名空间）并逐一纳管；③ 确认目标服务明文请求速率连续 `24 h` 为 `0` 后，先按单工作负载 -> 单命名空间灰度切换 `mode: STRICT`；④ 观察无 `503 UF` 报错后最后收紧根命名空间默认 `STRICT` 策略。

## 延伸阅读

- [NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)：网关 TLS 1.3 终结、X.509 证书链校验、ALPN 协商与边缘 HTTP/3 接入原理。
- [NET-12｜多数据中心｜多活与跨地域网络：光速时延下限、同城双活、异地单元化与流量逃逸](./12-multi-dc-ha.md)：多可用区 `66.7%` 冗余水位算术、单元化路由与全局流量逃逸切换流程。
- [NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md)：四层 `ClusterIP` / `EndpointSlice` 机制、`NodePort` 丢源 IP 根因与 HTTP/2 偏斜背景。
- [NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)：四/七层 `NetworkPolicy` 差异、网格 `15008` 端口放行及 `pwru`/Hubble 内核丢包定位。
- [SRE-RunBook｜第 15 章：微服务强弱依赖治理、超时阶梯与重试预算](https://zyaochen.github.io/sre-runbook/15-dependency-governance/)：端到端超时阶梯、幂等键设计与防重试放大规范。
- [SRE-RunBook｜第 19 章：云原生南北网关与服务网格生产运维演练](https://zyaochen.github.io/sre-runbook/19-traffic-mesh-gateway/)：金丝雀切流、故障注入演练与控制面升降级预案。
- [nginx-devops｜云原生篇 03：从 Ingress-NGINX 平滑迁移至 Kubernetes Gateway API](https://zyaochen.github.io/nginx-devops/cloud/03-gateway-api/)：存量 `nginx.ingress.kubernetes.io/*` 注解向标准 `HTTPRoute` 强类型字段的映射指南。

## 参考文献

[1] Kubernetes Documentation. Ingress Concepts and Resource Specification (2025) [https://kubernetes.io/docs/concepts/services-networking/ingress/](https://kubernetes.io/docs/concepts/services-networking/ingress/)

[2] Kubernetes SIG Network. Kubernetes Gateway API Specification (v1.2 Standard Channel) (2024) [https://gateway-api.sigs.k8s.io/](https://gateway-api.sigs.k8s.io/)

[3] Kubernetes SIG Network. Gateway API Security Model — Roles and ReferenceGrant (2024) [https://gateway-api.sigs.k8s.io/docs/concepts/security/](https://gateway-api.sigs.k8s.io/docs/concepts/security/)
[4] Willy Tarreau / HAProxy Technologies. The PROXY Protocol Versions 1 & 2 Specification (2020) [https://www.haproxy.org/download/2.9/doc/proxy-protocol.txt](https://www.haproxy.org/download/2.9/doc/proxy-protocol.txt)

[5] Envoy Project. Threading Model (Envoy Proxy Documentation) [https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/intro/threading_model](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/intro/threading_model)
[6] Envoy Proxy Documentation. xDS REST and gRPC Protocol — Eventual Consistency Considerations and Cluster Warming (2025) [https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol](https://www.envoyproxy.io/docs/envoy/latest/api-docs/xds_protocol)

[7] Envoy Proxy Documentation. Circuit Breaking Architecture Overview and Default Thresholds (2025) [https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/circuit_breaking](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/circuit_breaking)

[8] Envoy Proxy Documentation. Outlier Detection Architecture Overview (2025) [https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/outlier](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/outlier)

[9] Gaurav Kumar Ghildiyal & Rob Scott. KEP-4444: Traffic Distribution for Services (Kubernetes Enhancements, 2024–2025) [https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/4444-service-traffic-distribution](https://github.com/kubernetes/enhancements/tree/master/keps/sig-network/4444-service-traffic-distribution)

[10] Istio Documentation. Locality Load Balancing [https://istio.io/latest/docs/tasks/traffic-management/locality-load-balancing/](https://istio.io/latest/docs/tasks/traffic-management/locality-load-balancing/)

[11] Istio Documentation. Application Requirements — Port Assignments (15001/15006/15008) and Sidecar Constraints [https://istio.io/latest/docs/ops/deployment/application-requirements/](https://istio.io/latest/docs/ops/deployment/application-requirements/)

[12] Istio Documentation. Performance and Scalability — Data Plane Latency and Memory Footprint (2025) [https://istio.io/latest/docs/ops/deployment/performance-and-scalability/](https://istio.io/latest/docs/ops/deployment/performance-and-scalability/)

[13] Sergey Kanzhelev, Matthias Bertschy, Joe Betz & Gunju Kim. KEP-753: Sidecar Containers (Kubernetes Enhancements, 2018–2025) [https://github.com/kubernetes/enhancements/tree/master/keps/sig-node/753-sidecar-containers](https://github.com/kubernetes/enhancements/tree/master/keps/sig-node/753-sidecar-containers)

[14] Istio Project. Ambient Mode Overview, ztunnel Architecture, and Waypoint Proxies (GA) (2024–2025) [https://istio.io/latest/docs/ambient/overview/](https://istio.io/latest/docs/ambient/overview/)

[15] Istio Project. HBONE (HTTP-Based Overlay Network Environment) Transport Specification (2024) [https://istio.io/latest/docs/ambient/architecture/hbone/](https://istio.io/latest/docs/ambient/architecture/hbone/)

[16] CNCF SPIFFE Project. The SPIFFE Identity and Verifiable Identity Document [https://github.com/spiffe/spiffe/blob/main/standards/SPIFFE-ID.md](https://github.com/spiffe/spiffe/blob/main/standards/SPIFFE-ID.md)

[17] Cilium Documentation. Envoy Proxy (Per-Node Deployment Architecture) [https://docs.cilium.io/en/stable/security/network/proxy/envoy/](https://docs.cilium.io/en/stable/security/network/proxy/envoy/)

[18] Envoy Proxy Documentation. Access Logging — Command Operators and RESPONSE_FLAGS Reference (2025) [https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage](https://www.envoyproxy.io/docs/envoy/latest/configuration/observability/access_log/usage)

[19] Istio Documentation. Mutual TLS Migration (PERMISSIVE to STRICT PeerAuthentication) (2025) [https://istio.io/latest/docs/tasks/security/authentication/mtls-migration/](https://istio.io/latest/docs/tasks/security/authentication/mtls-migration/)

[20] GitHub Status. Incident Report for GitHub.com (August 17, 2026) [https://www.githubstatus.com/incidents/zkxwbgr0cnmx](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)

---

上一篇：[NET-15｜云原生｜Kubernetes 服务转发：从 iptables、IPVS、nftables 到 eBPF Socket LB](./15-k8s-service-ebpf.md) · [目录](./README.md) · 下一篇：[NET-17｜云原生｜云原生网络安全与可观测：NetworkPolicy、DNS 竞态与 eBPF 丢包追踪](./17-netpol-ebpf-observability.md)


