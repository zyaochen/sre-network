# NET-21｜索引｜网络排障 Runbook 总表与公开网络事故案例库

> 这一卷将前 20 篇收拢为两份值班台工具：第一份覆盖五层网络共 20 份排障清单（243 项检查，100% 附带终端命令与量化判据），按四个核心维度、五个实战时机与「前 60 秒先敲哪第一条命令」重排；第二份收录 2008 至 2026 年间 18 起核心公开网络事故卡片与 14 起正文扩充公开一手案例索引（合计 32 起），拆解触发点、五种共同放大器与对冲机制，并给出改写为混沌演练题的五步流程。
>
> 适用范围：值班告警前 60 秒快速定界、事故复盘对照与季度网络混沌演练题库建设。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **全书 20 篇正文收尾共 20 份清单、243 项检查，100% 携带终端命令与量化判据**。基础层（`NET-01`–`NET-05`，`5` 份）共 `61` 项，平均 `12.2` 项；数据中心层（`NET-06`–`NET-09`，`4` 份）共 `48` 项，平均 `12.0` 项；多数据中心层（`NET-10`–`NET-13`，`4` 份）共 `49` 项，平均 `12.25` 项；云原生层（`NET-14`–`NET-17`，`4` 份）共 `48` 项，平均 `12.0` 项；AI 基础设施层（`NET-18`–`NET-20`，`3` 份）共 `37` 项，平均 `12.33` 项。加上本篇 `12` 项与 [NET-22](./22-network-arithmetic.md) `12` 项，全书共 `22` 份清单、`267` 项检查。
- **告警前 60 秒只敲对应清单「第 1 条命令」，先排除一半错误假说**。全站掉流 `3 min` 内核对近 `30 min` 变更防乌龙（[NET-13](./13-edge-ddos-outages.md)）；代理报 `502`–`504` 在 `30 s`（`30 秒`）内抽 `%RESPONSE_FLAGS%` 定界（[NET-16](./16-gateway-service-mesh.md)）；RoCEv2 掉速敲 `pfcwd show stats` 抓 `100–200 ms` 死卡反压风暴（[NET-19](./19-rdma-rocev2-pfc.md)）。
- **18 起大事故触发点往往很小，严重程度取决于缺乏爆炸半径隔离的放大器**。巴基斯坦电信宣告的 `/24` 压制合法 `/22`，令 YouTube 断网约 `2 h`[[1]](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)。Meta 骨干指令断开全部骨干连接并触发权威 DNS 撤回 BGP、阻断主网与带外访问，外部观测断网近 `6 h`[[2]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。GitHub `43 s` 闪断触发异步切主，引出 `24 h 11 min` 降级恢复与数据核对[[3]](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/)。
- **未经隔离的配置变更与同域依赖最易拉长恢复时长**。Fastly 潜伏软件缺陷被客户合法配置变更触发，致 `85%` 网络返回错误，耗时 `49 min` 恢复 `95%` 网络[[4]](https://www.fastly.com/blog/summary-of-june-8-outage)。AWS `us-east-1` 连接风暴占满内部承载网，同网的内部 DNS、监控与部署工具受阻近 `7 h`[[5]](https://aws.amazon.com/message/12721/)。
- **万卡 AI 集群经全局同步屏障放大单点亚健康**。Llama 3 `16,384` 卡 `54` 天意外中断 `419` 次[[6]](https://arxiv.org/abs/2407.21783)。MegaScale `12,288` 卡实证[[7]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)单点硬件或网络故障即可拖停全局同步训练，须靠自动诊断与快速恢复压缩停机时长（MegaScale 实测诊断 `< 10 min`、检查点追回 `< 15 min`）。

![全书 20 份正文清单共 243 项检查，100% 附带量化判据](assets/21-runbook-outage-index/fig-01.svg)

| 章 | 解决的核心问题 | 产出速查表与工程资产 |
|---|---|---|
| 第 1 章 | 20 份正文清单怎样按四个网络维度与五个时机快速调取？ | 五层统计表、四维分层图、五时机调用路由表 |
| 第 2 章 | 告警触发前 60 秒，每份清单应该先敲哪第一条命令？ | 五层 20 份清单首条命令与假说排除总表 |
| 第 3 章 | BGP 误配、劫持泄露与连坐撤回怎样在几分钟内中断全网连通？ | 6 起公网与骨干 BGP 事故卡片（2008–2022） |
| 第 4 章 | 光纤闪断、控制面同域自锁与快通道推送怎样拖长恢复时长？ | 6 起跨机房与云控制面事故卡片（2018–2025） |
| 第 5 章 | DDoS 协议耗尽、K8s 内核丢包与万卡 AI 网络故障如何触发？ | 6 起协议、容器与智算网络故障卡片（2016–2024） |
| 第 6 章 | 18 起事故共有哪五种放大器，怎样改成安全的混沌演练题？ | 五大放大器对冲表、五步演练流程、四象限优先级 |
| 第 7 章 | 每季度怎样核验清单落地率与演练库覆盖度？ | 12 项带硬阈值的自检清单 |

---

## 第 1 章 · 20 份排障清单、243 项检查按四个网络维度与五个时机索引

能上凌晨值班台的排障清单受两条约束：单份条目控制在 `12`–`13` 项（`15 min` 内能完整过完），且每项自带命令行与数字红线。

### 1.1 五层架构与全书 22 份清单、267 项检查精确盘点

20 篇正文各以一份清单收尾，合计 `20` 份、`243` 项；连同本卷第 7 章自检清单（`12` 项）与 [NET-22](./22-network-arithmetic.md) 算术评审清单（`12` 项），全书共 `22` 份、`267` 项：

| 网络分层 | 覆盖篇目 | 清单数 | 各篇项数分布 | 层内合计 | 平均项数 | 量化判据覆盖 |
|---|---|---|---|---|---|---|
| 基础层 | `NET-01`–`NET-05` | `5` | `12 + 12 + 12 + 12 + 13` | `61` 项 | `12.2` | `100%` |
| 数据中心层 | `NET-06`–`NET-09` | `4` | `12 + 12 + 12 + 12` | `48` 项 | `12.0` | `100%` |
| 多数据中心层 | `NET-10`–`NET-13` | `4` | `12 + 12 + 12 + 13` | `49` 项 | `12.25` | `100%` |
| 云原生层 | `NET-14`–`NET-17` | `4` | `12 + 12 + 12 + 12` | `48` 项 | `12.0` | `100%` |
| AI 基础设施层 | `NET-18`–`NET-20` | `3` | `12 + 12 + 13` | `37` 项 | `12.33` | `100%` |
| 正文五层小计 | `NET-01`–`NET-20` | `20` | 仅 `NET-05/13/20` 为 `13` 项，余均 `12` 项 | `243` 项 | `12.15` | `100%` |
| 索引与算术卷 | `NET-21`、`NET-22` | `2` | `12 + 12` | `24` 项 | `12.0` | `100%` |
| 全书总计 | `NET-01`–`NET-22` | `22` | — | `267` 项 | `12.14` | `100%` |

### 1.2 映射到四个网络核心维度

按全书总纲的四维框架（连通与寻址、容量与排队、故障域与收敛、可观测与防护）归并 20 份正文清单，便于架构评审补齐短板：

![20 份排障清单落入四个核心维度，先定连通再查排队与收敛](assets/21-runbook-outage-index/fig-02.svg)

- **连通与寻址（`5` 份，`60` 项）**：[NET-01](./01-l2-l3-mtu.md)（载波/ARP/MTU）、[NET-02](./02-ip-routing-ecmp.md)（LPM/策略路由/ECMP）、[NET-08](./08-overlay-evpn-dpu.md)（VXLAN/EVPN/DPU）、[NET-14](./14-container-cni.md)（Netns/IPAM）、[NET-18](./18-ai-collective-traffic.md)（NVLink `NV18` / PCIe `PIX` / 三网隔离）。
- **容量与排队（`5` 份，`60` 项）**：[NET-03](./03-tcp-congestion.md)（TCP 队列/BDP/BBR）、[NET-04](./04-udp-quic-dns-tls.md)（DNS/TLS/QUIC 耗时）、[NET-09](./09-microburst-kernel-bypass.md)（微突发/Incast/XDP）、[NET-16](./16-gateway-service-mesh.md)（`502`–`504` 熔断）、[NET-19](./19-rdma-rocev2-pfc.md)（`PFC_XOFF` 与 DCQCN 水线）。
- **故障域与收敛（`6` 份，`72` 项）**：[NET-06](./06-clos-topology.md)（Clos 收敛比/摘流）、[NET-07](./07-dc-bgp-bfd.md)（机房 BGP/BFD）、[NET-10](./10-dci-backbone-srv6.md)（`.kmz` 同沟审计/SRv6）、[NET-11](./11-internet-bgp-anycast.md)（BGP 劫持/Anycast）、[NET-12](./12-multi-dc-ha.md)（跨区切流）、[NET-15](./15-k8s-service-ebpf.md)（`EndpointSlice` / eBPF LB）。
- **可观测与防护（`4` 份，`51` 项）**：[NET-05](./05-linux-netstack.md)（Ring/`ksoftirqd` 丢包）、[NET-13](./13-edge-ddos-outages.md)（DDoS 止损/四道变更门禁）、[NET-17](./17-netpol-ebpf-observability.md)（DNS 竞态/`pwru`）、[NET-20](./20-gpu-fabric-sre.md)（光模块 FEC 失锁/慢卡隔离）。

### 1.3 按五个运维实战时机调取清单

| 运维时机 | 核心动作与时限红线 | 首选主清单 | 联动下钻清单 |
|---|---|---|---|
| ① 告警刚响前 15 min 定界 | `3 min` 排变更乌龙，`15 min` 分清网络故障还是应用故障 | 外网掉流 [NET-13](./13-edge-ddos-outages.md)；K8s 5xx [NET-16](./16-gateway-service-mesh.md)；单机断连 [NET-03](./03-tcp-congestion.md)；万卡挂死 [NET-20](./20-gpu-fabric-sre.md) | 公网路由 [NET-11](./11-internet-bgp-anycast.md)；Service 切片 [NET-15](./15-k8s-service-ebpf.md)；PFC 风暴 [NET-19](./19-rdma-rocev2-pfc.md)；二三层 [NET-01](./01-l2-l3-mtu.md)、[NET-02](./02-ip-routing-ecmp.md) |
| ② 吞吐不达标与长尾毛刺深挖 | 抓出均值掩盖的微秒微突发、竞态丢包或 MTU 黑洞 | 机房尾延迟 [NET-09](./09-microburst-kernel-bypass.md)；K8s `5000 ms` 毛刺 [NET-17](./17-netpol-ebpf-observability.md)；跨洲低速 [NET-03](./03-tcp-congestion.md) | 内核队列 [NET-05](./05-linux-netstack.md)；握手拆解 [NET-04](./04-udp-quic-dns-tls.md)；隧道巨帧 [NET-08](./08-overlay-evpn-dpu.md) |
| ③ 高危路由与安全策略变更前后 | 零自锁、零泄露，异常 `5 min` 自动回滚 | 边界/骨干变更 [NET-13](./13-edge-ddos-outages.md)（后 6 项）、[NET-07](./07-dc-bgp-bfd.md) | 交换机摘流 [NET-06](./06-clos-topology.md)；mTLS 灰度 [NET-16](./16-gateway-service-mesh.md)；安全策略 [NET-17](./17-netpol-ebpf-observability.md) |
| ④ 新机房 / K8s / 万卡集群交付验收 | 放流开训前一次性拦下串线、同沟与降速硬件 | Clos 布线 [NET-06](./06-clos-topology.md)；DCI 专线 [NET-10](./10-dci-backbone-srv6.md)；AI 节点门禁 [NET-18](./18-ai-collective-traffic.md) | CNI 规划 [NET-14](./14-container-cni.md)；无损水线 [NET-19](./19-rdma-rocev2-pfc.md)；容量复算 [NET-22](./22-network-arithmetic.md) |
| ⑤ 跨可用区 / 整机房容灾切流演练 | 实测收敛与切流耗时达标，验证独立带外存活 | 跨 AZ/地域逃逸 [NET-12](./12-multi-dc-ha.md)；演练流程自检 NET-21 | 公网调度 [NET-11](./11-internet-bgp-anycast.md)；应用层切流协同见 [SRE-RunBook 第 13 篇](https://zyaochen.github.io/sre-runbook/13-traffic-failover/) |

---

## 第 2 章 · 每份清单先敲哪第一条命令（五层速查总表）

全书每份清单的第 1 条检查项均为信息增益最高的只读探针：在 `< 60 s`（`60` 秒）内敲一行命令，即可证伪一半错误方向。

![告警响后前 60 秒按症状树分流，首条命令先排除一半假说](assets/21-runbook-outage-index/fig-03.svg)

### 2.1 基础层（`NET-01`–`NET-05`：`5` 份清单，共 `61` 项，平均 `12.2` 项）

| 篇目 | 排障清单名称 | 项数 | 先敲的第一条命令 | `< 60 s` 内排除或锁定的故障假说 |
|---|---|---|---|---|
| [NET-01](./01-l2-l3-mtu.md) | 二层连通、ARP 异常与 MTU 黑洞排障清单 | `12` | `ip -s -s link show dev <iface>`（或读 `carrier_changes`）与 `ethtool <iface>` | 确认同具 `UP` 与 `LOWER_UP`、`Duplex: Full` 且 `carrier_changes` 不涨，秒级排除掉线与半双工降速 |
| [NET-02](./02-ip-routing-ecmp.md) | IP 选路异常、ECMP 极化与非对称丢包排障清单 | `12` | `ip route get <dst_ip> from <src_ip>` | 模拟内核真实出向选路 `via <nexthop> dev <iface> table <id>`，找出 `/25`、`/32` 明细泄露或策略路由走偏 |
| [NET-03](./03-tcp-congestion.md) | TCP 建连超时、吞吐受限与尾延迟毛刺排障清单 | `12` | `ss -s` 与 `ss -tan \| awk 'NR>1 {print $1}' \| sort \| uniq -c` | 盘点状态水位：`SYN-SENT` 上升查下游黑洞；`CLOSE-WAIT` 只增不减 `100%` 锁定本机进程漏调 `close()` |
| [NET-04](./04-udp-quic-dns-tls.md) | DNS 解析、TLS 1.3 握手与 QUIC/HTTP/3 排障清单 | `12` | `curl -w` 采四阶段时间戳相减 | 核对缓存下 DNS `< 5 ms`、TCP 约 `1 RTT`、TLS 1.3 约 `1 RTT + < 10 ms`，锁定慢在解析、握手还是首包 |
| [NET-05](./05-linux-netstack.md) | Linux 单机网络栈静默丢包与软中断瓶颈排障清单 | `13` | 隔 `5 s` 跑 `ethtool -S eth0 \| grep -E 'missed\|drop\|crc\|fcs'` | `rx_crc_errors > 0` 定界物理层错包；`rx_missed_errors` 递增证实内核收包慢致网卡 FIFO 溢出 |

### 2.2 数据中心层（`NET-06`–`NET-09`：`4` 份清单，共 `48` 项，平均 `12.0` 项）

| 篇目 | 排障清单名称 | 项数 | 先敲的第一条命令 | `< 60 s` 内排除或锁定的故障假说 |
|---|---|---|---|---|
| [NET-06](./06-clos-topology.md) | Clos 机房容量评估、故障域审计与交换机无损摘流清单 | `12` | `lldpctl -f json`（SONiC `show lldp table`） | 核验每台 Leaf 上联一对一连齐全部目标 Spine，排除双线重连同台 Spine 或跨 Pod 错插 |
| [NET-07](./07-dc-bgp-bfd.md) | 数据中心 BGP 会话震荡、ECMP 不均与收敛慢排障清单 | `12` | `vtysh -c "show bgp summary"` | 核对 `State/PfxRcd` 为正整数且 `InQ/OutQ = 0`；卡在 `Idle (PfxCt)` 秒级确诊 `maximum-prefix` 熔断 |
| [NET-08](./08-overlay-evpn-dpu.md) | VXLAN/GENEVE 隧道不通、吞吐下降与 EVPN 路由异常排障清单 | `12` | `ip route get <vtep>` 与 `ping -M do -s 8972 <vtep>` | 核验 Underlay 可达（RTT `< 1 ms`）与 `9000 B` 巨型帧（`1500 B` 测 `1472`），拦截沿途交换机漏改 MTU |
| [NET-09](./09-microburst-kernel-bypass.md) | 微突发丢包、Incast 尾延迟与高速数据面排障清单 | `12` | 隔 `5 s` 查交换机口 `show queue counters <iface>` | 绕开分钟均值假象：出向 `tx_discards` 持续递增且 `CRC = 0` 时，优先锁定出向队列拥塞或浅缓冲微突发丢包 |

### 2.3 多数据中心层（`NET-10`–`NET-13`：`4` 份清单，共 `49` 项，平均 `12.25` 项）

| 篇目 | 排障清单名称 | 项数 | 先敲的第一条命令 | `< 60 s` 内排除或锁定的故障假说 |
|---|---|---|---|---|
| [NET-10](./10-dci-backbone-srv6.md) | DCI 专线选型验收、SRLG 同沟审计与跨机房丢包抖动排障清单 | `12` | 比对双运营商全程光缆 `.kmz` 经纬度与出局人井 | 确认南北独立出局井引出且桥隧咽喉间距 `> 500 m`，验收期排除间距 `0 m` 的同沟双断 |
| [NET-11](./11-internet-bgp-anycast.md) | 公网局部地区不可达、跨运营商丢包与 BGP 异常排障清单 | `12` | `whois -h bgp.tools " -v <VIP>"` 与 RIPE Stat API | 校验全球 `> 300` 观测点可见性与起源 AS 一致性，快速抓获 `/24`、`/21` 子前缀劫持或路由泄露 |
| [NET-12](./12-multi-dc-ha.md) | 跨可用区/跨地域演练前核查与整机房断网切流清单 | `12` | `python3 tools/arith.py fiber <km>` 与 `mtr -rwc 100` | 复算物理光速 RTT 下限并核查 Trace 串行跳数，拦截跨地域（RTT `≥ 10 ms`）串行查主库放大延迟 |
| [NET-13](./13-edge-ddos-outages.md) | DDoS 应急止损与高危网络路由变更门禁清单 | `13` | `3 min` 内核对近 `30 min` 变更时间线与 `bgp.tools` | 入向带宽未上涨而刚有路由/网关发布时，立即冻结回滚变更，防止把自身误操作当 DDoS 开黑洞 |

### 2.4 云原生层（`NET-14`–`NET-17`：`4` 份清单，共 `48` 项，平均 `12.0` 项）

| 篇目 | 排障清单名称 | 项数 | 先敲的第一条命令 | `< 60 s` 内排除或锁定的故障假说 |
|---|---|---|---|---|
| [NET-14](./14-container-cni.md) | Pod 网络不通、CNI 地址耗尽与跨节点吞吐劣化排障清单 | `12` | `kubectl describe pod` 与 `journalctl -u containerd \| grep -i cni` | 快速区分 `no IP addresses available`（地址池满）、云 API `RequestLimitExceeded` 与 CNI 配置缺失 |
| [NET-15](./15-k8s-service-ebpf.md) | Kubernetes Service 转发不通、源 IP 丢失与滚动发布报错排障清单 | `12` | `kubectl get endpointslices -l kubernetes.io/service-name=<svc> -o yaml` | 核对 `ready: true` 切片与容器监听端口一致（防超 `1000` 副本旧 `Endpoints` 截断），区分空切片与转发故障 |
| [NET-16](./16-gateway-service-mesh.md) | 网关与服务网格 502/503/504 排障与 mTLS 灰度迁移清单 | `12` | 提取访问日志 `%RESPONSE_FLAGS%` 字段 | `30 秒` 内免抓包锁定故障层：`NR/UH` 查路由健康，`UO/RL` 查熔断限流，`UF` 查连通/mTLS，`UT` 查超时，`UC` 查空闲断连 |
| [NET-17](./17-netpol-ebpf-observability.md) | K8s DNS 5 秒毛刺、NetworkPolicy 误拦与内核丢包定位清单 | `12` | `sudo conntrack -S` 与 `sysctl net.netfilter.nf_conntrack_count` | 核查表使用率 `< 75%` 且 `drop = 0`；各核 `insert_failed` 递增直接锁定同源口 UDP DNAT 竞态 |

### 2.5 AI 基础设施层（`NET-18`–`NET-20`：`3` 份清单，共 `37` 项，平均 `12.33` 项）

| 篇目 | 排障清单名称 | 项数 | 先敲的第一条命令 | `< 60 s` 内排除或锁定的故障假说 |
|---|---|---|---|---|
| [NET-18](./18-ai-collective-traffic.md) | AI 节点交付 PCIe/NVLink/RDMA 拓扑核验与 nccl-tests 压测门禁清单 | `12` | `nvidia-smi topo -m` | 核验 `8` 卡全为 `NV18` 且同号 `(GPU_i, mlx5_i)` 为 `PIX`，拦截插槽错配导致的跨插槽 `SYS` 或上绕根复合体的 `PHB` |
| [NET-19](./19-rdma-rocev2-pfc.md) | RoCEv2 / InfiniBand 集群无损水线核对、PFC 风暴止损与慢流排障清单 | `12` | 登录 Leaf/Spine 跑 `pfcwd show stats` | 核查 `STORM DETECTED > 0` 或持续暂停 `100–200 ms` 切 `drop` 的端口，隔离死卡风暴源 |
| [NET-20](./20-gpu-fabric-sre.md) | 万卡 AI 集群光模块巡检、NCCL 超时挂死与慢节点隔离清单 | `13` | `sudo mlxlink -d mlx5_0 -m`（或 `ethtool -m`） | 核查光模块壳温 `< 68 °C`（超 `70 °C` 告警）、`Rx Power > -8.0 dBm` 且通道极差 `< 2.5 dB`，拦截光衰热失锁 |

---

## 第 3 章 · 公开网络事故库（上）：BGP 路由配置、劫持泄露与全局连坐撤回

第 3 至第 5 章按统一卡片格式收录 18 起公开网络事故（每章 `6` 起），逐一标明时间与时长、触发动作、放大机制、恢复方式与对应排障清单。

第一组聚焦互联网与大型骨干网的控制面协议 BGP。BGP 默认信任对端宣告并严格服从最长前缀匹配（LPM）。一旦缺少前缀过滤、数量熔断与最小活跃底线，单台设备的一行配置改动即可在几十秒内扩散至全球默认无路由表区（DFZ）：

![六起 BGP 路由大事故：一行缺护栏的策略几分钟内波及全球](assets/21-runbook-outage-index/fig-04.svg)

### 3.1 【公开事故】巴基斯坦电信子前缀劫持 YouTube（`2008-02-24`，约 `2 h`）

`2008-02-24 18:47`–`21:01 UTC`，YouTube 全球大部分流量中断约 `2 h`[[1]](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)。触发：巴基斯坦电信（`AS17557`）未授权宣告 `/24` 子前缀（`208.65.153.0/24`，`256` 个 IP）并经上游 PCCW Global（`AS3491`）传出。放大：YouTube（`AS36561`）仅宣告聚合块 `/22`（`208.65.152.0/22`），PCCW 转发该 `/24` 后两分钟内扩散至 RIS 观测到的最大范围，全球路由器按 LPM（`/24` 优于 `/22`）将流量引向 `AS17557`。恢复：YouTube 先后宣告 `/24`（`20:07 UTC`）与两个 `/25`（`20:18 UTC`）抢回流量，至 `21:01 UTC` PCCW 撤回 `AS17557` 全部前缀后恢复。对应清单：[NET-11](./11-internet-bgp-anycast.md) 第 1–3 项（起源 AS 监控、RPKI ROA 校验、eBGP `max-prefix` 熔断）。

### 3.2 【公开事故】Verizon 与 BGP 优化器路由泄露重创 Cloudflare（`2019-06-24`，近 `2 h`）

`2019-06-24 10:30 UTC` 起，Cloudflare 全球流量峰值下跌约 `15%`，近 `2 h` 后恢复（文中流量图约 `12:30 UTC` 恢复）[[8]](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)。触发：运营商 DQE Communications（`AS33154`）使用 BGP 优化器把收到的前缀拆成更细路由（例：`/20` 拆为两个 `/21`）通告给客户 Allegheny Technologies（`AS396531`），再由客户传给另一转接商 Verizon（`AS701`）。放大：违背 RFC 7908 无谷路由，且 `AS701` 缺 RPKI ROV、IRR 过滤与 `maximum-prefix` 上限，向全球广播 `/21` 压制 `/20`，导致大量流量涌入容量不足的链路。恢复：Cloudflare 电话联系 DQE 停止宣告泄露路由。对应清单：[NET-11](./11-internet-bgp-anycast.md) 第 2、3、9 项（RPKI ROA、`max-prefix` 熔断与 IRR / RFC 8212 过滤）。

### 3.3 【公开事故】Cloudflare 亚特兰大路由策略误置 `inactive` 吸干骨干网（`2020-07-17`，`27 min`）

`2020-07-17 21:12`–`21:39 UTC`，Cloudflare 全网流量跌约 `50%` 达 `27 min`，波及 `17` 个机房[[9]](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)。触发：EWR–ORD 链路故障致 ATL–IAD 拥塞期间，在亚特兰大（`ATL`）路由器上误将 `policy-statement 6-BBONE-OUT` 下 `term 6-SITE-LOCAL` 中的 `prefix-list 6-SITE-LOCAL` 设为 `inactive`，留下无前置过滤的 `local-preference 200; accept;`。放大：该策略匹配全部 BGP 路由并赋权重 `200`（高于本地算力路由 `100`），将骨干流量集中引入 `ATL` 并打满算力节点 CPU。恢复：关停 `ATL` 骨干 BGP 会话隔离故障城。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 8、10 项（Batfish 验算拦截空条件 `accept`，实机 `commit confirmed 5`）。

### 3.4 【公开事故】CenturyLink / Level(3) 错误 Flowspec 规则致骨干中断（`2020-08-30`，约 `4.5 h`）

`2020-08-30 10:04`–`14:30 UTC`，Tier-1 骨干 `AS3356` 故障约 `4.5 h`（`270 min`），Cloudflare 观测全球互联网流量跌约 `3.5%`[[10]](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)。触发：CenturyLink 状态通报确认下发了错误的 BGP Flowspec（RFC 8955）规则并阻断 BGP 通告。放大：Cloudflare 外部推测该规则可能误拦 `TCP 179` 会话，形成阻断、恢复后又重新收到规则的循环；受影响网络需绕开或摘除 `AS3356`。恢复：对等网络陆续摘除 `AS3356` 流量，约 `14:30 UTC` 清除错误规则后恢复。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 9、10 项（Flowspec 掩码下限与控制面端口禁区、`commit confirmed 5`）。

### 3.5 【公开事故】Meta 骨干断连触发权威 DNS 全局撤回与带外中断（`2021-10-04`，外部观测近 `6 h`）

`2021-10-04`（外部观测约 `15:40`–`21:28 UTC`，近 `6 h`），Meta 域名解析与 BGP 路由从公网消失[[2]](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)。触发：评估全局骨干容量的维护指令因审计工具缺陷未被拦截，断开全部骨干连接。放大：一是权威 DNS 服务器在无法连通数据中心时自动撤回 BGP 通告，导致全网解析失效；二是主网络与带外网络访问同时中断，工程师必须赶赴现场并通过严格的物理与主机安全接入流程才能排障。恢复：现场恢复骨干连通后分批引流重启服务。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 12、13 项（锁 `75%` 最小活跃 PoP 底线、建三独立带外通道）。

### 3.6 【公开事故】加拿大 Rogers 核心网 BGP 撤回致全国断网（`2022-07-08`，逾 `15 h`）

`2022-07-08 08:45 UTC` 起，加拿大运营商 Rogers（`AS812`）流量近乎归零，中断逾 `15 h`（至次日 `00:15 UTC` 后才出现部分恢复，历时逾 `17 h`）[[11]](https://blog.cloudflare.com/cloudflares-view-of-the-rogers-communications-outage-in-canada/)。观测现象：Cloudflare 于 `08:15 UTC` 后观测到 BGP 更新激增、`08:45 UTC` 出现大规模前缀撤回，随后多轮尝试重新通告均再次跌落，显示其核心网内部会话反复震荡。恢复：至 `07-09 08:40 UTC` 流量回升至前日同期的约 `76%`。对应清单：[NET-07](./07-dc-bgp-bfd.md) 第 1、6 项与 [NET-11](./11-internet-bgp-anycast.md) 第 3 项（BGP 会话状态、RIB/FIB 一致性与 `max-prefix` 熔断）。

---

## 第 4 章 · 公开网络事故库（中）：光设备闪断、控制面依赖与配置变更

第二组聚焦跨机房光互联（DCI）、云内部承载网与控制面自动化管道。这六起事故表明：物理闪断或局部丢包往往只有几十秒，真正把故障拖到数小时乃至二十多小时的，是草率的有状态切换、与业务共网的监控排障工具，以及绕过灰度的配置快通道与先检后写竞态：

![43 秒光纤闪断与同域自锁怎样拖成数小时至 24 小时事故](assets/21-runbook-outage-index/fig-05.svg)

### 4.1 【公开事故】GitHub `43 秒` 光设备闪断引出 `24 小时` 数据库切换恢复（`2018-10-21`）

`2018-10-21 22:52 UTC` 起，GitHub 持续降级 `24 h 11 min`（`1,451 min`）[[3]](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/)。触发：美东枢纽与主数据中心间 `100G` 光设备换板异常，跨区互联闪断仅 `43 s`（`43` 秒）。放大：`43 s` 越过 `Orchestrator` 阈值，自动将 MySQL 主库切往美西；异步复制下美东尚有几秒已提交写入未传至美西，`43 s` 恢复后两岸形成含冲突写入的双主脑裂。恢复：锁定内部部署工具并暂停 Webhook 与 Pages 构建，从公有云对象存储拉回 TB 级备份重建美东集群、等待复制追平再切回原拓扑，并基于捕获的 binlog 做人工数据核对。对应清单：[NET-10](./10-dci-backbone-srv6.md) 第 1 项与 [NET-12](./12-multi-dc-ha.md) 第 1、5、12 项（跨区时延基线、旧主隔离锁与回切复制追平）。

### 4.2 【公开事故】Google Cloud 维护自动化缺陷跨区停用网络控制面（`2019-06-02`，最长 `4 h 25 min`）

`2019-06-02 18:45`–`23:10 UTC`（美西夏令时 `11:45`–`16:10`），`us-central1`、`us-east1`、`us-east4` 等多区域持续拥塞 `3 h 19 min` 至 `4 h 25 min`[[12]](https://status.cloud.google.com/incident/cloud-networking/19009)。触发：单点机房维护触发自动化软件缺陷并叠加两项误配，同时下线多个物理站点的网络控制面作业及支撑设施。放大：网络按「静态失效（fail static）」撑过数分钟后撤回受影响站点间 BGP 路由致容量锐减；排障工具与业务争抢拥塞网络，且控制面全量下线后配置丢失、需跨多站点重建下发。恢复：调低低优先级流量、启用应急设施，于 `20:01 UTC` 停用维护自动化，`21:03 UTC` 开始重推配置，`22:19 UTC` 起容量回升至 `23:10 UTC` 完全恢复。对应清单：[NET-10](./10-dci-backbone-srv6.md) 第 9 项与 [NET-12](./12-multi-dc-ha.md) 第 8 项（分 DSCP 队列隔离、切流与排障控制面零自依赖）。

### 4.3 【公开事故】Slack 云网关丢包与低 CPU 反常缩容级联风暴（`2021-01-04`）

`2021-01-04` 美洲早高峰（`14:57 UTC` 观测消息发送成功率从常态 `> 99.999%` 降至 `99%`，至 `18:40 UTC` 网络全面恢复）[[13]](https://slack.engineering/slacks-outage-on-january-4th-2021/)。触发：节后流量激增下 AWS Transit Gateway（TGW）未能及时扩容，过载丢包致后端请求变慢。放大有三层：第一，Apache 线程等待慢网使 CPU 反常下跌，先误触发自动缩容销毁节点（踢断排障 SSH），随即线程利用率升高触发急扩；第二，`15:01`–`15:15 UTC` 试图扩容 `1,200` 台 Web 实例，触顶 `provision-service` 的打开文件数上限与 AWS 配额，多数新实例未能就绪；第三，监控看板与后端库跨 VPC 依赖 TGW 而失联，装机服务过载又令看板无法补建实例。恢复：停用自动缩容、修复 `provision-service`（`16:15 UTC` 恢复）并靠负载均衡恐慌模式于 `17:15 UTC` 恢复降级可用，待 AWS 人工扩容 TGW 于 `18:40 UTC` 滚完全部 AZ 恢复正常。对应清单：[NET-12](./12-multi-dc-ha.md) 第 8 项与 [NET-13](./13-edge-ddos-outages.md) 第 13 项（观测与排障面零自依赖、独立带外通道）。

### 4.4 【公开事故】Fastly 合法客户配置触发潜伏缺陷致全球大面积报错（`2021-06-08`，`49 min` 恢复 `95%`）

`2021-06-08 09:47 UTC` 起，Fastly 全球 `85%` 网络返回错误，`49 min` 内 `95%` 网络恢复正常，至 `12:35 UTC` 全面缓解（`168 min`）[[4]](https://www.fastly.com/blog/summary-of-june-8-outage)。触发：`5 月 12 日` 启动的软件部署引入了潜伏缺陷，当日一次合法的客户配置变更满足特定条件将其触发。放大：该客户配置变更迅速波及全球边缘网络，致大面积节点返回错误。恢复：`10:27 UTC`（`40 min`）定位并禁用该配置，`10:36 UTC` 开始恢复，`11:00 UTC` 多数服务恢复。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 11 项（分波次金丝雀烤机）。

### 4.5 【公开事故】AWS `us-east-1` 扩容重连风暴占满运维与内部 DNS 承载网（`2021-12-07`，约 `7 h`）

`2021-12-07 15:30`–`22:30 UTC`（美西 `7:30 AM`–`2:30 PM PST`），美东 Route 53 等控制面 API 受损约 `7 h`（网络设备于 `22:22 UTC` 即 `6 h 52 min` 全部恢复）[[5]](https://aws.amazon.com/message/12721/)。触发：主网络内某服务的自动扩容触发内部网络大量客户端异常行为，连接激增与未退避重试塞满主网络与内部网络之间的互联设备。放大：内部 DNS、实时监控与内部部署系统均位于内部网络而同步受损，运维人员失去实时监控只能依赖日志排障。恢复：先于 `17:28 UTC` 将内部 DNS 流量迁离拥塞路径，随后将头部大流量源隔离至专用网络设备、停用部分高流量服务并扩充网络容量。对应清单：[NET-12](./12-multi-dc-ha.md) 第 8 项与 [NET-13](./13-edge-ddos-outages.md) 第 13 项（切流控制面零自依赖与三独立带外通道）。

### 4.6 【公开事故】AWS `us-east-1` DynamoDB 自动化 DNS 竞态清空记录（`2025-10-20`，全事件 `14 h 32 min`）

`2025-10-20 06:48`–`21:20 UTC`，DynamoDB 端点 DNS 修复耗时 `157 min`（等缓存过期共 `172 min`），波及 EC2 启动失败约 `14 h`（总长 `14 h 32 min`）[[14]](https://aws.amazon.com/message/101925/)。触发：三可用区独立 `DNS Enactor` 出现先检后写竞态。慢节点前置校验过期后覆写旧计划，随即被另一节点代际清理删成空 DNS 记录。放大：修复后仍需等 `15 min` TTL；恢复时 EC2 管理组件（DWFM）被积压重试冲入拥塞崩溃。恢复：人工恢复 DNS 记录并在全球停用 DNS Planner 与 DNS Enactor 自动化，限流并选择性重启 DWFM 主机。对应清单：[NET-04](./04-udp-quic-dns-tls.md) 第 4 项与 [NET-13](./13-edge-ddos-outages.md) 第 12 项（DNS 负缓存 / Serve-Stale 兜底与全局活跃底线）。

---

## 第 5 章 · 公开网络事故库（下）：DDoS 协议耗尽、云原生 conntrack/MTU 故障与万卡 AI 集群网络故障

第三组聚焦协议层状态耗尽攻击、Kubernetes 容器内核丢包故障，以及 RoCEv2 无损网络与万卡 GPU 集群生产故障。在这里，放大器是 UDP 反射倍数、内核无锁哈希表竞态、绕过 K8s 灰度的 OS 镜像旁路，以及一万六千张算力卡每隔几百毫秒对齐一次的集合通信同步屏障：

![从 1.35 Tbps 反射到万卡 600 秒超时：六起协议与算力网故障对比](assets/21-runbook-outage-index/fig-06.svg)

### 5.1 【公开事故】GitHub `1.35 Tbps` Memcached UDP 反射放大攻击（`2018-02-28`，核心中断 `9 min`）

`2018-02-28 17:21`–`17:30 UTC`（`17:21`–`17:26` 不可用、`17:26`–`17:30` 间歇不可用），GitHub 遭 `1.35 Tbps` / `126.9 Mpps` 攻击，核心影响 `9 min`[[15]](https://github.blog/news-insights/company-news/ddos-incident-report/)。触发：攻击者伪造源 IP 向逾千个 ASN、数万个独立端点上公网暴露的 `Memcached`（`UDP 11211`）发起反射请求。放大：UDP 无源地址校验，单字节请求最高可放大 `51,000` 倍（最高约 `51 KB`）打满边界链路。恢复：`17:26 UTC` 经 ChatOps 撤回转接商 BGP 通告，仅经 Akamai 互联链路宣告 `AS36459`，由 Akamai 边界 ACL 阻断攻击流量。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 2、6 项（攻击层级取证与 BGP 清洗牵引）。

### 5.2 【公开事故】HTTP/2 Rapid Reset 零日流重置洪泛（`CVE-2023-44487`，`2023-08`，峰值 `398M rps`）

`2023` 年 `8` 月起，新型七层洪泛在 Cloudflare 达 `201M rps`[[16]](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/)、在 Google Cloud 达 `398M rps`[[17]](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)。触发：攻击端在单条 HTTP/2 连接内连续发 `HEADERS` 紧跟 `RST_STREAM`；其中 Cloudflare `201M rps` 峰值仅来自约 `20,000` 台机器的僵尸网络，Google `398M rps` 博文未披露僵尸网络规模。放大：代理收到重置即释放槽位，活跃流不超过 `SETTINGS_MAX_CONCURRENT_STREAMS`（实践常见 `100`），仍持续向下游派发请求并耗尽代理 CPU。恢复：对单连接的高频重置流计数限速并直接断连。对应清单：[NET-13](./13-edge-ddos-outages.md) 第 5 项与 [NET-16](./16-gateway-service-mesh.md) 第 5 项。

### 5.3 【公开事故】Kubernetes UDP DNS `conntrack` 竞态 `5 秒` 毛刺与 Overlay MTU 故障（`2018` 起）

Weaveworks 于 `2018` 年披露 K8s 容器 `5 s`（`5000 ms`）DNS 超时毛刺根因[[18]](https://github.com/weaveworks/weave/issues/3287)。触发：解析外部域名时 glibc 复用同一源 UDP 口微秒并发发 `A` 与 `AAAA` 包。放大：默认 `ndots:5` 先拼 `4` 个后缀膨胀至 `10` 个 UDP 包；多核下两包在 `PREROUTING` 无锁建项并随机 DNAT 至不同 CoreDNS 副本，后抵 `POSTROUTING` 确认的包因回复元组冲突被丢弃（累加 `insert_failed`），等待 `5000 ms` 后超时。VXLAN 漏扣 `50 B` 内层 MTU 则致大包 TLS 静默黑洞。恢复：部署 `NodeLocal DNSCache` 升 TCP 或切 Cilium eBPF Socket LB。对应清单：[NET-17](./17-netpol-ebpf-observability.md) 第 1–3 项与 [NET-08](./08-overlay-evpn-dpu.md) 第 1–3 项。

### 5.4 【公开事故】Datadog 宿主机自动安全更新清空 `5` 大区域 Cilium 路由（`2023-03-08`，`26 h 55 min`）

`2023-03-08` 起，Datadog 在 `US1/EU1/US3/US4/US5` `5` 个区域断网，历时 `26 h 55 min` 恢复[[19]](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)。触发：基础镜像遗留自动安全更新重启 `systemd-networkd`。放大：`systemd-networkd` 重启后强行删掉 Cilium 管理的容器路由；且遗留自动安全更新通道在 `06:00`–`07:00 UTC` 默认窗口绕过蓝绿与多区域灰度，令 `5` 区数万节点同时离线。恢复：禁用遗留自动更新通道、调整 `systemd-networkd` 配置使其重启不清空已有路由（工程上常用 `ManageForeignRoutes=no`），按云厂商差异重启或重建节点并恢复服务。对应清单：[NET-14](./14-container-cni.md) 第 1 项与 [NET-13](./13-edge-ddos-outages.md) 第 11 项（CNI 排障定界与分波次灰度发布）。

### 5.5 【公开事故】数据中心 RoCE 无损网络死卡 PFC 暂停风暴与环路死锁（Azure SIGCOMM `2016`）

Azure 在 SIGCOMM `2016`[[20]](https://dl.acm.org/doi/10.1145/2934872.2934908) 与 HotNets `2016`[[21]](https://dl.acm.org/doi/10.1145/3005745.3005760) 披露 RoCE 瘫痪机理。触发：设备持续发送 `quanta = 65535` 的 PFC `PAUSE` 帧，或断链重收敛产生 `1 ms` 路由微环。放大：队列级反压从 Leaf 向 Spine 逆流扩散阻断全网无辜流；`1 ms` 微环形成无损缓冲循环等待，路由恢复后硅片队列仍持续死锁。恢复：开启 PFC Watchdog，暂停达 `100–200 ms` 自动切 `drop` 模式。对应清单：[NET-19](./19-rdma-rocev2-pfc.md) 第 1–3、6 项。

### 5.6 【公开事故】万卡大模型集群硬件故障与慢节点阻塞同步屏障（Llama 3 & MegaScale `2024`）

Llama 3 `16,384` 张 H100 `54` 天内意外中断 `419` 次[[6]](https://arxiv.org/abs/2407.21783)，约 `78%` 归因于确认或疑似硬件故障；其中 Table 5 所列 `6` 项 GPU 类故障合计 `268/419` 实占 `64.0%`（论文原文 Table 5 将 `148/419` 误印为 `30.1%` 致加总写作 `58.7%`），网络交换机/线缆占 `8.4%`，网卡占 `1.7%`。MegaScale `12,288` 卡系统性拆解了大规模训练故障诊断与恢复机制[[7]](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)。触发：在大规模集群中，单张 GPU、网卡、线缆或交换机出现故障或亚健康降速即足以阻塞训练。放大：全局集合通信同步屏障下，单卡卡顿或重传挂死会令其余健康卡持续空等直至触发 NCCL 看门狗超时。恢复：MegaScale 结合监控追踪与自动故障诊断将定位压至 `< 10 min`、从检查点追回进度 `< 15 min`；工程运维中配合 PyTorch `Flight Recorder` 与成对压测快速隔离故障节点。对应清单：[NET-20](./20-gpu-fabric-sre.md) 第 1–7 项与 [NET-18](./18-ai-collective-traffic.md) 第 1–4 项。

### 5.7 正文扩充公开网络事故与工程实证索引（14 起）

除上述 18 起核心事故卡片外（其中 5.4 的 Datadog `2023-03-08` 事故亦已在 [NET-14](./14-container-cni.md) 第 4.4 节展开），全书正文 `NET-01` 至 `NET-19` 还按五层网络收录了以下 14 起经一手原文核实的公开网络事故与工程实证（与上文 18 起核心卡片合计 32 起）：

| 编号 | 时间 | 组织与事件 | 标签 | 核心根因与实测关键数据 | 正文与对应清单 |
|---|---|---|---|---|---|
| S-01 | `2015-02` | Cloudflare 内部 ECMP 上线触发 ICMP 黑洞与 PMTUD 失效 [[23]](https://blog.cloudflare.com/path-mtu-discovery-in-practice/) | `【公开事故】` | ECMP 按二元组哈希 ICMP 致 `Packet Too Big` 错路由；临时将 IPv6 MTU 降至 `1,280 B`、启用 RFC 4821（`tcp_base_mss=1024`）并开源 `pmtud` 广播 | [NET-01](./01-l2-l3-mtu.md) 第 5.1 节 / 第 10–12 项 |
| S-02 | `2019-05` | NovoCom 区域 ISP 对等环路在 RSTP 与 VLAN 隔离下仍发约 `900 Mbps` 广播风暴 [[24]](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/) | `【公开事故】` | 对端未开 STP 成环，单次 `PING` 产约 `900 Mbps` 广播；未收自身 BPDU 致 RSTP 不阻塞，逐帧查标签丢包将 CPU 推满 `100%`、丢包最高 `100%` | [NET-01](./01-l2-l3-mtu.md) 第 5.2 节 / 第 4–5 项 |
| S-03 | `2019-12` | Dropbox 边缘网络 BBRv1 超 `6%` 丢包与 BBRv2 对比评估 [[25]](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network) | `【厂商公告】` | BBRv1 忽略丢包致部分主机 `> 6%` 丢包与 RTT 不公平；东京 PoP Linux `5.3` 实测 BBRv2 丢包降至 BBRv1 的 `1/4`（仍为 CUBIC 的 `2` 倍）、在途量降至 `1/3` | [NET-03](./03-tcp-congestion.md) 第 5.3 节 / 第 10–11 项 |
| S-04 | `2017-05-19` | Let's Encrypt OCSP 双斜杠修复击穿 CDN `12 h` 缓存引发约 `80%` 失败 [[26]](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922) | `【公开事故】` | 关斜杠折叠撞上 AIA URL 末尾斜杠返回不可缓存 `400`；`12 h` 缓存于 `06:05 UTC` 集中失效回源洪泛，叠加两级 ISP 误判 DDoS 清洗至 `22:58 UTC` 恢复 | [NET-04](./04-udp-quic-dns-tls.md) 第 5.2 节 / 第 6 项 |
| S-05 | `2025-07-14` | Cloudflare `1.1.1.1` 公共 DNS 全局前缀撤回中断 `62 min` [[27]](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/) | `【公开事故】` | `06-06` 误将 `1.1.1.1` 前缀绑入未投产 DLS 拓扑，`07-14` 挂离线站点触发全局撤回；UDP/TCP/DoT 骤降 `62 min`（`21:52`–`22:54 UTC`），独立 IP 的 DoH 幸免 | [NET-04](./04-udp-quic-dns-tls.md) 第 5.2 节 / 第 2、4 项 |
| S-06 | `2019-11` | GitHub K8s 宿主机 `cAdvisor` 慢系统调用阻塞软中断致 `100 ms+` 收包停顿 [[28]](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/) | `【公开事故】` | `hping3` 抓到成组 `104.1–127.1 ms` `SYN` 停顿；`perf` 回溯 `ksoftirqd/11` 前栈确认 `cAdvisor` 读 `memcg_stat_show` 阻塞同核软中断处理 | [NET-05](./05-linux-netstack.md) 第 5.3 节 / 第 2、4 项 |
| S-07 | `2018-10-11` | Google Cloud `us-central1-c` 路由器替换回滚误删 BGP 会话致 `61%` VM 断外联 `41 min` [[29]](https://status.cloud.google.com/incident/cloud-networking/18016) | `【公开事故】` | 新旧型号不兼容的自动回滚分两批删除机房至骨干 BGP 会话（`16:13`–`16:54 PDT`），波及单物理集群 `61%` VM、`30%` Bigtable 与 `10%` Cloud SQL | [NET-06](./06-clos-topology.md) 第 5.3 节 / 第 7、9–11 项 |
| S-08 | `2022-06-21` | Cloudflare `19` 座 Clos 数据中心 Spine BGP 策略顺序误排波及 `50%` 全球 HTTP 请求 [[30]](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/) | `【公开事故】` | `AGGREGATES-OUT` 将 `SITE-LOCALS` 挪至 `REJECT-THE-REST` 后，撤回 `19` 座 MCP 机房（占全网 `4%`）本地前缀，并发手工回滚致恢复拖至 `07:42 UTC` | [NET-07](./07-dc-bgp-bfd.md) 第 5.4 节 / 第 1、6、8 项 |
| S-09 | `2023-06` | Cloudflare IPVS GUE 隧道迁移触发负头长（`tnl_hlen = -2`）致大包静默丢弃 [[31]](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/) | `【公开事故】` | 切 IPVS 原生 GUE 后 `1544 B` 封包在 `skb_udp_tunnel_segment` 静默丢包；`pwru` 与 `perf probe` 追到内层 MAC 偏移错位致 `tnl_hlen = -2` | [NET-08](./08-overlay-evpn-dpu.md) 第 5.3 节 / 第 2、5、7 项 |
| S-10 | `2023-01` | Cloudflare `AF_XDP` 叠加多队列 `veth` 触发 `veth_poll()` NAPI 竞态致载荷损坏 [[32]](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/) | `【公开事故】` | `flowtrackd` 报 `Invalid TCP packet: Truncated`；根因为 `veth_poll()` 先调 `napi_complete_done()` 再调 `xdp_do_flush()`，致双核并发读写单生产者 RX 环 | [NET-09](./09-microburst-kernel-bypass.md) 第 5.2 节 / 第 9–10 项 |
| S-11 | `2021-09-02` | AWS 东京区 Direct Connect 收敛优化协议触发潜伏缺陷中断 `6 h 12 min` [[33]](https://aws.amazon.com/message/17908/) | `【公开事故】` | `07:30`–`13:42 JST`，运行 `8` 个月的收敛协议遇罕见流量模式在同层多设备复发故障，禁用该协议后恢复；AZ 互通与 VPN 备份未受影响 | [NET-10](./10-dci-backbone-srv6.md) 第 5.4 节 / 第 1、5 项 |
| S-12 | `2024-12-11` | OpenAI 遥测变更打满 K8s API Server 与节点 DNS 缓存遮蔽中断 `4 h 22 min` [[34]](https://status.openai.com/incidents/ctrsv3lwd797) | `【公开事故】` | `15:16`–`19:38 PST`，每节点高开销 K8s API 查询压垮大型集群控制面，节点 DNS 缓存掩盖约 `20 min` 致推满全网，缓存过期后集群服务发现全面失效 | [NET-15](./15-k8s-service-ebpf.md) 第 4.4 节 / 第 1、3 项 |
| S-13 | `2026-08-17` | GitHub 美中区 Istio Sidecar 饱和触发 `4` 台 HAProxy 耗尽与重试风暴（`7 h 47 min`） [[35]](https://www.githubstatus.com/incidents/zkxwbgr0cnmx) | `【公开事故】` | `13:28`–`21:15 UTC`，扩缩策略漏监 Sidecar 并发，级联耗尽 `4` 台 HAProxy（Web/API 报错 `20%`、下载 `50%`），VS Code 重试将令牌流量放大 `10` 倍至 `70–100K RPS` | [NET-16](./16-gateway-service-mesh.md) 第 4.3 节 / 第 5–6 项 |
| S-14 | `2024-08` | Meta 万卡级 `400G` RoCEv2 路由演进与停用 DCQCN 生产实证 [[36]](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/) | `【厂商公告】` | 路径固定在碎片机柜劣化超 `30%`；QP 扩展配 E-ECMP 提速最高 `40%`；`400G` 遇固件 DCQCN 缺陷后关 DCQCN，凭深缓冲 CTSW + PFC + NCCL CTS 稳跑逾一年 | [NET-19](./19-rdma-rocev2-pfc.md) 第 4.3 节 / 第 1、6、8 项 |

---

## 第 6 章 · 十八起网络事故的五种共同放大器，以及怎样改成你团队的混沌演练题

纵览上述 18 起公开网络事故，单点硬件损坏从未独自演变为全网中断；微小异常扩大为全局故障的，始终是以下五种系统性放大器，每一种都需要确定性的机械防线截断：

![十八起网络事故收敛为五种共同放大器，每种都有机械护栏对冲](assets/21-runbook-outage-index/fig-07.svg)

### 6.1 五种共同放大器与确定性防护机制

1. **放大器①：策略与动态配置缺静态验算和金丝雀，全网秒级直推生效**（Cloudflare `2020` / Fastly `2021` / Rogers `2022` / Datadog `2023`）。对冲手段：推送前 CI 强制跑 Batfish 形式化验算[[22]](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/fogel)拦截裸 `accept` 与控制面误伤；实机强制 `commit confirmed 5`（`5 min` 失联自动回滚）；动态配置与 OS 补丁严守单 PoP 金丝雀烤机 `15 min` 及逐会话 `maximum-prefix` 上限。
2. **放大器②：单点合理的局部自愈，在全局异常时 `100%` 同步触发成级联过载**（Meta `2021` / Slack `2021` / DynamoDB `2025`）。对冲手段：边缘权威 DNS 探活脱钩核心网；全局调度器锁死 `75%` 最小活跃 PoP 底线（并发撤流请求超 `25%` 立即熔断转 `Fail-Open`）；自动缩容叠加在途请求约束；自动化 DNS 写入加原子版本锁。
3. **放大器③：带外管理网、内部 DNS、监控看板与业务承载网同域自锁**（Meta `2021` / AWS `2021` / Google `2019`）。对冲手段：建设独立 OOB ASN + 异网宽带 + `4G/5G/LEO` 串口网，预置不依赖内部 DNS 与中心 SSO 的离线密钥及离线门禁白名单。
4. **放大器④：伪异路由专线咽喉同沟（SRLG），或几十秒闪断触发不可逆有状态切换**（GitHub `2018` `43 s` 闪断 / 跨城双线同沟双断）。对冲手段：双专线 `.kmz` 审计确保南北双出局井异向且桥隧咽喉间距 `> 500 m`；无状态流量靠 BFD `< 500 ms` 快切，跨地域异步主库严禁短抖动无共识自动切主。
5. **放大器⑤：无损反压或万卡同步屏障让单点慢硬件拖垮整群**（Azure `2016` / Llama 3 & MegaScale `2024`）。对冲手段：交换机全口开 `100–200 ms` PFC Watchdog 切 `drop` 与闪断 `errdisable`；万卡常驻飞行记录仪配合自动故障诊断与检查点快速续训（参考 MegaScale 诊断 `< 10 min`、恢复 `< 15 min`）。

### 6.2 把公开事故改成团队季度混沌演练题的五步流程

每季度从 `18` 起事故挑 `1` 种放大器，按以下五步流程在灰度单元做实网故障注入验收（混沌工程通用原则见 [SRE-RunBook 第 16 篇](https://zyaochen.github.io/sre-runbook/16-chaos-drills/)）：

![把公开网络事故改成团队混沌演练题的五步闭环](assets/21-runbook-outage-index/fig-08.svg)

```bash
# 演练样板（放大器②+③）：断单灰度 PoP 核心回源与内部 DNS，验证 OOB 存活且全局撤流不超 25%
ssh oob-pop03.oob-net.example "configure; load merge /tmp/drill_cut.conf; commit confirmed 5"
# 拔掉企业 VPN 模拟内部 DNS/SSO 蒸发，用离线密钥经 5G 独立带外网直连串口验活：
ssh -i ~/.ssh/breakglass_ed25519 -o IdentitiesOnly=yes netops@198.51.100.250
# 验收红线：30 s 内登进串口；模拟全网探活告警时全局调度器触发 75% 最小活跃底线拦截 WITHDRAW
```

### 6.3 按爆炸半径与发生频率四象限排定演练优先级

按爆炸半径（单机/单链 vs 全网/万卡）与发生频率（年际低频 vs 日/周际高频）排定团队投入优先级：

![按爆炸半径与发生频率四象限排定季度网络演练优先级](assets/21-runbook-outage-index/fig-09.svg)

- **象限 I（高频 + 大半径，月度实网演练）**：万卡集群硬件与链路闪断慢卡（实测自动诊断与隔离自愈，对标 MegaScale 诊断 `< 10 min` / 恢复 `< 15 min`）、死卡 PFC 风暴（实测 `100–200 ms` 看门狗切 `drop`）、动态配置推送（强制 `15 min` 金丝雀）。
- **象限 II（低频 + 大半径，CI 硬门禁 + 半年带外盲测）**：BGP 裸 `accept` 与删过滤器、DNS 全局撤回（锁 `75%` 底线）、内部网自锁。这类场景严禁主网盲注，须靠 Batfish 单元测试拦截，并每半年拔掉内部 DNS 实测 OOB 串口。
- **象限 III（低频 + 小半径，交付准入一次性拦截）**：双专线 `.kmz` 同沟审计（间距 `> 500 m`）、VXLAN 巨帧与 MSS 核验、AI 节点 `PCIe Gen5 x16` 与 `PIX` 验收。
- **象限 IV（高频 + 小半径，首条命令自动化预采）**：K8s UDP `conntrack` `5000 ms` 毛刺、浅缓冲 ToR 微突发（`5 s` 查 `tx_discards`）、单机软中断与连接泄漏。直接将第 2 章首条命令嵌入告警卡片即可提速定界。

---

## 第 7 章 · Runbook：用好全书排障清单与建设网络故障演练库的自检清单

本清单共 12 项（与正文 `20` 份清单 `243` 项及 [NET-22](./22-network-arithmetic.md) 清单 `12` 项合计为全书 `22` 份、`267` 项）。每季度末逐项核验：

- [ ] **1. 告警通知首屏绑定对应清单与第 1 条命令**：核查 Alertmanager 模板。判据：网络连通、丢包、5xx、BGP 震荡与 NCCL 超时告警 `100%` 附带对应 `NET-XX` 链接与首条命令输出，值班员 `< 60 s` 完成首轮定界。
- [ ] **2. 清单命令与现网接口、NOS 方言及阈值本地化对齐**：抽查任意 `3` 份高频在用清单。判据：占位符已替换为真实接口与 SONiC/JUNOS/EOS 命令，可直接粘贴执行，量化判据覆盖率保持 `100%`。
- [ ] **3. 交付准入清单接入转产审批流**：审查机房、专线与智算节点上线工单。判据：新 Clos 机房必附 [NET-06](./06-clos-topology.md) 签字，新专线必附 [NET-10](./10-dci-backbone-srv6.md) `.kmz` 异沟记录，新 GPU 池必附 [NET-18](./18-ai-collective-traffic.md) `NV18 + PIX` 与 `nccl-tests` 达标报告。
- [ ] **4. 季度运行 `arith.py` 校准现网容量红线**：联合 [NET-22](./22-network-arithmetic.md) 复核水位。判据：`3-AZ` 常态峰值利用率 `≤ 53.3%`，宿主机 `nf_conntrack` 使用率 `< 75%` 且 `insert_failed = 0`，RoCEv2 `XOFF Headroom` 大于实测最大纤长需求。
- [ ] **5. 路由、Flowspec、网关配置与 OS 补丁全走静态验算与分批灰度**：审计全部变更管道。判据：路由与 Flowspec `100%` 过 Batfish 断言零裸 `accept` 与零 `TCP 179` 误伤；宿主机镜像禁自动更新且设 `ManageForeignRoutes=no`；动态配置单 PoP 金丝雀烤机 `≥ 15 min`。
- [ ] **6. 实机变更超时自动回滚与 BGP 会话前缀上限保护**：抽查变更记录与边界配置。判据：实机下发 `100%` 使用 `commit confirmed 5`（`5 min` 自动回退）；eBGP 全开 RFC 8212、RPKI ROV（ROA `maxLength` 锁死）与 `maximum-prefix` 熔断。
- [ ] **7. 自动撤流、DNS 写入与自动缩容锁定全局最小存活底线**：核查控制器逻辑。判据：边缘 DNS 探活脱钩核心网；全局调度硬锁 `75%` 最小活跃 PoP 底线（撤流超 `25%` 熔断转 `Fail-Open`）；DNS 自动化加原子锁；缩容绑定在途请求约束。
- [ ] **8. 半年一次断内部 DNS 盲测独立带外网（True OOB）与离线门禁**：执行断主网演练。判据：断开主骨干与内部 DNS 后，工程师 `3 min` 内经独立 OOB ASN（异网宽带 + `4G/5G/LEO`）与离线密钥登进核心串口，看板独立可用且门禁支持离线开启。
- [ ] **9. 双专线 `.kmz` 同沟审计与异步存储切主防抖**：核查专线档案与高可用配置。判据：主备光缆南北异井引出且桥隧咽喉间距 `> 500 m`（零 `0 m` 同沟）；跨地域异步主库禁 `< 60 s` 短闪断无共识自动切主。
- [ ] **10. 智算集群 PFC 看门狗、FEC 失锁预警与慢卡自动隔离**：核查交换机与训练平台。判据：全口开 `100–200 ms` PFC Watchdog 切 `drop` 及 `60 s` 闪断 `≥ 3` 次 `errdisable`；`Pre-FEC BER > 1e-5` 提前换模块（防越 `2.4e-4`）；默认开启 `Flight Recorder`，慢卡自动诊断与检查点续训耗时稳定在设定 SLO 内（参考 MegaScale 实测诊断 `< 10 min`、恢复 `< 15 min`）。
- [ ] **11. 每季度从 18 起案例库抽 1 道放大器题做实网混沌演练**：查阅季度演练报告。判据：具备事前可证伪假设、`5 min` 熔断回退与秒表记录，实测机房 BFD 收敛 `< 500 ms`、跨区切流符合 RTO。
- [ ] **12. 新发内外部网络大事故 7 个工作日内归档并回填清单**：核查复盘库。判据：按「时间、触发、放大器、恢复口径、对应 `NET-XX` 清单」建卡，新失效路径已补入对应清单检查项或 CI 门禁。

---

## 延伸阅读

- [NET-00｜索引｜SRE-Network：地图、篇目与阅读路径](./README.md)：五层架构与阅读路线。
- [NET-10](./10-dci-backbone-srv6.md)、[NET-11](./11-internet-bgp-anycast.md)、[NET-13](./13-edge-ddos-outages.md)：专线同沟审计、RPKI 无谷防线与高危路由变更四道门禁。
- [NET-17](./17-netpol-ebpf-observability.md)、[NET-20](./20-gpu-fabric-sre.md)、[NET-22](./22-network-arithmetic.md)：K8s `conntrack` 竞态、万卡慢卡定位与隔离，以及 `arith.py` 算术速查。
- [SRE-RunBook 第 16 篇](https://zyaochen.github.io/sre-runbook/16-chaos-drills/) 与 [第 23 篇](https://zyaochen.github.io/sre-runbook/23-ai-infra-reliability/)：混沌工程组织方法与 AI 算力集群 ETTR 度量。

## 参考文献

[1] RIPE NCC. YouTube Hijacking: A RIPE NCC RIS Case Study (2008) [https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/](https://www.ripe.net/publications/news/youtube-hijacking-a-ripe-ncc-ris-case-study/)

[2] Santosh Janardhan. More Details About the October 4 Outage. Meta Engineering Blog (2021) [https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

[3] Jason Warner. October 21 Post-Incident Analysis. The GitHub Blog (2018) [https://github.blog/news-insights/company-news/oct21-post-incident-analysis/](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/)
[4] Nick Rockwell. Summary of June 8 Outage. Fastly Blog (2021) [https://www.fastly.com/blog/summary-of-june-8-outage](https://www.fastly.com/blog/summary-of-june-8-outage)

[5] Amazon Web Services. Summary of the AWS Service Event in the Northern Virginia (US-EAST-1) Region (2021) [https://aws.amazon.com/message/12721/](https://aws.amazon.com/message/12721/)

[6] Abhimanyu Dubey et al. (Meta AI). The Llama 3 Herd of Models (arXiv:2407.21783, 2024) [https://arxiv.org/abs/2407.21783](https://arxiv.org/abs/2407.21783)

[7] Ziheng Jiang, Haibin Lin, Yinmin Zhong, Qi Huang, Yangrui Chen, Zhi Zhang, Yanghua Peng, Xiang Li, et al. MegaScale: Scaling Large Language Model Training to More Than 10,000 GPUs (USENIX NSDI, 2024) [https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng](https://www.usenix.org/conference/nsdi24/presentation/jiang-ziheng)
[8] Tom Strickx. How Verizon and a BGP Optimizer Knocked Large Parts of the Internet Offline Today. Cloudflare Blog (2019) [https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/](https://blog.cloudflare.com/how-verizon-and-a-bgp-optimizer-knocked-large-parts-of-the-internet-offline-today/)

[9] John Graham-Cumming. Cloudflare Outage on July 17, 2020. Cloudflare Blog (2020) [https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/](https://blog.cloudflare.com/cloudflare-outage-on-july-17-2020/)

[10] Matthew Prince. August 30th 2020: Analysis of CenturyLink/Level(3) outage. Cloudflare Blog (2020) [https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/](https://blog.cloudflare.com/analysis-of-todays-centurylink-level-3-outage/)

[11] João Tomé, Tom Strickx & Mingwei Zhang. Cloudflare's View of the Rogers Communications Outage in Canada. Cloudflare Blog (2022) [https://blog.cloudflare.com/cloudflares-view-of-the-rogers-communications-outage-in-canada/](https://blog.cloudflare.com/cloudflares-view-of-the-rogers-communications-outage-in-canada/)

[12] Google Cloud. Incident Summary: Networking Issues in Eastern USA (Incident #19009) (2019) [https://status.cloud.google.com/incident/cloud-networking/19009](https://status.cloud.google.com/incident/cloud-networking/19009)

[13] Laura Nolan. Slack's Outage on January 4th 2021. Slack Engineering (2021) [https://slack.engineering/slacks-outage-on-january-4th-2021/](https://slack.engineering/slacks-outage-on-january-4th-2021/)

[14] Amazon Web Services. Summary of the Amazon DynamoDB Service Disruption in the Northern Virginia (US-EAST-1) Region (2025) [https://aws.amazon.com/message/101925/](https://aws.amazon.com/message/101925/)

[15] Sam Kottler. February 28th DDoS Incident Report. The GitHub Blog (2018) [https://github.blog/news-insights/company-news/ddos-incident-report/](https://github.blog/news-insights/company-news/ddos-incident-report/)

[16] Lucas Pardue & Julien Desgats. HTTP/2 Rapid Reset: deconstructing the record-breaking attack. Cloudflare Blog (2023) [https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/](https://blog.cloudflare.com/technical-breakdown-http2-rapid-reset-ddos-attack/)

[17] Juho Snellman & Daniele Iamartino. How it works: The novel HTTP/2 ‘Rapid Reset’ DDoS attack. Google Cloud Blog (2023) [https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack](https://cloud.google.com/blog/products/identity-security/how-it-works-the-novel-http2-rapid-reset-ddos-attack)

[18] Martynas Pumputis. DNS lookup timeouts due to races in conntrack. weaveworks/weave#3287 (2018) [https://github.com/weaveworks/weave/issues/3287](https://github.com/weaveworks/weave/issues/3287)

[19] Alexis Lê-Quôc. 2023-03-08 Incident: Infrastructure connectivity issue affecting multiple regions. Datadog Blog (2023) [https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/)

[20] Chuanxiong Guo, Haitao Wu, Zhong Deng, Gaurav Soni, Jianxi Ye, Jitu Padhye & Marina Lipshteyn. RDMA over Commodity Ethernet at Scale (ACM SIGCOMM, 2016) [https://dl.acm.org/doi/10.1145/2934872.2934908](https://dl.acm.org/doi/10.1145/2934872.2934908)

[21] Shuihai Hu, Yibo Zhu, Peng Cheng, Chuanxiong Guo, Kun Tan, Jitendra Padhye & Kai Chen. Deadlocks in Datacenter Networks: Why Do They Form, and How to Avoid Them (ACM HotNets, 2016) [https://dl.acm.org/doi/10.1145/3005745.3005760](https://dl.acm.org/doi/10.1145/3005745.3005760)

[22] Ari Fogel, Stanley Fung, Luis Pedrosa, Meg Walraed-Sullivan, Ramesh Govindan, Ratul Mahajan & Todd Millstein. A General Approach to Network Configuration Analysis (USENIX NSDI, 2015) [https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/fogel](https://www.usenix.org/conference/nsdi15/technical-sessions/presentation/fogel)

[23] Marek Majkowski. Path MTU discovery in practice. Cloudflare Blog (2015) [https://blog.cloudflare.com/path-mtu-discovery-in-practice/](https://blog.cloudflare.com/path-mtu-discovery-in-practice/)

[24] Nafeez Islam (NovoCom Limited). Broadcast storms in service provider networks. APNIC Blog (2019) [https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/](https://blog.apnic.net/2019/05/28/broadcast-storms-in-service-provider-networks/)

[25] Alexey Ivanov. Evaluating BBRv2 on the Dropbox Edge Network. Dropbox Tech Blog (2019) [https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network)

[26] Josh Aas (Let's Encrypt). May 19, 2017: OCSP and Issuance Outage Postmortem. Let's Encrypt Community Support (2017) [https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922](https://community.letsencrypt.org/t/may-19-2017-ocsp-and-issuance-outage-postmortem/34922)

[27] Ash Pallarito & Joe Abley. Cloudflare 1.1.1.1 Incident on July 14, 2025. Cloudflare Blog (2025) [https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/](https://blog.cloudflare.com/cloudflare-1-1-1-1-incident-on-july-14-2025/)

[28] Theo Julienne. Debugging network stalls on Kubernetes. The GitHub Blog (2019) [https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/](https://github.blog/2019-11-21-debugging-network-stalls-on-kubernetes/)

[29] Google Cloud. Google Cloud Networking Incident #18016: Networking issues in us-central1-c impacting multiple GCP products (2018) [https://status.cloud.google.com/incident/cloud-networking/18016](https://status.cloud.google.com/incident/cloud-networking/18016)

[30] Tom Strickx & Jeremy Hartman. Cloudflare outage on June 21, 2022. Cloudflare Blog (2022) [https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/](https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/)

[31] Terin Stock. Lost in transit: debugging dropped packets from negative header lengths. Cloudflare Blog (2023) [https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/](https://blog.cloudflare.com/lost-in-transit-debugging-dropped-packets-from-negative-header-lengths/)

[32] Bastien Dhiver & Shawn Bohrer. A debugging story: corrupt packets in AF_XDP; a kernel bug or user error? Cloudflare Blog (2023) [https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/](https://blog.cloudflare.com/a-debugging-story-corrupt-packets-in-af_xdp-kernel-bug-or-user-error/)

[33] Amazon Web Services. Summary of AWS Direct Connect Event in the Tokyo (AP-NORTHEAST-1) Region (2021) [https://aws.amazon.com/message/17908/](https://aws.amazon.com/message/17908/)

[34] OpenAI. Incident Report: API, ChatGPT & Sora Facing Issues (December 11, 2024) [https://status.openai.com/incidents/ctrsv3lwd797](https://status.openai.com/incidents/ctrsv3lwd797)

[35] GitHub Status. Incident Report for GitHub.com (August 17, 2026) [https://www.githubstatus.com/incidents/zkxwbgr0cnmx](https://www.githubstatus.com/incidents/zkxwbgr0cnmx)

[36] Adi Gangidi & James Hongyi Zeng. RoCE networks for distributed AI training at scale. Engineering at Meta (2024) [https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/](https://engineering.fb.com/2024/08/05/data-center-engineering/roce-network-distributed-ai-training-at-scale/)

---

上一篇：[NET-20｜AI 基础设施｜万卡集群网络演进与运维：包喷洒、UEC、PD 分离 KV 网络、光模块闪断与慢节点定位](./20-gpu-fabric-sre.md) · [目录](./README.md) · 下一篇：[NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)


