# NET-03｜基础｜TCP 传输与拥塞控制：握手挥手、BDP、重传、CUBIC 与 BBR

> 一条 TCP 连接的端到端吞吐与尾延迟，由握手退避、收发滑动窗口与丢包拥塞控制三道机制共同决定。缺省 6 次 SYN 重传会把阻塞建连拖长至 127 s；在 50 ms 跨地域 10 Gbps 专线上，漏开窗口缩放会把单流限制在 10.49 Mbps；同机房微突发丢失尾包会触发 200 ms 的 `TCP_RTO_MIN` 停顿，广域链路仅 0.1% 的随机丢包也会把传统丢包驱动算法的单流吞吐压至 7.39 Mbps。
>
> 本篇按连接生命周期拆解握手与挥手状态机、带宽时延积（BDP）与窗口缩放、SACK 与 RACK-TLP 重传、Nagle 与延迟确认交互、CUBIC 与 BBR 拥塞控制，以及 `ss -ti` 字段定界方法，不展开网卡驱动软中断与交换机片上缓冲硬件实现。文中公开数据核对于 2026 年 12 月。

## 核心结论

- **建连超时不能交给内核缺省的 `tcp_syn_retries=6` 兜底**。按 RFC 6298 初始重传超时（RTO）1 s 与指数退避规则 [[2]](https://datatracker.ietf.org/doc/html/rfc6298)，Linux 6.5 之前默认 6 次 SYN 指数重传累计耗时 127 s；Linux 6.5 起叠加默认 4 次 1 s 线性重试 `tcp_syn_linear_timeouts=4`，最终超时增至 131 s [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。业务客户端应显式设置 1–2 s 连接超时，否则单台下游不可达即可在数十秒内占满上游工作线程池。
- **`TIME_WAIT` 是协议设计的连接保护状态，`CLOSE_WAIT` 持续堆积则指向本端进程未关闭套接字**。主动关闭方驻留 `TIME_WAIT` 用于防旧包串入新五元组并兜底末次 ACK，RFC 9293 定义为 `2 MSL`（4 分钟），Linux 硬编码为 `60 s` [[1]](https://datatracker.ietf.org/doc/html/rfc9293)。高并发出向客户端开启 `tcp_tw_reuse=1`（配合时间戳）即可复用；被动关闭方停在 `CLOSE_WAIT` 代表应用读到 `0 B`（EOF）后漏调 `close()`，调整 `sysctl` 无法回收。
- **跨地域长肥管道（LFN）跑不满带宽，常见根因是有效接收窗口 `rwnd` 小于 BDP**。10 Gbps × 50 ms RTT 专线的带宽时延积为 $`62,500,000\text{ B}`$（`59.60 MiB`）。若中间防火墙剥离 SYN 包的窗口缩放选项，16 位原版窗口上限 `65,535 B` 会把单流限制在 `10.49 Mbps` [[7]](https://datatracker.ietf.org/doc/html/rfc7323)。即便窗口缩放正常，Linux 默认 `6 MiB` 接收缓冲上限扣除内核元数据后有效窗仅 `3 MiB`，单流上限也只有 `503.32 Mbps`。
- **同机房 RPC 的 40 ms 与 200 ms 尾延迟尖刺，分别来自「Nagle 撞延迟确认」与「尾包丢失退化 RTO」**。写-写-读小包模式未开 `TCP_NODELAY` 会触发 `ato:40` 的 40 ms 互相等待 [[11]](https://datatracker.ietf.org/doc/html/rfc896) [[13]](https://www.stuartcheshire.org/papers/NagleDelayedAck/)。突发响应末尾丢包凑不齐 3 个重复 ACK（dupACK）时，若无 RACK-TLP（RFC 8985）在约 2 RTT 发出尾丢包探测包，连接只能等待 `200 ms` 的 `TCP_RTO_MIN` [[10]](https://datatracker.ietf.org/doc/html/rfc8985)。
- **广域有损链路选 `BBR + fq`，机房浅缓冲东西向网络选 `DCTCP + ECN`**。按 Mathis 宏观公式，RTT 为 50 ms 且随机丢包率仅 `0.1%` 时，传统丢包驱动算法的单流上限跌至 `7.39 Mbps` [[14]](https://dl.acm.org/doi/10.1145/263932.264023)。BBR 通过测量瓶颈带宽 `BtlBw` 与最小传播往返时延 `RTprop`，并配合 `sch_fq` 步调发包（Pacing），可在有损长肥链路上贴近物理容量运行 [[17]](https://queue.acm.org/detail.cfm?id=3022184)。

本文按四个网络运维维度展开传输层分析。连通与寻址核查五元组握手、半连接/全连接队列与挥手状态迁移；容量与排队算清初始拥塞窗口（首窗 10 段共 `14,600 B`）、BDP、滑动窗口 `min(cwnd, rwnd)` 与队列水位；故障域与收敛拆解超时退避积压、尾包恢复与 HTTP/2 单流丢 1 包阻塞全流的队头阻塞范围；可观测与防护用 `ss -ti`、`nstat` 与内核参数将传输瓶颈定界到具体一侧。

![单流吞吐被发送窗、接收窗与丢包恢复的最短板锁死](assets/03-tcp-congestion/fig-01.svg)

| 章节 | 回答的线上问题 | 关键标准与内核机制 | 首选观测命令 |
|---|---|---|---|
| 第 1 章 · 握手与挥手状态机 | 为何下游黑洞会卡死线程 127 s？`TIME_WAIT` 与 `CLOSE_WAIT` 怎么区分处置？ | RFC 9293 / 6298、`tcp_syn_retries`、`tcp_tw_reuse` | `ss -s`、`nstat -az`、`ss -tp` |
| 第 2 章 · BDP 与滑动窗口 | 10 Gbps 跨城专线为何单流只跑 10.49 Mbps 或 503.32 Mbps？ | RFC 7323 `wscale`、`tcp_rmem`、`tcp_adv_win_scale` | `ss -ti`、`sysctl`、`arith.py bdp` |
| 第 3 章 · 丢包重传与延迟陷阱 | 同机房 P99 为何跳出 200 ms 与 40 ms 尖刺？SACK 与 TLP 怎么救场？ | RFC 2018 / 8985、`tcp_recovery`、`TCP_NODELAY` | `ss -ti`、`tcpdump -S`、`nstat` |
| 第 4 章 · 拥塞控制演进 | 0.1% 随机丢包为何压垮 CUBIC？BBR 为何必须配 `fq` Pacing？ | Mathis 公式、RFC 9438 CUBIC、BBR、RFC 8257 DCTCP | `tc -s qdisc`、`ss -ti` |
| 第 5–6 章 · 队头阻塞与 Runbook | HTTP/2 为何高丢包反不如预期？如何用 `ss -ti` 三步定位根因？ | RFC 9113 / 9000、`ofo_queue`、12 项排障清单 | `ss -tinp`、`nstat -z` |

## 第 1 章 · 握手退避与挥手状态机决定了连接生命周期边界

排障传输层异常的第一步，是看清五元组连接在内核状态机（RFC 9293）里卡在哪一格 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)：建连阶段的丢包与队列溢出会直接放大为秒级至百秒级调用阻塞，而断连阶段的状态堆积则直接暴露端口耗尽或文件描述符泄漏。

### 1.1 三次握手、双队列溢出与首窗 `initcwnd=10`

客户端调用 `connect()` 时，内核完成源端口挑选与路由查找（见 [NET-02](./02-ip-routing-ecmp.md)），发出携带初始序列号 $`\text{ISN}_c`$、最大分段大小（MSS）、窗口缩放因子（`WSopt`）、时间戳（`TSopt`）与选择性确认允许标志（`SACK-Permitted`）的 `SYN` 段，连接进入 `SYN_SENT` [[1]](https://datatracker.ietf.org/doc/html/rfc9293)。所有协商选项（尤其 MSS 与窗口缩放移位数）只能在双向 `SYN` 包中交换一次；一旦握手完成或被中间设备篡改，连接存续期内无法补救 [[7]](https://datatracker.ietf.org/doc/html/rfc7323)。

服务端监听套接字（`LISTEN`）维护两级内核队列 [[5]](https://datatracker.ietf.org/doc/html/rfc4987) [[21]](https://man7.org/linux/man-pages/man7/tcp.7.html)（队列与软中断细节见 [NET-05](./05-linux-netstack.md)）：

1. **半连接队列（SYN Queue）**：收到 `SYN` 后创建轻量级 `request_sock`，回传 `SYN+ACK` 并置为 `SYN_RECV`，容量受 `net.ipv4.tcp_max_syn_backlog` 与监听 `backlog` 约束。遭遇突发建连洪峰或 SYN Flood 且开启 `net.ipv4.tcp_syncookies=1`（默认开启）时，队列满后内核将 MSS 等参数编码进 32 位序列号哈希并免状态回包（边界清洗见 [NET-13](./13-edge-ddos-outages.md)）。
2. **全连接队列（Accept Queue）**：收到客户端第三步 `ACK` 后，内核创建完整 `sock` 结构移入全连接队列，等待用户态进程调用 `accept()` 取走。队列上限为 `min(backlog, net.core.somaxconn)`，Linux 5.4 起默认 `somaxconn=4096`，旧内核常为 `128` [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。

线上隐蔽性较高的故障是用户态进程 GC 停顿或工作线程饥饿导致全连接队列打满。默认 `net.ipv4.tcp_abort_on_overflow=0` 下，内核直接静默丢弃客户端发来的第三步 `ACK`，并累加 `TcpExtListenOverflows` 与 `TcpExtListenDrops`。此时客户端自认已进入 `ESTABLISHED` 并发送 HTTP 请求，服务端却停在 `SYN_RECV` 重传 `SYN+ACK`，首包延迟随即跳升 1 s 以上：

```bash
$ ss -lnt 'sport = :8080'
State    Recv-Q   Send-Q   Local Address:Port   Peer Address:Port
LISTEN   4097     4096     0.0.0.0:8080         0.0.0.0:*
$ nstat -az | grep -E 'TcpExtListenOverflows|TcpExtListenDrops|TcpExtSyncookiesSent'
TcpExtSyncookiesSent            0                  0.0
TcpExtListenOverflows           1842               0.0
TcpExtListenDrops               1842               0.0
```

注意 `ss -lnt` 在 `LISTEN` 状态下的字段语义与 `ESTABLISHED` 不同：`Send-Q` 显示全连接队列最大容量（`4096`），`Recv-Q` 显示当前积压未 `accept()` 的连接数。这里 `4097` 表示队列已溢出，因为内核判满条件为 `sk_ack_backlog > sk_max_ack_backlog`，实测上限常比配置值多 1。

握手刚完成进入第 1 个数据传输 RTT 时，发送端尚未测得路径容量，发包上限由初始拥塞窗口（`initcwnd`）决定。Linux 自 2.6.39 起采纳 RFC 6928，将默认 `initcwnd` 从早期的 2–4 段提升至 10 段 [[4]](https://datatracker.ietf.org/doc/html/rfc6928)。以标准以太网 IPv4 `MSS = 1460 B` 计算（可用 `python3 tools/arith.py initcwnd 10 1460` 复算，见 [NET-22](./22-network-arithmetic.md)），首窗无需等待对端 ACK 即可一次发出 10 段共 `14,600 B`（`14.3 KiB`）载荷，通常能在单个 RTT 内装下常规 API JSON 响应与首屏 HTML。若需进一步省掉握手本身的 1 个 RTT，RFC 7413 定义了 TCP Fast Open（TFO，`net.ipv4.tcp_fastopen=3`），允许在重连 `SYN` 中携带 Cookie 与幂等数据，但公网中间设备丢弃未知 TCP 选项的比例仍然较高 [[6]](https://datatracker.ietf.org/doc/html/rfc7413)。

### 1.2 缺省 6 次 SYN 指数退避：把单节点宕机放大为 127 秒线程积压

当目标主机掉电、安全组采用 `DROP` 静默丢包，或路由黑洞拦截 `SYN` 包时，客户端收不到 `SYN+ACK` 也收不到 `RST`。RFC 6298 规定未采样 RTT 前的初始 RTO 为 1 秒，每次超时重传后等待窗口翻倍 [[2]](https://datatracker.ietf.org/doc/html/rfc6298)。Linux 内核默认 `net.ipv4.tcp_syn_retries = 6` [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。在 Linux 6.5 之前（或将 `tcp_syn_linear_timeouts` 设为 `0`）的纯指数退避下，首次发出 `SYN`（`t = 0 s`）后最多重传 6 次。Linux 6.5 起默认新增 `tcp_syn_linear_timeouts = 4`，会在指数退避前先做 4 次 1 s 线性重传，使末次重传延至 `67 s`、最终超时延至 `131 s`：

- **前 4 次发包**（初始包 + 重传 #1..#3）：分别在 `0 s`、`1 s`、`3 s`、`7 s` 发出，对应等待窗口 `1 s`、`2 s`、`4 s`、`8 s`，到 `t = 15 s` 结束；
- **第 4–5 次重传**：在 `15 s` 发出重传 `#4` 等 `16 s` 至 `31 s`，在 `31 s` 发出重传 `#5` 等 `32 s` 至 `63 s`；
- **第 6 次重传**：在 `63 s` 发出重传 `#6`，再等待末轮 `64 s`，直到 `t = 127 s`（$`1 + 2 + 4 + 8 + 16 + 32 + 64 = 127\text{ s}`$）内核才向应用层返回 `ETIMEDOUT`。

![缺省 6 次 SYN 指数退避会让调用线程阻塞 127 秒](assets/03-tcp-congestion/fig-02.svg)

在同步阻塞调用模型或固定大小连接池中，127 秒与 2 秒止损相差逾 60 倍。假设上游服务每秒仅有 10 个请求路由到一台掉电下游节点，若业务代码未显式配置连接超时（如 Go `net.Dialer{Timeout: 2 * time.Second}` 或 `curl --connect-timeout 2`），127 秒内就会积压 $`10 \times 127 = 1,270`$ 个阻塞线程，进而拖垮调用方进程。线上防护应双管齐下：客户端 SDK 强制配置 `1–2 s` 建连超时，同时把机房节点 `net.ipv4.tcp_syn_retries`（Linux 6.5+ 同步收紧 `tcp_syn_linear_timeouts`）与服务端 `net.ipv4.tcp_synack_retries` 收敛至 `2` 或 `3` [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。在纯指数退避下，`3` 次重试耗时 `1 + 2 + 4 + 8 = 15 s`，`2` 次耗时 `7 s`；`tcp_syn_linear_timeouts` 不影响被动侧 `SYN+ACK`。

### 1.3 四次挥手：`TIME_WAIT` 保护机制与 `CLOSE_WAIT` 句柄泄漏定界

TCP 是全双工字节流，两个方向的关闭彼此独立，完整挥手需要四步报文交互 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)：

1. **主动关连接方**调用 `close()`（或 `shutdown(SHUT_WR)`），发出 `FIN`，从 `ESTABLISHED` 迁入 `FIN_WAIT_1`；
2. **被动关连接方**收到 `FIN`，内核协议栈立即自动回传 `ACK` 并迁入 `CLOSE_WAIT`，同时在应用层 `read()` 返回 `0 B`（EOF）；主动方收到该 `ACK` 后迁入 `FIN_WAIT_2`；
3. 被动方应用程序处理完剩余收尾逻辑、显式调用 `close()` 后，内核才发出反向 `FIN`，状态从 `CLOSE_WAIT` 迁入 `LAST_ACK`；
4. 主动方收到反向 `FIN`，回传末次 `ACK` 并进入 `TIME_WAIT`；被动方收到末次 `ACK` 后立即销毁控制块回到 `CLOSED`。

![TIME_WAIT 属正常护栏，CLOSE_WAIT 堆积必是进程漏关句柄](assets/03-tcp-congestion/fig-03.svg)

线上遇到数万非 `ESTABLISHED` 连接堆积时，按状态所处一端即可快速定界责任方：

- **`TIME_WAIT`（主动关连接方，Linux 硬编码 `TCP_TIMEWAIT_LEN = 60 s`）**：承担两项职责 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)。一是防止上一段连接的延迟旧包串入相同五元组的新连接；二是当末次 `ACK` 途中丢失、被动方重传 `FIN` 时，主动方仍可补发 `ACK`，避免回发 `RST` 让被动方误报传输异常。服务端主动断开短连接产生的数万条 `TIME_WAIT` 每条仅占约 `256 B` 专用 `inet_timewait_sock`，内存开销极低。实际风险出在反向代理或压测机作为出向客户端连同一后端 `IP:Port` 时耗尽 `ip_local_port_range` 临时端口。正确解法是启用 HTTP Keep-Alive 或连接池，并在两端同开 `net.ipv4.tcp_timestamps=1` 的前提下设置 `net.ipv4.tcp_tw_reuse=1` [[3]](https://docs.kernel.org/networking/ip-sysctl.html) [[7]](https://datatracker.ietf.org/doc/html/rfc7323)。Linux 4.12 已移除在 NAT 下会静默丢弃 SYN 的 `tcp_tw_recycle`，不应再沿用旧配置模板中的该项。
- **`CLOSE_WAIT`（被动关连接方，驻留时长无上限）**：进入 `CLOSE_WAIT` 说明网络层面的 `FIN` 已送达且内核已回 `ACK`。持续堆积通常源于用户态进程读到 EOF（`0 B`）后在异常分支漏调 `close()`，或业务线程阻塞、死锁未能执行关闭逻辑；仅在协议允许的半关闭场景下，本端未发完数据时才会合法停留在该状态。每条 `CLOSE_WAIT` 都会占住一个进程文件描述符（FD），积满 `ulimit -n` 后进程将报 `Too many open files`。排障应直接运行 `ss -tanp state close-wait` 查出进程 PID 与 FD 编号并修复代码，内核参数无法回收 `CLOSE_WAIT`。
- **`FIN_WAIT_2`（主动关连接方，默认 `net.ipv4.tcp_fin_timeout = 60 s`）**：与对端的 `CLOSE_WAIT` 呈镜像配对。本端调用 `close()` 脱离应用层引用形成孤儿套接字后，内核最多等 60 s 对端 `FIN` 即回收；若应用层只调了 `shutdown(SHUT_WR)` 仍持有 FD，则不受 `tcp_fin_timeout` 限制，需同步核查对端是否堆积 `CLOSE_WAIT` [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。

## 第 2 章 · 带宽时延积（BDP）与窗口缩放决定了长肥管道的容量上限

连通建立后，决定一条 TCP 连接能跑多快的物理约束是在途未确认字节数（Bytes in Flight）。不少团队开通跨地域 10 Gbps 专线（见 [NET-10](./10-dci-backbone-srv6.md)）后，实测 `scp` 或 `iperf3` 单流却只有几 Mbps 到几百 Mbps，症结不在物理链路，而在收发两端的窗口上限未能填满管道体积。

### 2.1 BDP 算术与滑动窗口双阀门 `min(cwnd, rwnd)`

把一条全双工链路看作有固定截面积与长度的管道：截面积是瓶颈物理带宽 $`\text{BW}`$，往返长度是信号走完一个来回的往返时延 $`\text{RTT}`$。发送端发出第 1 个比特后，最快要等 1 个 $`\text{RTT}`$ 才能收到对应的 `ACK`；若想在这整个 $`\text{RTT}`$ 内让网卡一刻不停地线速发包，管道里需要同时悬浮着 $`\text{BDP}`$ 字节的数据：

$$\text{BDP}_{\text{bytes}} = \frac{\text{BW}_{\text{bps}}}{8} \times \text{RTT}_{\text{s}}$$

任意时刻 TCP 允许停留在网络上尚未被确认的最大字节数，受发送端拥塞窗口（`cwnd`，保护网络不拥塞）与接收端通告的接收窗口（`rwnd`，保护接收端缓冲区不溢出）共同钳制 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)：

$$\text{InFlight}_{\max} = \min(\text{cwnd} \times \text{MSS},\ \text{rwnd}) \implies \text{Throughput}_{\max} = \frac{\min(\text{cwnd} \times \text{MSS},\ \text{rwnd}) \times 8}{\text{RTT}}$$

以跨地域 10 Gbps、RTT = 50 ms 的专线为例（约合相距 5,000 km 光纤往返，见 [NET-12](./12-multi-dc-ha.md)），调用本书 `tools/arith.py`（见 [NET-22](./22-network-arithmetic.md)）复算：

```bash
$ python3 tools/arith.py bdp 10 50
BDP 62,500,000 B (59.60 MiB)
```

要把这条 10 Gbps × 50 ms 专线单流跑满，发送端 `cwnd` 与接收端有效 `rwnd` 两边都需要同时达到至少 `62,500,000 B`（`59.60 MiB`）。只要任意一端小于 `59.60 MiB`，发送端发满窗口后就停下来等待远端 `ACK` 滑回，网卡利用率随即跌入锯齿状空转。

### 2.2 RFC 7323 窗口缩放：漏开 `wscale` 把 10 Gbps 限制在 10.49 Mbps

1981 年最初设计的 TCP 报文头里，`Window Size` 字段只有 16 位无符号整数，最大只能表达 $`2^{16} - 1 = 65,535\text{ B}`$（约 `64 KiB`）[[1]](https://datatracker.ietf.org/doc/html/rfc9293)。在 `RTT = 50 ms` 的专线上，若有效窗口被限制在 `65,535 B`，无论底层网卡是 10 Gbps 还是 100 Gbps，单流吞吐的理论上限只有：

$$\text{Throughput}_{\text{no-wscale}} = \frac{65,535\text{ B} \times 8\text{ bit/B}}{0.050\text{ s}} = 10,485,600\text{ bps} \approx 10.49\text{ Mbps}$$

为突破 16 位上限，RFC 7323（原 RFC 1323）引入了 TCP 窗口缩放选项（Window Scale，`WSopt`，Kind=3）[[7]](https://datatracker.ietf.org/doc/html/rfc7323)。连接双方在三次握手的 `SYN` 与 `SYN+ACK` 包中各自通告左移位数 $`S \in [0, 14]`$，此后所有数据段报文头里的 16 位窗口值均乘以 $`2^S`$ 解释，最大可通告接收窗口随之扩展至 $`65,535 \times 2^{14} = 1,073,725,440\text{ B}`$（约 `1 GiB`）。高速链路上 32 位序列号（$`2^{32} = 4\text{ GiB}`$）在 10 Gbps 下仅需 3.4 秒就会回绕一圈，RFC 7323 同步通过 PAWS（防回绕序列号保护）借助 `TSopt` 时间戳区分新包与旧回绕包 [[7]](https://datatracker.ietf.org/doc/html/rfc7323)。

Linux 默认开启 `net.ipv4.tcp_window_scaling = 1`，但线上仍会遇到两类故障。一是老旧状态防火墙、四层 NAT 设备或中间件剥离扩展 TCP 选项，或是抓包未从 `SYN` 开始导致管理员误读未乘倍率的原始窗口值。二是某端人为关闭了 `tcp_window_scaling`；RFC 7323 规定只有双向 `SYN` 均携带 `WSopt` 时缩放才生效，单边携带则双方均回退至 `shift=0`。

### 2.3 Linux 缓冲区自调优与 `tcp_rmem` / `tcp_wmem` 水位核定

即便 `wscale` 协商成功（例如 `wscale:7,7` 或 `wscale:11,11`），Linux 内核通告给对端的实际 `rwnd` 仍受套接字接收缓冲区上限约束。内核通过三元组 `min / default / max`（单位：字节）管理动态自调优（`net.ipv4.tcp_moderate_rcvbuf = 1`）[[3]](https://docs.kernel.org/networking/ip-sysctl.html)：

- `net.ipv4.tcp_rmem`：TCP 接收缓冲区三元组，现代发行版典型默认上限 `max` 为 `6,291,456 B`（`6 MiB`）；
- `net.ipv4.tcp_wmem`：TCP 发送缓冲区三元组，典型默认上限为 `4 MiB`。发送端须将已发出但未收到 `ACK` 的字节留在 `sk_wmem_queued` 中以备重传，因此 `tcp_wmem` 的 `max` 同样需要大于 BDP；
- `net.core.rmem_max` / `net.core.wmem_max`：仅当应用程序显式调用 `setsockopt(SO_RCVBUF / SO_SNDBUF)` 时充当上限。一旦应用手动调用 `SO_RCVBUF`，Linux 会关闭该连接的内核窗口自调优 [[3]](https://docs.kernel.org/networking/ip-sysctl.html)，因此自研传输组件写死 `SO_RCVBUF=256KB` 会直接把专线限速。

另一个关键参数是 `net.ipv4.tcp_adv_win_scale` [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。内核套接字缓冲区除了 TCP 载荷，还要存放每个 `struct sk_buff`（`skb`）描述符与协议头开销。默认 `tcp_adv_win_scale = 1` 会将接收缓冲区的 `1 / 2^1 = 50%` 划作内核 `skb` 元数据预留，只有剩余 50% 作为有效通告窗口 `rwnd`（现代高版本内核部分调整为按比例预留，传统工程核算仍以 `1/2` 为保守基线）。

![50 ms 专线上未开窗口缩放，10 Gbps 最多跑 10.49 Mbps](assets/03-tcp-congestion/fig-04.svg)

把这套折算代入 10 Gbps、RTT = 50 ms（BDP = `59.60 MiB`）专线，四档配置的吞吐上限一目了然：

1. **无窗口缩放（16 位上限 `65,535 B`）**：有效窗口锁死 `65,535 B`，单流上限仅 `10.49 Mbps`；
2. **内核默认 `6 MiB` 缓冲（有效窗 `3 MiB`）**：$`3 \times 1,048,576\text{ B} \times 8 / 0.050\text{ s} = 503,316,480\text{ bps} \approx`$ `503.32 Mbps`，连万兆专线的二十分之一都不到；
3. **调大至 `32 MiB` 缓冲（有效窗 `16 MiB`）**：$`16 \times 1,048,576\text{ B} \times 8 / 0.050\text{ s} \approx`$ `2684.35 Mbps`（约 `2.68 Gbps`），仍差四倍；
4. **调至 `128 MiB` 缓冲（有效窗 `64 MiB ≥ 59.60 MiB`）**：有效窗口越过 `59.60 MiB` 管道体积，单流理论上限达 `10000 Mbps`，达到 `10 Gbps` 物理带宽满载。

跨地域备份、对象存储同步与专线网关节点的标准调优命令如下（按 2 倍 BDP 留足 `skb` 元数据余量，`128 MiB = 134,217,728 B`）：

```bash
# 针对 10 Gbps × 50 ms RTT 跨城长肥专线节点（BDP = 59.60 MiB）
$ sudo sysctl -w net.core.rmem_max=134217728
$ sudo sysctl -w net.core.wmem_max=134217728
$ sudo sysctl -w net.ipv4.tcp_rmem="4096 131072 134217728"
$ sudo sysctl -w net.ipv4.tcp_wmem="4096 65536 134217728"
$ sudo sysctl -w net.ipv4.tcp_window_scaling=1
```

## 第 3 章 · 丢包重传与小包交互决定了 P99 尾延迟基线

带宽跑不满伤及平均吞吐，而线上微服务 SLA 违约往往出在 P99 / P999 尾延迟上。同机房物理往返时延（RTT）不足 `1 ms`，监控却频繁出现规整的 `40 ms` 与 `200 ms` 延迟台阶，这两个数值直接对应 Linux TCP 栈里的两颗确定性定时器。

### 3.1 快速重传、SACK 选择性确认与 DSACK 虚假重传识别

原版 TCP 采用累积确认（Cumulative ACK），接收端回传的 `ACK N` 只代表序列号 `N` 之前的所有字节已连续收齐 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)。一旦中间某一段（例如 `Seq 1001..2460`）丢失，后续 `2461..8300` 正常抵达时，接收端每收到一个乱序包都会立即回发同一个期望序列号 `ACK 1001`（即重复 ACK，`dupACK`）。RFC 5681 规定发送端连续收到 3 个重复 ACK（`3 dupACK`）即判定该段丢失，不等重传定时器到期便执行快速重传（Fast Retransmit）[[15]](https://datatracker.ietf.org/doc/html/rfc5681)。

纯累积确认有一个明显局限：若同一窗口内在微突发中同时丢失 3 个分段，发送端只能看到第一个缺口 `ACK 1001`，在没有额外信息的情况下每个 RTT 最多试探重传 1 个段，恢复耗时随丢包数线性拉长。选择性确认（SACK，RFC 2018 与 RFC 6675）通过 TCP 头部选项补齐了缺失视图 [[8]](https://datatracker.ietf.org/doc/html/rfc2018) [[9]](https://datatracker.ietf.org/doc/html/rfc6675)：

- 握手阶段双方交换 2 字节 `SACK-Permitted`（Kind=4）；
- 发生空洞时，接收端在 `dupACK` 的 `SACK` 选项（Kind=5）中附带乱序队列里已收妥的连续字节块边界 `[Left Edge, Right Edge]`。TCP 选项区上限固定为 `40 B`，扣除常见的时间戳选项（`TSopt` 及对齐填充占 `12 B`）与 SACK 头 `2 B` 后，剩余 `26 B` 最多携带 3 组 8 字节 SACK 区间，无时间戳时最多 4 组 [[8]](https://datatracker.ietf.org/doc/html/rfc2018)；
- 发送端据此算出缺失区间（`scoreboard`），在 1 个 RTT 内补齐所有空洞分段。Linux 默认同时开启 `net.ipv4.tcp_dsack = 1`（Duplicate SACK），让接收端用第 1 个 SACK 块汇报重复收到的分段，协助发送端识别因网络乱序引发的虚假重传并撤销误降的拥塞窗口 [[3]](https://docs.kernel.org/networking/ip-sysctl.html)。

### 3.2 RACK-TLP（RFC 8985）：免去尾包丢失时的 200 ms `TCP_RTO_MIN` 等待

SACK 配 `3 dupACK` 有一个必要前提：丢失的数据段后面必须有至少 3 个同向数据包成功到达对端，才能激发 3 个 `dupACK`。然而在 RPC 请求响应、HTTP 短查询或分块流的最末尾，恰恰没有后续包可发。

以同机房 `RTT = 1 ms` 的一次 RPC 调用为例：服务端向客户端突发返回 4 段响应（`Seg 1..3` 与尾包 `Seg 4`）。前 3 段顺利到达，客户端回传 `ACK 4` 后进入等待完整报文的静默状态；第 4 段尾包 `Seg 4` 恰好遇到交换机浅缓冲微突发溢出被丢弃（见 [NET-09](./09-microburst-kernel-bypass.md)）。由于 `Seg 4` 后面没有 `Seg 5..7` 激发重复 ACK，服务端凑不齐 3 个重复 ACK，只能退化等待重传定时器（RTO）超时。Linux 内核为防止时钟抖动导致过度重传，将最小重传超时硬编码为 `TCP_RTO_MIN = 200 ms`（`HZ/5`）。原本 `1 ms` 即可完成的同机房调用，由此被迫等待 `200 ms` 才重传 `Seg 4`，产生 200 倍的 P99 尾延迟尖刺。

![尾包丢失凑不齐 3 个重复 ACK，RACK-TLP 免去 200 ms 死等](assets/03-tcp-congestion/fig-05.svg)

为降低尾包丢失与重传二次丢失触发 RTO 的概率，Google 提出并标准化为 RFC 8985 的 RACK-TLP 算法 [[10]](https://datatracker.ietf.org/doc/html/rfc8985)。Linux 现代内核默认开启 `net.ipv4.tcp_recovery = 1` 与 `net.ipv4.tcp_early_retrans = 3`，将两套机制合二为一：

1. **TLP（Tail Loss Probe，尾丢包探测）**：只要连接有在途未确认数据且应用层暂无新数据可发，发送端便挂载短周期探测定时器 PTO（Probe Timeout），基准时长取 `2 × SRTT`。同机房 `RTT = 1 ms` 下 PTO 约为 `2 ms`；若在途仅有单段未确认，为避开对端延迟确认误报还会叠加延迟确认裕量 [[10]](https://datatracker.ietf.org/doc/html/rfc8985)。`2 ms` 到期未见 `ACK` 时，服务端不等 `200 ms` RTO，直接重发末尾段 `Seg 4` 作为 TLP 探测包；客户端回传 `ACK 5` 后，全程约 `3 ms` 即完成尾包恢复。
2. **RACK（Recent ACKnowledgment，基于时间的丢包判定）**：不再依赖「3 个重复 ACK」的包序号计数，而是记录每个数据包（含重传包）的微秒级发送时间戳。只要任意一个更晚发出的分段被 `ACK` 或 `SACK` 确认，且距某个更早发出但未确认的分段已过去 `RACK.rtt + reordering_window`，内核便判定早发分段已丢失并触发快速重传 [[10]](https://datatracker.ietf.org/doc/html/rfc8985)。其中 `RACK.rtt` 为最近一次送达分段的 RTT，基础乱序窗口为 `min_RTT / 4`，经 DSACK 检测到真实乱序时按 `(N+1) × min_RTT / 4` 放宽并以 `SRTT` 为上限。即便重传包本身再次丢失，后续 TLP 探测包带回的 SACK 也能让 RACK 继续恢复，避免落入 `200 ms` RTO。

生产环境可通过 `nstat` 验证 TLP 与 RACK 是否正在替业务兜底：

```bash
$ nstat -az | grep -E 'TcpRetransSegs|TcpExtTCPLossProbe|TcpExtTCPSackRecovery'
TcpRetransSegs                  14920              0.0
TcpExtTCPLossProbes             9318               0.0
TcpExtTCPLossProbeRecovery      8741               0.0
TcpExtTCPSackRecovery           4102               0.0
```

若定制网关或同机房专网确需进一步压低极端双丢包场景下的最小 RTO，还可通过路由表项级选项 `ip route change ... rto_min 5ms`（Linux 2.6.23+，详见 `ip-route(8)` 手册）局部下调指定网段的最小 RTO，无需改动内核编译宏。

### 3.3 Nagle 算法撞上 Delayed ACK：40 ms 周期性毛刺与 `TCP_NODELAY`

当同机房 RPC 没有重传（`retrans = 0`），抓包却看到连续小包分段与对端纯 `ACK` 之间反复停顿 `40 ms`（且伴随 `ato:40`），典型根因是 Nagle 算法（RFC 896）与延迟确认（Delayed ACK，RFC 1122）的跨端互相等待 [[11]](https://datatracker.ietf.org/doc/html/rfc896) [[12]](https://datatracker.ietf.org/doc/html/rfc1122) [[13]](https://www.stuartcheshire.org/papers/NagleDelayedAck/)：

- **发送端 Nagle 规则**：为减少 1980 年代 Telnet 逐字符发送 41 B 小包的带宽浪费，Nagle 规定当连接已有在途未确认字节（`unacked > 0`）时，所有后续不足 `1 MSS` 的小块写入都暂存于发送缓冲区攒包，直到对端 `ACK` 将在途数据清零，或缓冲区攒满 `1 MSS` [[11]](https://datatracker.ietf.org/doc/html/rfc896)。
- **接收端 Delayed ACK 规则**：为减少纯 `ACK` 空包数量，接收端收到数据包后不立即回 `ACK`，先等待数十毫秒，期望本端业务响应回传时捎带确认（Piggyback），或等收到第 2 个全尺寸数据包时隔包确认。在 Linux 内核中（`HZ >= 100` 时 `include/net/tcp.h` 定义 `TCP_DELACK_MIN = HZ / 25`），延迟确认超时下限为 `40 ms`，在 `ss -ti` 输出中显示为 `ato:40`。

两者单独看都合理，一旦业务代码写出「`write` 头 + `write` 体 + `read` 响应」（Write-Write-Read）序列就会相互阻塞 [[13]](https://www.stuartcheshire.org/papers/NagleDelayedAck/)：

1. 客户端第 1 次 `write(120 B 请求头)`：管道空闲（`unacked = 0`），内核立即发出第 1 个 TCP 段；
2. 服务端内核收到这 `120 B`：因请求体尚未到达，服务端应用层继续阻塞等待完整报文，不产生回包，服务端内核遂挂起 `40 ms` 延迟确认定时器（`ato:40`）；
3. 客户端紧接着执行第 2 次 `write(300 B 请求体)`：由于第 1 段未收到 `ACK`（`unacked = 120 B > 0`）且 `300 B < 1460 B`（不满 `1 MSS`），客户端 Nagle 算法将这 `300 B` 留在内核 `Send-Q` 等待服务端的 `ACK`；
4. **形成 40 ms 互相等待**：客户端持有第 2 段等待服务端 `ACK`，服务端暂扣 `ACK` 等待第 2 段或本端响应。两端僵持 `40 ms` 直至服务端 `ato:40` 超时发出纯 `ACK`，单连接串行 QPS 由此被限制在 $`1000 / 40 = 25\text{ QPS}`$。

根治方式有两条：一是对交互式 RPC、HTTP/REST 客户端、反向代理（Nginx `tcp_nodelay on;`）与缓存、数据库驱动统一开启 `TCP_NODELAY` 禁用 Nagle；二是在应用层用缓冲流或 `writev()` 系统调用将请求头和请求体合并为一次内核写入，消除碎片包 [[13]](https://www.stuartcheshire.org/papers/NagleDelayedAck/)。

## 第 4 章 · 拥塞控制演进：从丢包砍窗的 CUBIC 到模型驱动的 BBR

解决了首窗、接收缓冲区与尾丢包后，决定长连接能否在公网与跨城骨干上持续跑满带宽的核心机制，是内核拥塞控制算法如何调节发送端拥塞窗口 `cwnd`。

### 4.1 慢启动、AIMD 锯齿与 Mathis 宏观吞吐上界

经典 TCP 拥塞控制（RFC 5681）由两阶段构成 [[15]](https://datatracker.ietf.org/doc/html/rfc5681)。连接刚启动或 RTO 超时后处于慢启动（Slow Start），从 `initcwnd = 10` 开始每收到 1 个确认新数据的 ACK 将 `cwnd` 加 1 段（每 1 RTT 翻倍）。为防止尾端翻倍打满交换机缓冲，现代 Linux 默认启用 HyStart 监测 ACK 列车间距与最小 RTT 抬升，在丢包前提前切入拥塞避免（Congestion Avoidance）。进入拥塞避免后转为加增乘减（AIMD）：未丢包时每 RTT 线性加窗，一旦检测到丢包即按比例乘性缩窗，形成周期性锯齿波。

1997 年 Mathis 等人在 SIGCOMM CCR 推导了 TCP 宏观吞吐上界公式 [[14]](https://dl.acm.org/doi/10.1145/263932.264023)。只要拥塞算法将随机丢包一律视为网络拥塞并执行乘性缩窗，在给定分段大小 `MSS`、往返时延 `RTT` 与随机丢包率 $`p`$ 下，单流稳态吞吐就存在一道与网卡物理速率无关的上限。取工程上界常数 $`C = 1`$（与 `tools/arith.py mathis` 一致，见 [NET-22](./22-network-arithmetic.md)）：

$$\text{BW}_{\max} \le \frac{\text{MSS} \times 8}{\text{RTT} \times \sqrt{p}}$$

调用 `tools/arith.py` 复算 `MSS = 1460 B` 下 `RTT = 20 ms` 与 `RTT = 50 ms` 两档跨城/跨国链路在 `0.001%`、`0.01%`、`0.1%`、`1%` 随机丢包率下的单流上限：

```bash
$ python3 tools/arith.py mathis 1460 20 0.001
Mathis TCP upper bound 184.68 Mbps
$ python3 tools/arith.py mathis 1460 50 0.1
Mathis TCP upper bound 7.39 Mbps
```

![50 ms 链路随机丢包 0.1%，传统单流上限跌至 7.39 Mbps](assets/03-tcp-congestion/fig-06.svg)

把两组完整复算结果摊开对比，冲击极为直观（哪怕两端插着 物理带宽 `≥1 Gbps` 乃至 `10 Gbps` 的网卡）：

- **`RTT = 20 ms` 城际链路**：随机丢包率 `p` 为 `0.001%`（十万分之一）、`0.01%`、`0.1%`、`1%` 时，单流吞吐上界依次锁死在 `184.68 Mbps`、`58.4 Mbps`、`18.47 Mbps` 与 `5.84 Mbps`；
- **`RTT = 50 ms` 跨地域链路**：同样在 `0.001%`、`0.01%`、`0.1%`、`1%` 随机丢包率下，单流吞吐上界进一步跌至 `73.87 Mbps`、`23.36 Mbps`、`7.39 Mbps` 与 `2.34 Mbps`。

换言之，一条跨越半个大洲（`50 ms`）的千兆或万兆链路，只要沿途海缆、运营商汇聚口或跨境防火墙存在千分之一（`0.1%`）的随机丢包，传统丢包驱动算法的单流上限就会降到 `7.39 Mbps`。

### 4.2 CUBIC（RFC 9438）：三次函数探窗与深缓冲膨胀（Bufferbloat）

在长肥管道上，早期 NewReno 每过 1 个 RTT 只线性增加 `1 MSS`。在 `10 Gbps × 50 ms` 专线上，`BDP = 59.60 MiB` 约合 `42,808` 个 `1460 B` 段；若从 30,000 段砍半，重新爬满管道需耗费上千秒。为此，Linux 自 2.6.19 起将默认算法切换为 CUBIC（现标准化为 RFC 9438）[[16]](https://datatracker.ietf.org/doc/html/rfc9438)：

$$W_{\text{cubic}}(t) = C(t - K)^3 + W_{\max}, \quad K = \sqrt[3]{\frac{W_{\max}(1 - \beta_{\text{cubic}})}{C}}$$

CUBIC 做了两项改进 [[16]](https://datatracker.ietf.org/doc/html/rfc9438)。第一，将 `3 dupACK` 丢包时的乘减系数定为 `β=0.7`，每次丢包只削减 `30%` 窗口（`cwnd ← 0.7 × W_max`），比传统 Reno 的对半削减保留更多在途带宽。第二，窗口增长只取决于距上次降窗流逝的物理时间 $`t`$（Linux 比例因子 $`C = 0.4`$），不再依赖 ACK 返回快慢，缓解了长 RTT 流对短 RTT 流的带宽劣势。其三次曲线在低于历史最高点 $`W_{\max}`$ 时凹向爬升，接近 $`W_{\max}`$（时刻 $`t = K`$）时斜率归零形成平稳平台，越过 $`K`$ 后再凸向加速探测新增容量。

只要仍以丢包（`3 dupACK` 或 RTO）作为拥塞信号，CUBIC 仍有两个结构性缺陷：

1. **有损广域网脆弱性**：遇到运营商队列策略限速（Policer）或无线、长途链路随机丢包时，CUBIC 一律削减 `30%` 窗口，在 `50 ms` 链路上吞吐仍被压低；
2. **深缓冲下的缓冲区膨胀（Bufferbloat）**：在配备数十 MiB 深缓冲的边缘路由器或光猫上，即使物理链路已 100% 满载，只要队列尚未溢出丢包，CUBIC 就会继续往队列注入数据包，把原本 `20 ms` 的 RTT 抬高至 `300–800 ms`，拖慢同链路上的实时语音与交互式请求。

### 4.3 BBR 配 `fq` 步调发包与机房 `DCTCP + ECN` 的分场景选型

2016 年 Google 发表 BBR（Bottleneck Bandwidth and Round-trip propagation time）[[17]](https://queue.acm.org/detail.cfm?id=3022184)，跳出了等队列溢出丢包才降速的被动模式，回到管道物理模型：一条路径的最优工作点（Kleinrock 最优工作点）要求发送速率等于瓶颈链路带宽 `BtlBw`，且在途数据量等于 `1 BDP = BtlBw × RTprop`。此时吞吐达到物理上限，沿途路由器队列积压趋近于零。

由于 `BtlBw`（需填满管道测最大交付率）与 `RTprop`（需排空队列测最小往返时延）无法同时直接观测，BBR 通过维护滑动时间窗内的最大交付速率与最小 RTT，驱动四状态循环 [[17]](https://queue.acm.org/detail.cfm?id=3022184)：

1. **`STARTUP`（指数探顶）**：以约 `2 / ln 2 ≈ 2.89` 的发包增益快速拉升速率；当连续 3 个 RTT 观测到的有效交付速率（Delivery Rate）增幅低于 25% 时，判定已触及瓶颈带宽 `BtlBw`，无需等到丢包；
2. **`DRAIN`（排空积压）**：将排空期增益降至 `STARTUP` 增益的倒数（`ln 2 / 2 ≈ 0.35`），主动降速排干 `STARTUP` 尾端多灌入交换机队列的超额包，使在途字节回落至 `1 BDP`；
3. **`PROBE_BW`（稳态巡航）**：大部分时间驻留于此，按 8 相位增益数组 `[1.25, 0.75, 1, 1, 1, 1, 1, 1]` 循环。先用 `1.25` 增益轻探新增空闲带宽，若带宽未涨而 RTT 上升，下一拍用 `0.75` 排空刚制造的微队列，其余 6 拍按 `1.0` 贴合 `BtlBw` 匀速巡航。在深缓冲链路上，在途量始终收敛在 `1–2 BDP`，上限由 `cwnd_gain = 2` 约束以容忍 ACK 聚合；
4. **`PROBE_RTT`（时延校准）**：若连续 10 秒未采样到更低 RTT（例如底层路由改道），短暂将在途窗口压至 4 段维持 `200 ms`，排空队列刷新真实 `RTprop`。

生产开启 BBR 应同步配置 `fq`（Fair Queue）队列规则做步调发包（Pacing）。如果内核只算出目标窗口，却在网卡中断收到聚合 ACK 的微秒内把上百个分段突发发出，沿途浅缓冲交换机或云厂商限速器会在微秒级内溢出丢包。BBR 依靠 Pacing 按 `pacing_rate = pacing_gain × BtlBw` 计算相邻两包的纳秒级发送间隔，把突发削平为均匀流。在 Linux 生产节点启用 BBR 的配对命令如下（`tcp_congestion_control` 见 [[3]](https://docs.kernel.org/networking/ip-sysctl.html)，`net.core.default_qdisc` 属内核 `sysctl/net` 文档）：

```bash
$ sudo sysctl -w net.core.default_qdisc=fq
$ sudo sysctl -w net.ipv4.tcp_congestion_control=bbr
$ tc -s qdisc show dev eth0
qdisc fq 8001: root refcnt 65 limit 10000p flow_limit 100p buckets 1024 orphan_mask 1023 quantum 3028b initial_quantum 15140b low_rate_threshold 550Kbit refill_delay 40ms
 Sent 94827164220 bytes 63184210 pkt (dropped 0, overlimits 0 requeues 0)
  flows 412 (inactive 380 throttled 28) gc 0 highprio 0 throttled 1948202
```

注意 `tc -s qdisc` 中的 `throttled` 计数正增长并非故障，它恰恰证明 `sch_fq` 正在按 BBR 设定的 `pacing_rate` 正常匀化发包节奏。

![广域有损选 BBR 配 fq，机房浅缓冲高并发选 DCTCP 配 ECN](assets/03-tcp-congestion/fig-07.svg)

然而 BBR（尤其是 Linux 主线长期默认的 BBRv1）并非适用于所有场景。在缓冲区不足 `0.5 BDP` 的极浅缓冲交换机上，BBRv1 对丢包不敏感会导致重传率升至数个百分点；多条 BBRv1 大流与 CUBIC 混跑在中等缓冲队列上还会挤压 CUBIC 份额，因此 IETF 正在推进结合丢包与 ECN 上界的 BBRv2/BBRv3。在可控数据中心高速东西向网络（Leaf-Spine 浅缓冲芯片、`RTT = 20–200 us`、多打一 Incast 流量，详见 [NET-09](./09-microburst-kernel-bypass.md)），业界普遍采用 DCTCP + ECN（RFC 8257）[[18]](https://datatracker.ietf.org/doc/html/rfc8257)：

- 交换机队列一旦越过极浅水线（例如 `25–100 KiB`），硬件不丢包，直接在 IP 头部的 2 位 ECN 字段打上 `CE`（Congestion Experienced，`11`）标记；
- 接收端通过 TCP 头 `ECE` 标志逐包回传标记，发送端维护标记字节移动平均占比 $`\alpha \in [0, 1]`$，并按 `cwnd ← cwnd × (1 - α / 2)` 平滑缩窗 [[18]](https://datatracker.ietf.org/doc/html/rfc8257)。即使 100% 包被打标，单次至多缩减 `50%`；若仅有 10% 包触及水线，则仅微调缩减 `5%`；
- 这一机制把机房共享缓冲区压在极低水位，给突发短流留足空间。注意 DCTCP 改变了 ECN 信号语义，不要在未经隔离的公网接口打开 DCTCP，否则会误伤标准 CUBIC 流。

## 第 5 章 · 传输层队头阻塞、`ss -ti` 现场解剖与故障复盘

掌握单流机制后，还需看清上层多路复用协议叠在 TCP 之上时的放大效应，并学会用一行 `ss -ti` 在十秒内给线上慢连接定性。

### 5.1 HTTP/2 与 gRPC 共用单流：丢 1 个包卡住全部并发流

HTTP/1.1 时代同一连接需要等前一个响应收完才能发下一个请求（应用层队头阻塞），浏览器被迫对单域名开 6 条并发连接，微服务则维护数百条连接池。HTTP/2（RFC 9113）与基于它的 gRPC 引入了二进制分帧与流 ID（Stream ID）[[19]](https://datatracker.ietf.org/doc/html/rfc9113)，让 `Stream 1`、`Stream 3`、`Stream 5` 等上百个独立 RPC 调用交错复用同一条 TCP 长连接，消除了应用层排队。

然而内核 TCP 协议栈不感知上层帧边界，它向上层 `read()` 提供的保证只有一个：严格按 32 位字节序列号连续无缺口交付 [[1]](https://datatracker.ietf.org/doc/html/rfc9293)。

![HTTP/2 共用单条 TCP 字节流，丢 1 个包就卡住全部并发流](assets/03-tcp-congestion/fig-08.svg)

观察上图现场：服务端同时回传 `Stream 1`、`Stream 3` 与 `Stream 5` 的响应帧。承载 `Stream 1` 数据的 `Seg #10`（`Seq 14601..16060`）在交换机或广域链路上丢失，而承载 `Stream 3` 与 `Stream 5` 完整响应的 `Seg #11` 和 `Seg #12` 随后顺利到达客户端网卡。尽管 `Stream 3` 和 `Stream 5` 与 `Stream 1` 毫无业务关联且字节已落入客户端内存，内核接收指针 `rcv_nxt` 仍停在缺口 `14601` 处，将 `Seg #11` 与 `Seg #12` 滞留在乱序队列 `ofo_queue`（`tcp_ofo_queue`）中等待 `Seg #10` 重传补洞。

这就是传输层队头阻塞（TCP Head-of-Line Blocking）。在 `0%` 丢包环境里 HTTP/2 单连接效率很高；一旦进入丢包率达 `0.5%–2%` 的移动弱网、跨洋链路或高负载东西向网格（见 [NET-16](./16-gateway-service-mesh.md)），单条大连接每丢 1 个包不仅会阻塞该连接上的全部并发请求至少 1 个 RTT，还会连带削减共享连接的 `cwnd`。这促使工程界一方面在 gRPC 高吞吐客户端维持适量连接池分摊风险，另一方面把多路复用与流级独立重传移至 UDP 之上，催生了 QUIC 与 HTTP/3（RFC 9000）[[20]](https://datatracker.ietf.org/doc/html/rfc9000)（详见下一篇 [NET-04](./04-udp-quic-dns-tls.md)）。

### 5.2 解剖 `ss -ti`：十秒定界发送端、网络与接收端瓶颈

怀疑 TCP 拖慢吞吐或拉高尾延迟时，不必一上来就开高开销的全量 `tcpdump`，先执行 `ss -tinp` 直接导出内核 `tcp_info` 结构体快照 [[21]](https://man7.org/linux/man-pages/man7/tcp.7.html)：

```bash
$ ss -tinp dst 10.24.8.19
State      Recv-Q   Send-Q     Local Address:Port      Peer Address:Port   Process
ESTAB      0        260640     10.12.4.11:51842        10.24.8.19:443      users:(("sync-worker",pid=29410,fd=14))
     cubic wscale:9,9 rto:252 rtt:50.412/0.816 ato:40 mss:1448 pmtu:1500 rcvmss:1448 advmss:1448
     cwnd:180 ssthresh:126 bytes_sent:849201440 bytes_acked:848940800 segs_out:586710 segs_in:194210
     data_segs_out:586692 send 41.4Mbps lastsnd:2 lastrcv:2 lastack:2 pacing_rate 49.7Mbps delivery_rate 39.8Mbps
     delivered:586512 busy:21400ms rwnd_limited:14820ms(69.3%) unacked:180 retrans:0/18 rcv_space:14600
```

按以下四组核心字段即可准确定界责任方：

1. **握手与路径协商组（`cubic wscale:9,9 mss:1448 pmtu:1500`）**：首词显示当前拥塞算法（`cubic` 或 `bbr`）；`wscale:9,9` 代表出向与入向窗口缩放左移位数均为 9（倍率 $`2^9 = 512`$），若缺失说明握手漏开了窗口缩放 [[7]](https://datatracker.ietf.org/doc/html/rfc7323)。`mss:1448` 是 `1500 B` MTU 扣掉 `20 B` IP 头、`20 B` TCP 头与 `12 B` 时间戳选项后的净载荷。
2. **时延与定时器组（`rto:252 rtt:50.412/0.816 ato:40`）**：`rtt` 斜杠前后分别是平滑往返时延 `SRTT = 50.412 ms` 与均方差抖动 `0.816 ms`；`rto:252` 是当前动态重传超时 `252 ms`（同机房短 RTT 下常贴着底线 `rto:204` 即约 `200 ms`）；`ato:40` 是延迟确认超时 `40 ms`。
3. **在途窗口与重传组（`Send-Q`、`cwnd:180`、`unacked:180`、`retrans:0/18`、`rcv_space`）**：`ESTABLISHED` 状态下 `Send-Q`（`260,640 B`）是已写入内核但尚未收到 `ACK` 的总字节，`Recv-Q` 是本端内核已收妥但应用层尚未 `read()` 取走的积压字节；`Recv-Q` 长期偏高代表本端进程消费过慢或阻塞。`unacked:180` 是当前在途未确认段数，`retrans:0/18` 分别表示当前重传段数与累计重传总段数。`rcv_space` 是内核接收缓冲区自调优辅助变量，记录上一 RTT 内拷贝到用户态的字节数基线，初始值常为 `10 × MSS`。
4. **三大官方定界计数器（`app_limited` 自 Linux 4.9、`rwnd_limited` 与 `sndbuf_limited` 自 Linux 4.10 引入）**：
   - `app_limited`：发送队列经常为空，`unacked` 远小于 `cwnd`，说明上游应用喂包偏慢，网络无瓶颈；
   - `rwnd_limited:14820ms(69.3%)`：活跃发送时间里有 69.3% 被对端接收窗口卡住，应调大接收端 `tcp_rmem` 或排查接收进程慢读；
   - `sndbuf_limited:xxxms(xx%)`：发送端自身的 `tcp_wmem` 或 `SO_SNDBUF` 偏小装不下 BDP，应调大发送端 `tcp_wmem`。

### 5.3 三起典型故障复盘

#### 【示意】案例一：边界防火墙剥离 `WSopt` 致 10 Gbps 跨地域专线受限于 10 Mbps

现象：两座核心机房新开通 `10 Gbps` 裸纤波分专线（实测 `ping` RTT 稳定 `50.1 ms`，`0%` 丢包），对象存储同步任务单线程吞吐停在 `10.1–10.4 Mbps`，开 16 并发也不到 `200 Mbps`。

定位：在源端跑 `ss -tni dst <对端IP>`，发现输出中无 `wscale` 字段。两端同时抓三次握手 `tcpdump -ni eth0 -S 'tcp[tcpflags] & tcp-syn != 0'`：源端发出的 `SYN` 明确带有 `wscale 7`，到达对端网卡时选项区里的 `WSopt` 却变成了无操作填充 `nop`。原因在于专线接入层串接的一台老旧硬件防火墙开启了「TCP Option Scrubber（仅放行 MSS 选项）」。握手失去窗口缩放后，有效接收窗退回 16 位上限 `65,535 B`，吞吐上限随之落在 `10.49 Mbps`。

处置：在边界防火墙策略中放行 TCP Kind 3/4/5/8（窗口缩放、SACK 与时间戳），并将两端存储节点 `tcp_rmem` / `tcp_wmem` 上限调至 `128 MiB`（`134,217,728 B`，有效窗口越过 `59.60 MiB` BDP）。调整后单流实测达到 `9.41 Gbps`（线速 `10000 Mbps` 扣除协议头开销）。

#### 【示意】案例二：自研网关漏开 `TCP_NODELAY` 引发全站 P99 恒定 40 ms 台阶

现象：某 API 网关从开源组件切至自研 C++ 框架后，CPU 与带宽双双下降，但所有 POST 接口的 P99 延迟从 `2.3 ms` 跳升至 `42.5 ms`，告警持续触发。

定位：在网关节点执行 `ss -ti` 抽样慢连接，发现 `retrans` 全为 `0`，`rtt:0.35/0.08` 很低，唯独存在 `unacked:1` 与对端 `ato:40`。抓包核对时间戳：网关先把 `180 B` HTTP Header 调一次 `write()` 发出，间隔 `40 us` 后再调第二次 `write()` 发 `420 B` JSON Body。第二次写入在内核被 Nagle 扣留了 `40.08 ms`，直到后端服务 `ato:40` 超时回传纯 `ACK` 才放行 [[13]](https://www.stuartcheshire.org/papers/NagleDelayedAck/)。

处置：在网关套接字初始化处统一补加 `TCP_NODELAY = 1`，并将头部与包体改为 `writev()` 一次提交内核，发布后 P99 回落至 `1.9 ms`。

#### 【厂商公告】案例三：Dropbox 边缘网络 BBRv1 实测超 `6%` 丢包与 BBRv2 对比评估（`2019-12`）

现象：Dropbox 自 `2017` 年起在边缘网络大规模部署 BBRv1，虽然提升了桌面客户端下载吞吐，但在生产环境暴露出显著副作用：部分边缘节点观测到超过 `6%` 的 TCP 丢包率，同时出现对 CUBIC 等基于丢包拥塞控制算法的不公平抢占，以及不同 RTT 的 BBRv1 流之间的 RTT 不公平现象 [[22]](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network)。

定位：`2019` 年 `12` 月，Dropbox 在东京 PoP 的真实百万级连接流量（筛选传输量至少 `1 MB` 的大流量连接，统一配置 `mq + sch_fq` 队列规则，运行 Linux `5.3` 内核与 `v2alpha-2019-11-17` 补丁）对比 CUBIC、BBRv1 与 BBRv2。根因在于 BBRv1 对丢包与 ECN 信号几乎不敏感，当瓶颈缓冲小于 `1.5 × BDP` 时持续过发造成高重传，且每条流按 `2 × BDP` 维持在途量，导致高 RTT 流在瓶颈队列中占据更多包并挤压低 RTT 流 [[22]](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network)。

实证结论：BBRv2 引入显式丢包率目标、在途量上限建模与实验性 ECN 支持后，在边缘实测中将丢包率压低至 BBRv1 的四分之一（剔除 `0.0001%` 丢包超 `60%` 的离群连接后，仍为 CUBIC 的 `2` 倍），在途字节数降至 BBRv1 的三分之一且略低于 CUBIC，RTT 低于 BBRv1（仍高于 CUBIC）并改善了流间公平性；对低速分位用户吞吐接近 CUBIC，对高速分位用户接近 BBRv1 [[22]](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network)。这一实证表明，广域网切 BBR 时必须监控 `RetransSegs` 比例、重传与对存量 CUBIC 流的影响，而不能只看单连接峰值带宽。

## 第 6 章 · Runbook：TCP 建连超时、吞吐受限与尾延迟毛刺排障清单

线上遭遇建连缓慢、跨机房单流吞吐跑不满或 RPC 尾延迟（`P99`）周期性跳刺时，遵循下图三步分流路径与 12 条量化检查项逐项排查：

![用 ss -ti 三步分流：先判应用饥饿、接收窗受限还是丢包降窗](assets/03-tcp-congestion/fig-09.svg)

- [ ] **1. 全局盘点各状态连接水位**：执行 `ss -s` 与 `ss -tan | awk 'NR>1 {print $1}' | sort | uniq -c`。判据：`SYN-SENT` 上升查下游黑洞与建连超时；`CLOSE-WAIT` 持续非零且随时间只增不减，应直接排查本机进程漏调 `close()` 或工作线程阻塞无法回收套接字。
- [ ] **2. 核查监听套接字半连接与全连接队列溢出**：执行 `ss -lnt` 核对 `Recv-Q / Send-Q`，并间隔 5 秒跑两次 `nstat -az | grep -E 'TcpExtListenOverflows|TcpExtListenDrops|TcpExtSyncookiesSent'`。判据：`TcpExtListenOverflows` 增量必须为 `0`；若增长，调大 `net.core.somaxconn`（如 `4096` 或 `65535`）与应用 `listen backlog`，并排查进程 GC 停顿。
- [ ] **3. 收敛建连指数退避与客户端超时上限**：核查 `sysctl net.ipv4.tcp_syn_retries net.ipv4.tcp_synack_retries` 及客户端 SDK 配置。判据：禁止放任业务依赖内核默认 `6` 次重试（耗时 `127 s`）；客户端显式设 `1–2 s` 建连超时，机房节点将 `tcp_syn_retries` 设为 `2` 或 `3`。
- [ ] **4. 定位 `CLOSE_WAIT` 泄漏进程与高并发 `TIME_WAIT` 端口池**：执行 `ss -tanp state close-wait` 查出泄漏句柄的 PID；出向短连接客户端查 `sysctl net.ipv4.ip_local_port_range net.ipv4.tcp_tw_reuse net.ipv4.tcp_timestamps`。判据：出向高并发节点设端口池 `10240 65535`，并在 `tcp_timestamps=1` 下启用 `tcp_tw_reuse=1`，不要沿用已废弃的 `tcp_tw_recycle`。
- [ ] **5. 用 `ss -ti` 三大限速标志做首轮分流**：对慢连接执行 `ss -tinp dst <peer>`，观察是否存在 `app_limited`、`rwnd_limited`、`sndbuf_limited` 及 `Send-Q` / `Recv-Q` 水位。判据：`Send-Q` 长期接近 `0` 且 `unacked` 远小于 `cwnd`（带 `app_limited`）属上游喂包慢；对端 `Recv-Q` 堆积属下游进程消费慢。
- [ ] **6. 排查 Nagle 撞延迟确认的 `40 ms` 毛刺**：在 `ss -ti` 中核查 `ato:40` 与 `unacked:1`，并用 `tcpdump -ni <iface> -ttt port <port>` 检查两次小包发送间隔。判据：若无重传却反复出现约 `40 ms` 静默等待，立即为客户端/网关套接字开启 `TCP_NODELAY` 并用 `writev()` 合并小包写入。
- [ ] **7. 校验双向窗口缩放（`wscale`）是否被中间设备剥离**：执行 `ss -tni dst <peer>` 检查 `wscale:<snd>,<rcv>`，必要时在两端同抓三次握手 `SYN` 包。判据：高速链路必须出现双向 `wscale`。若缺失，有效窗口会被限制在 `65,535 B`（`50 ms` 下最多跑 `10.49 Mbps`），需启用两端 `tcp_window_scaling=1` 并清理沿途防火墙 TCP 选项过滤规则。
- [ ] **8. 按真实 BDP 复算并对齐收发缓冲区上限**：执行 `python3 tools/arith.py bdp <Gbps> <RTT_ms>` 算出管道 BDP，对比两端 `sysctl net.ipv4.tcp_rmem net.ipv4.tcp_wmem` 第 3 列最大值。判据：计入 `tcp_adv_win_scale` 元数据折算后，缓冲区最大值应设为 `≥ 2 × BDP`。例如 `10 Gbps × 50 ms` 专线 BDP 为 `59.60 MiB`，默认 `6 MiB` 缓冲仅跑 `503.32 Mbps`，需调至 `128 MiB` 并核查应用代码未写死过小的 `SO_RCVBUF`。
- [ ] **9. 核查 SACK 与 RACK-TLP 尾丢包恢复状态**：执行 `sysctl net.ipv4.tcp_sack net.ipv4.tcp_dsack net.ipv4.tcp_recovery net.ipv4.tcp_early_retrans` 与 `nstat -az | grep -E 'TCPLossProbe|TCPSackRecovery|TCPTimeouts'`。判据：`tcp_sack=1`、`tcp_recovery=1` 且 `tcp_early_retrans=3` 必须开启，确保尾包丢失在约 `2 RTT` 触发 TLP 探测，避免跌入 `200 ms` `TCP_RTO_MIN` 超时等待。
- [ ] **10. 量化路径丢包率并复算 Mathis 吞吐上界**：观察 `ss -ti` 中 `retrans` 与 `segs_out` 比值估算丢包率 $`p`$，执行 `python3 tools/arith.py mathis 1460 <RTT_ms> <loss_pct>`。判据：若跨城 `50 ms` 链路存在 `≥ 0.01%–0.1%` 随机丢包（CUBIC 上限跌至 `23.36–7.39 Mbps`）且确认非本跳物理错包（见 [NET-01](./01-l2-l3-mtu.md)），应切换拥塞控制算法而非盲目调大缓冲区。
- [ ] **11. 广域与跨城长肥链路启用 `BBR + fq` 步调发包**：执行 `sysctl net.ipv4.tcp_congestion_control net.core.default_qdisc` 与 `tc -s qdisc show dev <iface>`。判据：公网南北向与有损跨城专线配对设置 `default_qdisc=fq` 与 `tcp_congestion_control=bbr`，核实 `tc` 输出为 `qdisc fq`。可控浅缓冲机房东西向网络若交换机已配水线，则按规划成套启用 `DCTCP + ECN`，不要泄露至公网。
- [ ] **12. 评估高丢包场景下的 HTTP/2 / gRPC 传输层队头阻塞**：执行 `nstat -az | grep TcpExtTCPOFOQueue` 观察乱序队列驻留频率，核查单条连接承载的并发流数。判据：当路径丢包率 `> 0.5%` 且 `TcpExtTCPOFOQueue` 高速增长时，单条 TCP 连接丢 1 包即阻塞全部并发流；RPC 侧应拆分为多条底层连接池（如 4–8 条），南北向弱网入口评估升级 HTTP/3（QUIC）。

## 延伸阅读

- [NET-01｜基础｜二层到三层：帧、VLAN、ARP/NDP 与 MTU 分片黑洞](./01-l2-l3-mtu.md)：TCP `MSS` 与路径 MTU 的精确换算，以及防火墙拦截 ICMP 导致握手成功但大包挂死的 PMTUD 黑洞定位。
- [NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)：QUIC 如何在用户态基于 UDP 实现独立流级重传、0-RTT/1-RTT 合并握手并消除传输层队头阻塞。
- [NET-05｜基础｜Linux 内核网络栈：Ring Buffer、NAPI、软中断、conntrack 与 Socket 队列](./05-linux-netstack.md)：数据包进入 TCP 状态机前的网卡 Ring Buffer、GRO/TSO 分段卸载、`sk_buff` 内存结构与全连接队列内核路径。
- [NET-09｜数据中心｜微突发与高速数据面：浅缓冲交换机、Incast、ECN、DPDK 与 XDP](./09-microburst-kernel-bypass.md)：浅缓冲交换机在多打一 Incast 流量下的微秒级队列溢出机制，以及 ECN 水线与 DCTCP 协同调优。
- [NET-22｜索引｜网络工程算术速查：七组公式、适用条件与复算脚本](./22-network-arithmetic.md)：BDP、首窗 `initcwnd` 与 Mathis 吞吐上界的汇总推导及 `tools/arith.py` 命令行复算示例。

## 参考文献

[1] Wesley Eddy (Ed.). Transmission Control Protocol (TCP). RFC 9293 (2022) [https://datatracker.ietf.org/doc/html/rfc9293](https://datatracker.ietf.org/doc/html/rfc9293)

[2] Vern Paxson, Mark Allman, Jerry Chu & Matt Sargent. Computing TCP's Retransmission Timer. RFC 6298 (2011) [https://datatracker.ietf.org/doc/html/rfc6298](https://datatracker.ietf.org/doc/html/rfc6298)

[3] Linux Kernel Organization. IP Sysctl Documentation (Documentation/networking/ip-sysctl.rst) (2024) [https://docs.kernel.org/networking/ip-sysctl.html](https://docs.kernel.org/networking/ip-sysctl.html)

[4] Jerry Chu, Nandita Dukkipati, Yuchung Cheng & Matt Mathis. Increasing TCP's Initial Window. RFC 6928 (2013) [https://datatracker.ietf.org/doc/html/rfc6928](https://datatracker.ietf.org/doc/html/rfc6928)

[5] Wesley Eddy. TCP SYN Flooding Attacks and Common Mitigations. RFC 4987 (2007) [https://datatracker.ietf.org/doc/html/rfc4987](https://datatracker.ietf.org/doc/html/rfc4987)

[6] Yuchung Cheng, Jerry Chu, Sivasankar Radhakrishnan & Arvind Jain. TCP Fast Open. RFC 7413 (2014) [https://datatracker.ietf.org/doc/html/rfc7413](https://datatracker.ietf.org/doc/html/rfc7413)

[7] David Borman, Bob Braden, Van Jacobson & Richard Scheffenegger (Ed.). TCP Extensions for High Performance. RFC 7323 (2014) [https://datatracker.ietf.org/doc/html/rfc7323](https://datatracker.ietf.org/doc/html/rfc7323)

[8] Matt Mathis, Jamshid Mahdavi, Sally Floyd & Allyn Romanow. TCP Selective Acknowledgment Options. RFC 2018 (1996) [https://datatracker.ietf.org/doc/html/rfc2018](https://datatracker.ietf.org/doc/html/rfc2018)

[9] Ethan Blanton, Mark Allman, Lili Wang, Ilpo Järvinen, Markku Kojo & Yoshifumi Nishida. A Conservative Loss Recovery Algorithm Based on Selective Acknowledgment (SACK) for TCP. RFC 6675 (2012) [https://datatracker.ietf.org/doc/html/rfc6675](https://datatracker.ietf.org/doc/html/rfc6675)

[10] Yuchung Cheng, Neal Cardwell, Nandita Dukkipati & Priyaranjan Jha. The RACK-TLP Loss Detection Algorithm for TCP. RFC 8985 (2021) [https://datatracker.ietf.org/doc/html/rfc8985](https://datatracker.ietf.org/doc/html/rfc8985)

[11] John Nagle. Congestion Control in IP/TCP Internetworks. RFC 896 (1984) [https://datatracker.ietf.org/doc/html/rfc896](https://datatracker.ietf.org/doc/html/rfc896)

[12] Robert Braden (Ed.). Requirements for Internet Hosts — Communication Layers. RFC 1122 (1989) [https://datatracker.ietf.org/doc/html/rfc1122](https://datatracker.ietf.org/doc/html/rfc1122)

[13] Stuart Cheshire. TCP Performance Problems Caused by Interaction between Nagle's Algorithm and Delayed ACK (2005) [https://www.stuartcheshire.org/papers/NagleDelayedAck/](https://www.stuartcheshire.org/papers/NagleDelayedAck/)

[14] Matthew Mathis, Jeffrey Semke, Jamshid Mahdavi & Teunis Ott. The Macroscopic Behavior of the TCP Congestion Avoidance Algorithm. ACM SIGCOMM Computer Communication Review (1997) [https://dl.acm.org/doi/10.1145/263932.264023](https://dl.acm.org/doi/10.1145/263932.264023)

[15] Mark Allman, Vern Paxson & Ethan Blanton. TCP Congestion Control. RFC 5681 (2009) [https://datatracker.ietf.org/doc/html/rfc5681](https://datatracker.ietf.org/doc/html/rfc5681)

[16] Lisong Xu, Sangtae Ha, Injong Rhee, Vidhi Goel & Lars Eggert (Ed.). CUBIC for Fast and Long-Distance Networks. RFC 9438 (2023) [https://datatracker.ietf.org/doc/html/rfc9438](https://datatracker.ietf.org/doc/html/rfc9438)

[17] Neal Cardwell, Yuchung Cheng, C. Stephen Gunn, Soheil Hassas Yeganeh & Van Jacobson. BBR: Congestion-Based Congestion Control. ACM Queue (2016) [https://queue.acm.org/detail.cfm?id=3022184](https://queue.acm.org/detail.cfm?id=3022184)

[18] Stephen Bensley, Dave Thaler, Praveen Balasubramanian, Lars Eggert & Glenn Judd. Data Center TCP (DCTCP): TCP Congestion Control for Data Centers. RFC 8257 (2017) [https://datatracker.ietf.org/doc/html/rfc8257](https://datatracker.ietf.org/doc/html/rfc8257)

[19] Martin Thomson & Cory Benfield (Eds.). HTTP/2. RFC 9113 (2022) [https://datatracker.ietf.org/doc/html/rfc9113](https://datatracker.ietf.org/doc/html/rfc9113)

[20] Jana Iyengar & Martin Thomson (Eds.). QUIC: A UDP-Based Multiplexed and Secure Transport. RFC 9000 (2021) [https://datatracker.ietf.org/doc/html/rfc9000](https://datatracker.ietf.org/doc/html/rfc9000)

[21] Michael Kerrisk et al. tcp(7) — Linux Manual Page (man7.org) (2024) [https://man7.org/linux/man-pages/man7/tcp.7.html](https://man7.org/linux/man-pages/man7/tcp.7.html)

[22] Alexey Ivanov. Evaluating BBRv2 on the Dropbox Edge Network. Dropbox Tech Blog (2019) [https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network](https://dropbox.tech/infrastructure/evaluating-bbrv2-on-the-dropbox-edge-network)

---

上一篇：[NET-02｜基础｜IP 路由与转发：最长前缀匹配、策略路由、ECMP 与非对称路径](./02-ip-routing-ecmp.md) · [目录](./README.md) · 下一篇：[NET-04｜基础｜UDP、QUIC 与应用层握手：DNS 全链路、TLS 1.3 与 HTTP/3](./04-udp-quic-dns-tls.md)


