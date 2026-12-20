#!/usr/bin/env python3
"""Recompute the network engineering arithmetic used in the book (NET-22 lists every formula).

  python3 tools/arith.py bdp 10 50                      # 10 Gbps, 50 ms RTT -> BDP in bytes & MiB
  python3 tools/arith.py fiber 1000                     # 1000 km fiber one-way & RTT (ms)
  python3 tools/arith.py mtu 1500 50                    # 1500B wire MTU, 50B encap -> inner MTU & MSS
  python3 tools/arith.py serial 1500 10                 # 1500B frame on 10 Gbps -> serialization us
  python3 tools/arith.py mathis 1460 50 0.1             # MSS=1460B, RTT=50ms, loss=0.1% -> Mbps cap
  python3 tools/arith.py initcwnd 10 1460               # initcwnd=10, MSS=1460B -> first-RTT bytes
  python3 tools/arith.py mm1 10 90                      # M/M/1 service=10 us at 90% utilization
  python3 tools/arith.py burst 16 25 100 50             # 16x25G -> 100G for 50 us -> queue MiB
  python3 tools/arith.py appbuf 10 50 10000             # 10 Gbps, 50ms RTT, 10k flows -> BDP/sqrt(N)
  python3 tools/arith.py clos 64                        # switch radix 64 -> 2-tier & 3-tier non-blocking ports
  python3 tools/arith.py ecmp 16 8                      # 16 equal paths, 8 elephant flows -> P(collision)
  python3 tools/arith.py headroom 3                     # 3 AZs/planes -> max steady utilization 66.7%
  python3 tools/arith.py dnswait 30 3 60                # 30s probe * 3 fails + 60s TTL -> failover s
  python3 tools/arith.py bfd 50 3                       # 50ms tx * 3 detect_mult -> 150ms detect
  python3 tools/arith.py cidr 24                        # /24 subnet -> total & usable host IPs
  python3 tools/arith.py conntrack 50000 120 320        # 50k new flows/s, 120s timeout, 320B/entry
  python3 tools/arith.py pfc 400 100 1200 4224          # 400Gbps, 100m fiber, 1200ns MAC/PHY, 4224B MTU
  python3 tools/arith.py allreduce 1 8 400 5            # 1 GiB data, 8 GPUs, 400 GB/s busbw, 5 us/step
  python3 tools/arith.py alltoall 4096 7168 8 64 400    # 4096 tok, 7168B hidden, top-8, EP=64, 400 Gbps NIC
  python3 tools/arith.py kvtransfer 80 8 128 2 4096 400 # L=80, Hkv=8, dh=128, 2B, S=4096, 400 Gbps NIC
  python3 tools/arith.py ndp 350 3 1.0                  # 350 pps /64 scan, 3x1s -> INCOMPLETE & NS pps
  python3 tools/arith.py nat64 120000 2500 240 70       # 120k active, 2500 cps, 240s, 70% -> ports & IPv4s
  python3 tools/arith.py run 24                         # run calc/24.py --selftest (or `run all`)

Standard library only.
"""

import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

C_VACUUM_KM_S = 299_792.458
DEFAULT_FIBER_N = 1.468  # ITU-T G.652 single-mode silica group index (~204,218 km/s)


def bdp_bytes(bw_gbps, rtt_ms):
    """Bandwidth-delay product in bytes: (bw_gbps * 1e9 / 8) * (rtt_ms / 1e3)."""
    if bw_gbps < 0 or rtt_ms < 0:
        raise ValueError("bandwidth and RTT must be non-negative")
    return bw_gbps * 1e9 / 8.0 * (rtt_ms / 1000.0)


def fiber_delay_ms(km, refractive_index=DEFAULT_FIBER_N):
    """(one_way_ms, rtt_ms) propagation delay in fiber of length `km`."""
    if km < 0 or refractive_index < 1.0:
        raise ValueError("km >= 0 and refractive_index >= 1 required")
    v = C_VACUUM_KM_S / refractive_index
    one_way_ms = (km / v) * 1000.0
    return one_way_ms, 2.0 * one_way_ms


def mtu_efficiency(wire_mtu, encap_bytes, tcp_ip_hdr=40, l2_framing=38):
    """Return (inner_mtu, mss, payload_efficiency) after tunnel encapsulation.

    l2_framing defaults to 38 B on Ethernet wire (14B L2 + 4B FCS + 8B preamble/SFD + 12B IFG).
    """
    inner_mtu = wire_mtu - encap_bytes
    mss = inner_mtu - tcp_ip_hdr
    if mss <= 0:
        raise ValueError("MSS must be positive")
    eff = mss / (wire_mtu + l2_framing)
    return inner_mtu, mss, eff


def serialization_us(pkt_bytes, bw_gbps):
    """Time in microseconds to clock `pkt_bytes` onto a `bw_gbps` link."""
    if pkt_bytes <= 0 or bw_gbps <= 0:
        raise ValueError("packet size and bandwidth must be positive")
    return (pkt_bytes * 8.0) / (bw_gbps * 1000.0)


def mathis_mbps(mss_bytes, rtt_ms, loss_pct):
    """Mathis et al. (CCR 1997) macroscopic TCP throughput upper bound in Mbps (C = 1):
    BW <= (MSS * 8) / (RTT * sqrt(p)).
    """
    p = loss_pct / 100.0
    if mss_bytes <= 0 or rtt_ms <= 0 or not (0.0 < p <= 1.0):
        raise ValueError("mss > 0, rtt > 0, and loss_pct in (0, 100] required")
    bps = (mss_bytes * 8.0) / ((rtt_ms / 1000.0) * math.sqrt(p))
    return bps / 1e6


def initcwnd_bytes(segs, mss_bytes=1460):
    if segs <= 0 or mss_bytes <= 0:
        raise ValueError("segments and MSS must be positive")
    return int(segs) * int(mss_bytes)


def mm1_sojourn(service_time, util_pct):
    rho = util_pct / 100.0
    if service_time < 0 or not (0.0 <= rho < 1.0):
        raise ValueError("service_time >= 0 and utilization in [0, 100) required")
    return service_time / (1.0 - rho)


def microburst_bytes(fan_in, ingress_gbps, egress_gbps, duration_us):
    """Queue growth in bytes when `fan_in` ports burst at `ingress_gbps` into `egress_gbps`."""
    net_gbps = fan_in * ingress_gbps - egress_gbps
    if net_gbps <= 0 or duration_us <= 0:
        return 0.0
    return net_gbps * 1e9 / 8.0 * (duration_us / 1e6)


def appenzeller_buffer_bytes(bw_gbps, rtt_ms, flows):
    """Appenzeller, Keslassy, McKeown (SIGCOMM 2004): B = BDP / sqrt(N)."""
    if flows <= 0:
        raise ValueError("flows must be positive")
    full = bdp_bytes(bw_gbps, rtt_ms)
    return full, full / math.sqrt(flows)


def clos_ports(radix):
    """Non-blocking endpoints in 2-tier Leaf-Spine (k^2 / 2) and 3-tier folded Clos (k^3 / 4)."""
    k = int(radix)
    if k < 2 or k % 2 != 0:
        raise ValueError("radix must be an even integer >= 2")
    two_tier = (k * k) // 2
    three_tier = (k * k * k) // 4
    return two_tier, three_tier


def ecmp_collision_prob(paths, flows):
    """Probability that >= 2 of `flows` uniform random flows hash to the same path among `paths`."""
    m, k = int(paths), int(flows)
    if m <= 0 or k < 0:
        raise ValueError("paths > 0 and flows >= 0 required")
    if k <= 1:
        return 0.0
    if k > m:
        return 1.0
    no_collision = 1.0
    for i in range(k):
        no_collision *= (m - i) / m
    return 1.0 - no_collision


def headroom(zones):
    z = int(zones)
    if z < 2:
        raise ValueError("zones must be >= 2")
    return (z - 1) / z


def dns_failover_s(interval_s, failures, ttl_s):
    if interval_s < 0 or failures < 1 or ttl_s < 0:
        raise ValueError("invalid health check or TTL values")
    return interval_s * failures + ttl_s


def bfd_detect_ms(tx_ms, mult):
    if tx_ms <= 0 or mult < 1:
        raise ValueError("tx_ms > 0 and mult >= 1 required")
    return tx_ms * mult


def cidr_hosts(prefix_len, reserved=4):
    """Total addresses and usable host IPs (default reserved=4 for cloud VPC subnets, 2 for RFC)."""
    p = int(prefix_len)
    if not (0 <= p <= 32):
        raise ValueError("IPv4 prefix must be in 0..32")
    total = 1 << (32 - p)
    usable = max(0, total - int(reserved))
    return total, usable


def conntrack_usage(new_flows_per_s, timeout_s, bytes_per_entry=320):
    """Little's Law on conntrack entries and kernel slab footprint in bytes."""
    if new_flows_per_s < 0 or timeout_s < 0 or bytes_per_entry <= 0:
        raise ValueError("non-negative rates/timeouts and positive entry size required")
    entries = new_flows_per_s * timeout_s
    return entries, entries * bytes_per_entry


def pfc_headroom_bytes(line_gbps, cable_m, device_delay_ns=1200, mtu_bytes=4224):
    """Lossless RoCEv2 per-priority XOFF headroom in bytes:
    in-flight during round-trip cable propagation + NIC/switch MAC/PHY/PFC reaction + 2 * MTU skid.
    """
    if line_gbps <= 0 or cable_m < 0 or device_delay_ns < 0 or mtu_bytes <= 0:
        raise ValueError("invalid PFC parameters")
    _, cable_rtt_ms = fiber_delay_ms(cable_m / 1000.0)
    cable_rtt_ns = cable_rtt_ms * 1e6
    total_ns = cable_rtt_ns + device_delay_ns
    inflight = (line_gbps * total_ns) / 8.0  # Gbps * ns = bits -> /8 = bytes
    return inflight + 2.0 * mtu_bytes


def ring_allreduce_ms(data_gib, gpus, busbw_gbps_bytes, step_lat_us=5.0):
    """Ring AllReduce volume (bytes) and ideal completion time (ms).
    Note: `busbw_gbps_bytes` is NCCL busbw in GB/s (1e9 B/s), matching nccl-tests reporting!
    """
    n = int(gpus)
    if data_gib <= 0 or n < 2 or busbw_gbps_bytes <= 0 or step_lat_us < 0:
        raise ValueError("data_gib > 0, gpus >= 2, busbw > 0 required")
    data_bytes = data_gib * (1024.0**3)
    factor = 2.0 * (n - 1) / n
    moved_bytes = factor * data_bytes
    tx_s = moved_bytes / (busbw_gbps_bytes * 1e9)
    lat_s = 2.0 * (n - 1) * (step_lat_us * 1e-6)
    return moved_bytes, (tx_s + lat_s) * 1000.0


def moe_alltoall_us(tokens_per_gpu, hidden_bytes, topk, ep_ways, nic_gbps):
    """Per-GPU dispatch + combine remote bytes and ideal wire time (us) under uniform routing."""
    ep = int(ep_ways)
    if tokens_per_gpu <= 0 or hidden_bytes <= 0 or topk <= 0 or ep < 2 or nic_gbps <= 0:
        raise ValueError("invalid MoE All-to-All parameters")
    remote_share = (ep - 1) / ep
    one_way_bytes = tokens_per_gpu * topk * hidden_bytes * remote_share
    both_ways_bytes = 2.0 * one_way_bytes  # dispatch + combine
    wire_us = (both_ways_bytes * 8.0) / (nic_gbps * 1000.0)
    return both_ways_bytes, wire_us


def kv_transfer_ms(layers, kv_heads, head_dim, bytes_per_elem, seq_len, nic_gbps):
    """KV cache bytes for one sequence of `seq_len` tokens and ideal wire time (ms) at `nic_gbps`."""
    if min(layers, kv_heads, head_dim, bytes_per_elem, seq_len, nic_gbps) <= 0:
        raise ValueError("all KV transfer parameters must be positive")
    kv_bytes = (
        2
        * int(layers)
        * int(kv_heads)
        * int(head_dim)
        * float(bytes_per_elem)
        * int(seq_len)
    )
    wire_ms = (kv_bytes * 8.0) / (nic_gbps * 1e9) * 1000.0
    return kv_bytes, wire_ms


def ndp_incomplete_entries(scan_pps, mcast_solicit=3, retrans_s=1.0):
    """Little's Law on Linux IPv6 NDP INCOMPLETE neighbor entries and multicast NS pps (RFC 6583)."""
    if scan_pps < 0 or mcast_solicit < 1 or retrans_s <= 0:
        raise ValueError("scan_pps >= 0, mcast_solicit >= 1, retrans_s > 0 required")
    hold_s = mcast_solicit * retrans_s
    return scan_pps * hold_s, scan_pps * mcast_solicit


def nat64_ports(active_conns, churn_cps, tcp_trans_s=240.0, safe_util_pct=70.0):
    """Stateful NAT64 (RFC 6146) port pool demand and required public IPv4 addresses for one hot VIP.

    Uses 64,512 usable dynamic ports (1024..65535) per IPv4 address.
    """
    if (
        active_conns < 0
        or churn_cps < 0
        or tcp_trans_s < 0
        or not (0.0 < safe_util_pct <= 100.0)
    ):
        raise ValueError("invalid NAT64 port sizing parameters")
    usable_per_ip = 64_512
    safe_per_ip = int(usable_per_ip * (safe_util_pct / 100.0))
    lingering = churn_cps * tcp_trans_s
    total_ports = active_conns + lingering
    min_ips = math.ceil(total_ports / usable_per_ip)
    safe_ips = math.ceil(total_ports / safe_per_ip)
    return total_ports, min_ips, safe_ips


def run(cmd, a):
    f = [float(x) for x in a]
    if cmd == "bdp":
        b = bdp_bytes(f[0], f[1])
        return f"BDP {b:,.0f} B ({b / (1024**2):.2f} MiB)"
    if cmd == "fiber":
        ow, rtt = fiber_delay_ms(f[0], f[1] if len(f) > 1 else DEFAULT_FIBER_N)
        return f"one-way {ow:.2f} ms, RTT {rtt:.2f} ms"
    if cmd == "mtu":
        hdr = int(f[2]) if len(f) > 2 else 40
        inner, mss, eff = mtu_efficiency(int(f[0]), int(f[1]), hdr)
        return (
            f"inner MTU {inner} B, TCP MSS {mss} B, wire payload efficiency {eff:.2%}"
        )
    if cmd == "serial":
        return f"serialization {serialization_us(f[0], f[1]):.3f} us"
    if cmd == "mathis":
        return f"Mathis TCP upper bound {mathis_mbps(f[0], f[1], f[2]):.2f} Mbps"
    if cmd == "initcwnd":
        mss = int(f[1]) if len(f) > 1 else 1460
        b = initcwnd_bytes(int(f[0]), mss)
        return f"first-RTT window {b:,} B ({b / 1024:.1f} KiB)"
    if cmd == "mm1":
        return f"mean sojourn {mm1_sojourn(f[0], f[1]):.1f} (unit of S)"
    if cmd == "burst":
        b = microburst_bytes(f[0], f[1], f[2], f[3])
        return f"queue buildup {b:,.0f} B ({b / (1024**2):.2f} MiB)"
    if cmd == "appbuf":
        full, small = appenzeller_buffer_bytes(f[0], f[1], f[2])
        return (
            f"full BDP {full / (1024**2):.2f} MiB, BDP/sqrt(N) {small / 1024:.1f} KiB"
        )
    if cmd == "clos":
        t2, t3 = clos_ports(int(f[0]))
        return f"2-tier Leaf-Spine {t2:,} ports, 3-tier Clos {t3:,} ports (1:1 non-blocking)"
    if cmd == "ecmp":
        return f"P(at least one ECMP collision) = {ecmp_collision_prob(int(f[0]), int(f[1])):.2%}"
    if cmd == "headroom":
        return f"max steady utilization {headroom(int(f[0])):.1%}"
    if cmd == "dnswait":
        s = dns_failover_s(f[0], f[1], f[2])
        return f"compliant failover {s:.0f} s ({s / 60:.2f} min)"
    if cmd == "bfd":
        return f"BFD detection {bfd_detect_ms(f[0], f[1]):.0f} ms"
    if cmd == "cidr":
        res = int(f[1]) if len(f) > 1 else 4
        tot, use = cidr_hosts(int(f[0]), res)
        return f"total {tot:,} IPs, usable {use:,} (reserved {res})"
    if cmd == "conntrack":
        bpe = int(f[2]) if len(f) > 2 else 320
        ent, mem = conntrack_usage(f[0], f[1], bpe)
        return f"entries {ent:,.0f}, slab memory {mem / (1024**2):.1f} MiB"
    if cmd == "pfc":
        delay = f[2] if len(f) > 2 else 1200.0
        mtu = f[3] if len(f) > 3 else 4224.0
        hb = pfc_headroom_bytes(f[0], f[1], delay, mtu)
        return f"per-priority XOFF headroom {hb:,.0f} B ({hb / 1024:.1f} KiB)"
    if cmd == "allreduce":
        lat = f[3] if len(f) > 3 else 5.0
        moved, ms = ring_allreduce_ms(f[0], int(f[1]), f[2], lat)
        return f"ring volume {moved / (1024**3):.3f} GiB, ideal time {ms:.2f} ms"
    if cmd == "alltoall":
        b, us = moe_alltoall_us(f[0], f[1], f[2], int(f[3]), f[4])
        return f"dispatch+combine {b / (1024**2):.2f} MiB/GPU, ideal wire {us / 1000:.2f} ms"
    if cmd == "kvtransfer":
        b, ms = kv_transfer_ms(f[0], f[1], f[2], f[3], f[4], f[5])
        return f"KV cache {b / (1024**2):.2f} MiB, wire transfer {ms:.2f} ms"
    if cmd == "ndp":
        msol = int(f[1]) if len(f) > 1 else 3
        rt = f[2] if len(f) > 2 else 1.0
        inc, ns = ndp_incomplete_entries(f[0], msol, rt)
        return f"INCOMPLETE entries {inc:,.0f}, multicast NS {ns:,.0f} pps"
    if cmd == "nat64":
        tt = f[2] if len(f) > 2 else 240.0
        util = f[3] if len(f) > 3 else 70.0
        ports, min_ip, safe_ip = nat64_ports(f[0], f[1], tt, util)
        return f"total {ports:,.0f} ports, min {min_ip} IPv4s (100%), safe {safe_ip} IPv4s ({util:.0f}%)"
    raise KeyError(cmd)


def run_chapter_script(target="all"):
    """Run one or all chapter calc/NN.py scripts under <repo>/calc/ with --selftest."""
    calc_dir = ROOT / "calc"
    scripts = (
        sorted(calc_dir.glob("[0-9][0-9].py"))
        if target == "all"
        else [calc_dir / f"{int(target):02d}.py"]
    )
    if not scripts:
        raise ValueError("no chapter calc scripts found")
    for p in scripts:
        if not p.is_file():
            raise ValueError(f"not found: {p}")
        subprocess.run([sys.executable, str(p), "--selftest"], check=True)
    return f"ran {len(scripts)} chapter calc script(s) OK"


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    if argv[0] == "run":
        target = argv[1] if len(argv) > 1 else "all"
        try:
            print(run_chapter_script(target))
        except (ValueError, subprocess.CalledProcessError) as e:
            print(f"run failed: {e}")
            return 2
        return 0
    try:
        print(run(argv[0], argv[1:]))
    except KeyError:
        print(f"unknown command {argv[0]!r}\n{__doc__}")
        return 2
    except (IndexError, ValueError, ZeroDivisionError) as e:
        print(f"bad arguments for {argv[0]}: {e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
