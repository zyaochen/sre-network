#!/usr/bin/env python3
"""Reproducible arithmetic for NET-24: Mega-Scale IPv6-Only, Dual-Stack Migration & NAT64/DNS64 SRE.

Models included (pure Python standard library):
  1. ipv4_exhaustion_and_dualstack_overhead() -- RFC 1918 10.0.0.0/8 exhaustion across multi-cluster
                                                 10,000-node Kubernetes fleets, node CIDR fragmentation,
                                                 cloud ENI IPv4 vs IPv6 /80 prefix density, Dual-Stack
                                                 2x control-plane / iptables / eBPF map tax, and IPv6
                                                 1280 B min-MTU MSS & PPS penalty.
  2. ndp_table_overflow_and_scan_amplification() -- Linux IPv6 neighbor cache gc_thresh1/2/3 (128/512/1024)
                                                    overflow thresholds, RFC 6583 on-link /64 scan
                                                    amplification (Little's Law INCOMPLETE exhaustion),
                                                    kernel slab / unres_qlen memory, and SLAAC DAD latency.
  3. happy_eyeballs_v2_masking_and_p99_shift()   -- RFC 8305 Happy Eyeballs v2 (250 ms connection attempt
                                                    delay) single-stack outage masking, P50/P95/P99
                                                    tail-latency cliff, IPv4 failover traffic surge, and
                                                    post-handshake ICMPv6 PTB blackhole non-fallback.
  4. nat64_port_pool_and_gateway_sizing()        -- RFC 6146 Stateful NAT64 port pool sizing under
                                                    active + TIME_WAIT/TCP_TRANS churn, port exhaustion
                                                    ratio, HTTP/2 pooling & timeout tuning savings,
                                                    3-AZ gateway pool sizing, and DNS64 query overhead.
"""

import argparse
import json
import math
import sys

# ---------------------------------------------------------------------------
# Model 1: RFC 1918 Address Exhaustion & Dual-Stack vs IPv6-Only Overhead
# ---------------------------------------------------------------------------


def ipv4_exhaustion_and_dualstack_overhead():
    """Quantify RFC 1918 exhaustion and Dual-Stack vs IPv6-only table/MTU overhead (illustrative)."""
    rfc1918_10_8 = 1 << 24  # 16,777,216 IPs in 10.0.0.0/8
    nodes_per_cluster = 10_000
    pod_cidr_prefix = 24
    ips_per_node_24 = 1 << (32 - pod_cidr_prefix)  # 256
    avg_pods_per_node = 64

    # Raw Pod IPs per 10k-node cluster vs power-of-2 CIDR allocation (/10 = 4,194,304)
    raw_pod_ips_cluster = nodes_per_cluster * ips_per_node_24  # 2,560,000
    aligned_cluster_cidr_prefix = 10
    aligned_pod_ips_cluster = 1 << (32 - aligned_cluster_cidr_prefix)  # 4,194,304
    max_flat_clusters_in_10_8 = rfc1918_10_8 // aligned_pod_ips_cluster  # 4 clusters
    eight_clusters_ips = 8 * aligned_pod_ips_cluster  # 33,554,432 (2.0x of 10.0.0.0/8)
    node_cidr_util_pct = (avg_pods_per_node / ips_per_node_24) * 100.0  # 25.0%
    cluster_cidr_util_pct = (
        (nodes_per_cluster * avg_pods_per_node) / aligned_pod_ips_cluster
    ) * 100.0  # 15.26%

    # Cloud ENI density example (e.g., 16 vCPU instance: 8 ENIs, 30 IPv4s/ENI -> 8*(30-1)+2 = 234 pods)
    enis_per_node = 8
    ipv4_per_eni = 30
    aws_eni_ipv4_max_pods = enis_per_node * (ipv4_per_eni - 1) + 2  # 234
    ipv6_prefix_80_ips = 1 << (128 - 80)  # 2^48 = 281,474,976,710,656 per /80 prefix

    # IPv6 hierarchy: /32 org block -> 65,536 /48 clusters -> each /48 has 65,536 /64 node subnets
    clusters_per_v6_32 = 1 << (48 - 32)  # 65,536
    nodes_per_v6_48 = 1 << (64 - 48)  # 65,536

    # Control-plane & Data-plane table comparison (10,000 nodes / 200,000 Pods / 5,000 Services)
    services = 5_000
    ep_per_svc = 40
    total_endpoints = services * ep_per_svc  # 200,000
    slices_single = services  # 40 <= 100 endpoints per EndpointSlice -> 5,000 slices
    slices_dual = slices_single * 2  # 10,000 slices (separate IPv4 + IPv6 AddressType)
    endpoints_dual = total_endpoints * 2  # 400,000 endpoint entries

    # kube-proxy iptables rule count (~3 rules/Service + ~2 rules/Endpoint)
    iptables_single = services * 3 + total_endpoints * 2  # 415,000
    iptables_dual = iptables_single * 2  # 830,000 (iptables + ip6tables)

    # Per-node conntrack & eBPF map footprint (500,000 active flows/node, 320 B/entry)
    active_flows_single = 500_000
    active_flows_dual = int(
        active_flows_single * 1.50
    )  # 750,000 (dual health checks + HE probes + dual VIPs)
    ct_bytes_per_entry = 320
    ct_mib_single = (active_flows_single * ct_bytes_per_entry) / (1024**2)  # 152.59 MiB
    ct_mib_dual = (active_flows_dual * ct_bytes_per_entry) / (1024**2)  # 228.88 MiB
    ebpf_map_mb_single = (
        128.0  # Illustrative Cilium LB+CT+Policy map allocation per family
    )
    ebpf_map_mb_dual = ebpf_map_mb_single * 2.0  # 256.0 MiB (v4 + v6 dual map sets)

    # MTU, MSS & PPS overhead on 10 Gbps bulk stream (L2 framing = 38 B on wire)
    l2_framing = 38
    wire_gbps = 10.0
    bulk_bytes_per_s = wire_gbps * 1e9 / 8.0  # 1,250,000,000 B/s

    def mtu_profile(mtu, ip_hdr):
        mss = mtu - ip_hdr - 20  # TCP 20 B
        eff_pct = (mss / (mtu + l2_framing)) * 100.0
        pps = bulk_bytes_per_s / mss
        return {
            "mtu": mtu,
            "ip_hdr": ip_hdr,
            "mss": mss,
            "wire_eff_pct": round(eff_pct, 2),
            "pps_at_10g": round(pps, 1),
        }

    p_v4_1500 = mtu_profile(1500, 20)
    p_v6_1500 = mtu_profile(1500, 40)
    p_v6_1280 = mtu_profile(1280, 40)
    pps_increase_1280_vs_1500_v6_pct = (
        p_v6_1280["pps_at_10g"] / p_v6_1500["pps_at_10g"] - 1.0
    ) * 100.0
    pps_increase_1280_vs_1500_v4_pct = (
        p_v6_1280["pps_at_10g"] / p_v4_1500["pps_at_10g"] - 1.0
    ) * 100.0

    return {
        "rfc1918_exhaustion": {
            "rfc1918_10_8_total": rfc1918_10_8,
            "nodes_per_cluster": nodes_per_cluster,
            "ips_per_node_slash24": ips_per_node_24,
            "raw_pod_ips_per_cluster": raw_pod_ips_cluster,
            "aligned_cluster_cidr_slash10": aligned_pod_ips_cluster,
            "max_flat_clusters_in_10_8": max_flat_clusters_in_10_8,
            "eight_clusters_demand": eight_clusters_ips,
            "eight_clusters_vs_10_8_ratio": round(eight_clusters_ips / rfc1918_10_8, 2),
            "node_cidr_util_at_64_pods_pct": round(node_cidr_util_pct, 2),
            "cluster_slash10_util_pct": round(cluster_cidr_util_pct, 2),
            "aws_eni_ipv4_max_pods_16vcpu": aws_eni_ipv4_max_pods,
            "ipv6_slash80_ips_per_eni": ipv6_prefix_80_ips,
            "ipv6_slash48_clusters_in_slash32": clusters_per_v6_32,
            "ipv6_slash64_nodes_in_slash48": nodes_per_v6_48,
        },
        "control_and_dataplane_tax": {
            "services": services,
            "total_endpoints_single": total_endpoints,
            "endpoint_slices_single": slices_single,
            "endpoint_slices_dual": slices_dual,
            "endpoint_entries_dual": endpoints_dual,
            "iptables_rules_single": iptables_single,
            "iptables_rules_dual": iptables_dual,
            "conntrack_entries_single": active_flows_single,
            "conntrack_entries_dual": active_flows_dual,
            "conntrack_mib_single": round(ct_mib_single, 2),
            "conntrack_mib_dual": round(ct_mib_dual, 2),
            "ebpf_maps_mib_single": ebpf_map_mb_single,
            "ebpf_maps_mib_dual": ebpf_map_mb_dual,
        },
        "mtu_and_pps": {
            "ipv4_1500": p_v4_1500,
            "ipv6_1500": p_v6_1500,
            "ipv6_1280_min_mtu": p_v6_1280,
            "pps_penalty_1280_vs_v6_1500_pct": round(
                pps_increase_1280_vs_1500_v6_pct, 2
            ),
            "pps_penalty_1280_vs_v4_1500_pct": round(
                pps_increase_1280_vs_1500_v4_pct, 2
            ),
        },
    }


# ---------------------------------------------------------------------------
# Model 2: Linux IPv6 NDP Neighbor Cache Overflow & RFC 6583 Scan Amplification
# ---------------------------------------------------------------------------


def ndp_table_overflow_and_scan_amplification():
    """Model Linux gc_thresh1/2/3 overflow, RFC 6583 /64 scan exhaustion, and SLAAC DAD delay."""
    gc_thresh1_default = 128
    gc_thresh2_default = 512
    gc_thresh3_default = 1_024
    gc_thresh3_tuned = 8_192

    mcast_solicit_default = 3
    retrans_time_s = 1.0
    incomplete_hold_s = mcast_solicit_default * retrans_time_s  # 3.0 s

    # Minimum scan rate to saturate default gc_thresh3 = 1,024 in steady state: 1024 / 3.0 = 341.33 pps
    min_pps_overflow_default = math.ceil(
        gc_thresh3_default / incomplete_hold_s
    )  # 342 pps
    # Scan rate sweep (packets/s to random non-existent addresses in an on-link /64)
    scan_rates_pps = [100, 350, 500, 1_500, 3_000]
    probe_pkt_bytes = 86  # 14 B L2 + 40 B IPv6 + 32 B ICMPv6/TCP SYN
    scan_rows = []
    for pps in scan_rates_pps:
        incomplete_entries = int(pps * incomplete_hold_s)
        ns_pps = pps * mcast_solicit_default
        probe_kbps = (pps * probe_pkt_bytes * 8.0) / 1e3
        time_to_hit_1024_s = (
            round(gc_thresh3_default / pps, 2)
            if incomplete_entries > gc_thresh3_default
            else None
        )
        overflows_default = incomplete_entries > gc_thresh3_default
        overflows_tuned_8192 = incomplete_entries > gc_thresh3_tuned
        scan_rows.append(
            {
                "scan_pps": pps,
                "probe_bandwidth_kbps": round(probe_kbps, 1),
                "concurrent_incomplete_entries": incomplete_entries,
                "multicast_ns_pps": ns_pps,
                "time_to_overflow_1024_s": time_to_hit_1024_s,
                "overflows_default_1024": overflows_default,
                "overflows_tuned_8192": overflows_tuned_8192,
            }
        )

    # Memory footprint: base struct neighbour (~512 B) + tightened queued unresolved skbs (3 pkts * 1500 B = 4.5 KiB)
    # Note: Linux 3.3+ deprecated unres_qlen (default 101 pkts) in favor of unres_qlen_bytes (default ~208 KiB).
    neigh_struct_bytes = 512
    unres_queued_bytes_per_entry = 3 * 1_500  # 4,500 B
    base_mib_8192 = (gc_thresh3_tuned * neigh_struct_bytes) / (1024**2)  # 4.00 MiB
    queued_mib_8192 = (
        gc_thresh3_tuned * (neigh_struct_bytes + unres_queued_bytes_per_entry)
    ) / (1024**2)

    # Large L2 domain peer overflow (e.g., 1,600 active IPv6 peers on flat L2 with default gc_thresh3=1024)
    l2_peers = 1_600
    l2_eviction_pressure_pct = (
        (l2_peers - gc_thresh3_default) / l2_peers
    ) * 100.0  # 36.0%

    # SLAAC DAD startup latency (RFC 4862: dad_transmits=1 * retrans_time=1000ms)
    dad_default_ms = 1_000
    dad_nodad_ms = 0
    pod_startup_baseline_ms = 500
    pod_startup_with_dad_ms = (
        pod_startup_baseline_ms + dad_default_ms
    )  # 1,500 ms (3.0x)

    return {
        "linux_defaults": {
            "gc_thresh1": gc_thresh1_default,
            "gc_thresh2": gc_thresh2_default,
            "gc_thresh3": gc_thresh3_default,
            "mcast_solicit": mcast_solicit_default,
            "retrans_time_s": retrans_time_s,
            "incomplete_hold_s": incomplete_hold_s,
            "min_scan_pps_to_overflow_1024": min_pps_overflow_default,
        },
        "scan_amplification_sweep": scan_rows,
        "memory_at_tuned_8192": {
            "gc_thresh3_tuned": gc_thresh3_tuned,
            "base_struct_mib": round(base_mib_8192, 2),
            "worst_case_with_unres_qlen_mib": round(queued_mib_8192, 2),
        },
        "flat_l2_overflow_example": {
            "active_peers": l2_peers,
            "default_gc_thresh3": gc_thresh3_default,
            "unfit_working_set_pct": round(l2_eviction_pressure_pct, 2),
        },
        "slaac_dad_pod_startup": {
            "baseline_netns_ready_ms": pod_startup_baseline_ms,
            "default_dad_delay_ms": dad_default_ms,
            "total_ready_with_dad_ms": pod_startup_with_dad_ms,
            "nodad_delay_ms": dad_nodad_ms,
            "slowdown_factor_x": round(
                pod_startup_with_dad_ms / pod_startup_baseline_ms, 2
            ),
        },
    }


# ---------------------------------------------------------------------------
# Model 3: Happy Eyeballs v2 (RFC 8305) Masking, P99 Shift & PTB Blackhole
# ---------------------------------------------------------------------------


def happy_eyeballs_v2_masking_and_p99_shift():
    """Model RFC 8305 250 ms fallback latency shift, IPv4 surge, and post-handshake PTB stall."""
    he_resolution_delay_ms = 50
    he_cad_ms = 250  # RFC 8305 recommended Connection Attempt Delay
    serial_connect_timeout_ms = 3_000  # Legacy client without Happy Eyeballs

    rtt_ms = 20.0
    healthy_connect_ms = 2 * rtt_ms  # TCP 3WHS (1 RTT) + TLS 1.3 (1 RTT) = 40 ms
    app_work_ms = 10.0
    healthy_p50_ms = healthy_connect_ms + app_work_ms  # 50 ms
    healthy_p95_ms = 70.0
    healthy_p99_ms = 80.0

    he_fallback_connect_ms = he_cad_ms + healthy_connect_ms  # 290 ms (+625% vs 40 ms)
    he_fallback_rpc_ms = he_cad_ms + healthy_p50_ms  # 300 ms (+500% vs 50 ms)
    serial_fallback_rpc_ms = serial_connect_timeout_ms + healthy_p50_ms  # 3,050 ms

    # Sweep IPv6 blackhole failure fraction f across dual-stack requests
    # Exact analytical mixture quantiles for clean two-state model:
    # (1-f) healthy requests (P50=50, P95=70, P99=80); f failed-v6 requests shifted to 300 ms
    failure_rates_pct = [0.0, 0.5, 1.0, 5.0, 20.0, 50.0, 100.0]
    sweep_rows = []
    for f_pct in failure_rates_pct:
        f = f_pct / 100.0
        mean_connect = (1.0 - f) * healthy_connect_ms + f * he_fallback_connect_ms
        mean_rpc = (1.0 - f) * healthy_p50_ms + f * he_fallback_rpc_ms
        # Quantiles: if failure fraction f >= (1 - q), the q-th percentile lands in the fallback cluster (300 ms)
        p50 = he_fallback_rpc_ms if f >= 0.50 else healthy_p50_ms
        p95 = he_fallback_rpc_ms if f >= 0.05 else healthy_p95_ms
        p99 = he_fallback_rpc_ms if f >= 0.01 else healthy_p99_ms
        sweep_rows.append(
            {
                "v6_fail_pct": f_pct,
                "http_success_rate_pct": 100.0,  # Completely masked by Happy Eyeballs!
                "mean_connect_ms": round(mean_connect, 1),
                "mean_rpc_ms": round(mean_rpc, 1),
                "p50_ms": p50,
                "p95_ms": p95,
                "p99_ms": p99,
                "p99_inflation_vs_baseline_pct": round(
                    (p99 / healthy_p99_ms - 1.0) * 100.0, 2
                ),
            }
        )

    # IPv4 capacity surge when IPv6 silently fails on a dual-stack service (80% v6 / 20% v4 steady split)
    v6_steady_share_pct = 80.0
    v4_steady_share_pct = 20.0
    v4_surge_factor_x = (
        100.0 / v4_steady_share_pct
    )  # 5.0x instant load spike on IPv4 path

    # Post-handshake ICMPv6 PTB blackhole: RFC 6298 1 s min-RTO backoff 1 + 2 + 4 + 8 = 15 s (4 retransmits)
    # 5 retransmits: 1 + 2 + 4 + 8 + 16 = 31 s (Linux TCP_RTO_MIN=200 ms reaches ~14-30 s in 6-7 retries)
    ptb_rto_4_s = 1 + 2 + 4 + 8  # 15 s
    ptb_rto_5_s = 1 + 2 + 4 + 8 + 16  # 31 s

    return {
        "rfc8305_parameters": {
            "resolution_delay_ms": he_resolution_delay_ms,
            "connection_attempt_delay_ms": he_cad_ms,
            "healthy_connect_ms": healthy_connect_ms,
            "he_fallback_connect_ms": he_fallback_connect_ms,
            "connect_inflation_pct": round(
                (he_fallback_connect_ms / healthy_connect_ms - 1.0) * 100.0, 2
            ),
            "he_fallback_rpc_ms": he_fallback_rpc_ms,
            "serial_timeout_ms": serial_connect_timeout_ms,
            "serial_fallback_rpc_ms": serial_fallback_rpc_ms,
        },
        "outage_masking_sweep": sweep_rows,
        "ipv4_failover_surge": {
            "steady_v6_share_pct": v6_steady_share_pct,
            "steady_v4_share_pct": v4_steady_share_pct,
            "v4_load_multiplier_on_v6_blackout_x": v4_surge_factor_x,
        },
        "post_handshake_ptb_blackhole": {
            "syn_succeeds_ms": rtt_ms,
            "rto_stall_4_retries_s": ptb_rto_4_s,
            "rto_stall_5_retries_s": ptb_rto_5_s,
            "he_can_fallback_after_established": False,
        },
    }


# ---------------------------------------------------------------------------
# Model 4: Stateful NAT64 (RFC 6146) Port Pool, Gateway Sizing & DNS64 Overhead
# ---------------------------------------------------------------------------


def nat64_port_pool_and_gateway_sizing():
    """Size NAT64 IPv4 port pool under RFC 6146 TCP_TRANS churn and 3-AZ gateway capacity."""
    usable_ports_per_ipv4 = 64_512  # Dynamic ports 1024..65535
    safe_port_util = 0.70
    safe_ports_per_ipv4 = int(usable_ports_per_ipv4 * safe_port_util)  # 45,158

    # Single hot IPv4-only external SaaS VIP (e.g., payment/storage API on port 443)
    active_conns_hot_vip = 120_000
    churn_short_lived_cps = 2_500  # New short-lived TCP connections/s
    rfc6146_tcp_trans_s = 240  # RFC 6146 Section 3.5.2.2 default TCP_TRANS = 4 min
    tuned_tcp_trans_s = 60  # Aligned with Linux TIME_WAIT = 60 s
    pooled_h2_cps = 500  # 5x churn reduction via HTTP/2 / Keep-Alive pooling

    def size_vip_pool(active, cps, hold_s):
        lingering = cps * hold_s
        total_ports = active + lingering
        raw_ips = math.ceil(total_ports / usable_ports_per_ipv4)
        safe_ips = math.ceil(total_ports / safe_ports_per_ipv4)
        return {
            "active_conns": active,
            "churn_cps": cps,
            "hold_timeout_s": hold_s,
            "lingering_ports": lingering,
            "total_ports_required": total_ports,
            "min_ipv4_at_100pct": raw_ips,
            "safe_ipv4_at_70pct": safe_ips,
        }

    s_baseline = size_vip_pool(
        active_conns_hot_vip, churn_short_lived_cps, rfc6146_tcp_trans_s
    )
    s_tuned_timeout = size_vip_pool(
        active_conns_hot_vip, churn_short_lived_cps, tuned_tcp_trans_s
    )
    s_pooled_and_tuned = size_vip_pool(
        active_conns_hot_vip, pooled_h2_cps, tuned_tcp_trans_s
    )

    # Under-provisioned 4-IPv4 pool failure check against baseline
    underprov_ips = 4
    underprov_capacity = underprov_ips * usable_ports_per_ipv4  # 258,048 ports
    oversubscription_x = round(
        s_baseline["total_ports_required"] / underprov_capacity, 2
    )  # 2.79x
    ips_saved_pct = round(
        (
            1.0
            - s_pooled_and_tuned["safe_ipv4_at_70pct"]
            / s_baseline["safe_ipv4_at_70pct"]
        )
        * 100.0,
        2,
    )

    # Cluster-wide NAT64 gateway pool sizing (40 Gbps / 6.0 Mpps egress, 3,000,000 sessions, 3 AZs)
    egress_gbps = 40.0
    egress_mpps = 6.0
    gw_safe_gbps = 10.0  # 16 vCPU software/XDP NAT64 instance safe capacity
    gw_safe_mpps = 1.5
    active_gws_needed = max(
        math.ceil(egress_gbps / gw_safe_gbps), math.ceil(egress_mpps / gw_safe_mpps)
    )  # 4
    azs = 3
    # Survive full 1-AZ loss: remaining (azs - 1) = 2 AZs must hold >= active_gws_needed (4) -> 2 GWs/AZ = 6 total
    gws_per_az = math.ceil(active_gws_needed / (azs - 1))  # 2
    total_gws_3az = gws_per_az * azs  # 6
    steady_gbps_per_gw = round(egress_gbps / total_gws_3az, 2)  # 6.67 Gbps
    failover_gbps_per_gw = round(
        egress_gbps / (total_gws_3az - gws_per_az), 2
    )  # 10.00 Gbps

    # Session + BIB memory footprint (3,000,000 total sessions, ~512 B/session)
    total_sessions = 3_000_000
    bytes_per_session = 512
    total_session_gib = (total_sessions * bytes_per_session) / (1024**3)  # 1.43 GiB
    per_gw_sharded_mib = (total_sessions / total_gws_3az * bytes_per_session) / (
        1024**2
    )  # 244.14 MiB

    # DNS64 (RFC 6147) upstream query amplification for IPv4-only external domains
    # Lookup flow: AAAA -> NODATA (1), then A -> IPv4 (1) -> synthesize 64:ff9b::/96 (2.0x uncached upstream queries)
    dns64_uncached_qps_v4_only = 20_000
    dns64_upstream_qps = dns64_uncached_qps_v4_only * 2  # 40,000

    return {
        "port_pool_constants": {
            "usable_ports_per_ipv4": usable_ports_per_ipv4,
            "safe_port_util_pct": int(safe_port_util * 100),
            "safe_ports_per_ipv4": safe_ports_per_ipv4,
        },
        "hot_vip_scenarios": {
            "baseline_rfc6146_240s": s_baseline,
            "tuned_timeout_60s": s_tuned_timeout,
            "http2_pooled_and_60s": s_pooled_and_tuned,
            "underprov_4_ipv4_capacity": underprov_capacity,
            "underprov_4_ipv4_oversub_x": oversubscription_x,
            "ipv4_pool_reduction_pct": ips_saved_pct,
        },
        "gateway_cluster_sizing": {
            "egress_gbps": egress_gbps,
            "egress_mpps": egress_mpps,
            "gw_safe_gbps": gw_safe_gbps,
            "gw_safe_mpps": gw_safe_mpps,
            "min_active_gws": active_gws_needed,
            "azs": azs,
            "gws_per_az": gws_per_az,
            "total_gws_3az_ha": total_gws_3az,
            "steady_gbps_per_gw": steady_gbps_per_gw,
            "az_loss_gbps_per_gw": failover_gbps_per_gw,
            "total_sessions": total_sessions,
            "total_session_table_gib": round(total_session_gib, 2),
            "sharded_session_mib_per_gw": round(per_gw_sharded_mib, 2),
        },
        "dns64_overhead": {
            "prefix": "64:ff9b::/96",
            "v4_only_miss_qps": dns64_uncached_qps_v4_only,
            "upstream_queries_qps": dns64_upstream_qps,
            "upstream_amp_factor_x": 2.0,
        },
    }


def run_all():
    return {
        "model1_ipv4_exhaustion_dualstack": ipv4_exhaustion_and_dualstack_overhead(),
        "model2_ndp_overflow_and_scan": ndp_table_overflow_and_scan_amplification(),
        "model3_happy_eyeballs_v2": happy_eyeballs_v2_masking_and_p99_shift(),
        "model4_nat64_dns64_sizing": nat64_port_pool_and_gateway_sizing(),
    }


def selftest():
    data = run_all()

    m1 = data["model1_ipv4_exhaustion_dualstack"]
    ex = m1["rfc1918_exhaustion"]
    assert ex["rfc1918_10_8_total"] == 16_777_216
    assert ex["raw_pod_ips_per_cluster"] == 2_560_000
    assert ex["aligned_cluster_cidr_slash10"] == 4_194_304
    assert ex["max_flat_clusters_in_10_8"] == 4
    assert ex["eight_clusters_vs_10_8_ratio"] == 2.0
    assert ex["node_cidr_util_at_64_pods_pct"] == 25.0
    assert ex["cluster_slash10_util_pct"] == 15.26
    assert ex["aws_eni_ipv4_max_pods_16vcpu"] == 234
    tax = m1["control_and_dataplane_tax"]
    assert (
        tax["endpoint_slices_single"] == 5_000 and tax["endpoint_slices_dual"] == 10_000
    )
    assert (
        tax["iptables_rules_single"] == 415_000
        and tax["iptables_rules_dual"] == 830_000
    )
    assert tax["conntrack_mib_single"] == 152.59 and tax["conntrack_mib_dual"] == 228.88
    mtu = m1["mtu_and_pps"]
    assert mtu["ipv4_1500"]["mss"] == 1460 and mtu["ipv4_1500"]["wire_eff_pct"] == 94.93
    assert mtu["ipv6_1500"]["mss"] == 1440 and mtu["ipv6_1500"]["wire_eff_pct"] == 93.63
    assert (
        mtu["ipv6_1280_min_mtu"]["mss"] == 1220
        and mtu["ipv6_1280_min_mtu"]["wire_eff_pct"] == 92.56
    )
    assert mtu["pps_penalty_1280_vs_v6_1500_pct"] == 18.03
    assert mtu["pps_penalty_1280_vs_v4_1500_pct"] == 19.67

    m2 = data["model2_ndp_overflow_and_scan"]
    assert m2["linux_defaults"]["gc_thresh3"] == 1_024
    assert m2["linux_defaults"]["min_scan_pps_to_overflow_1024"] == 342
    sc = {r["scan_pps"]: r for r in m2["scan_amplification_sweep"]}
    assert sc[350]["concurrent_incomplete_entries"] == 1_050
    assert sc[350]["multicast_ns_pps"] == 1_050
    assert sc[350]["time_to_overflow_1024_s"] == 2.93
    assert sc[350]["overflows_default_1024"] is True
    assert sc[3_000]["concurrent_incomplete_entries"] == 9_000
    assert sc[3_000]["overflows_tuned_8192"] is True
    assert m2["memory_at_tuned_8192"]["base_struct_mib"] == 4.0
    assert m2["flat_l2_overflow_example"]["unfit_working_set_pct"] == 36.0
    assert m2["slaac_dad_pod_startup"]["total_ready_with_dad_ms"] == 1_500
    assert m2["slaac_dad_pod_startup"]["slowdown_factor_x"] == 3.0

    m3 = data["model3_happy_eyeballs_v2"]
    assert m3["rfc8305_parameters"]["he_fallback_connect_ms"] == 290.0
    assert m3["rfc8305_parameters"]["connect_inflation_pct"] == 625.0
    sw = {r["v6_fail_pct"]: r for r in m3["outage_masking_sweep"]}
    assert sw[0.5]["p99_ms"] == 80.0
    assert (
        sw[1.0]["p99_ms"] == 300.0 and sw[1.0]["p99_inflation_vs_baseline_pct"] == 275.0
    )
    assert sw[5.0]["p95_ms"] == 300.0 and sw[5.0]["p50_ms"] == 50.0
    assert (
        sw[100.0]["http_success_rate_pct"] == 100.0
        and sw[100.0]["mean_connect_ms"] == 290.0
    )
    assert m3["ipv4_failover_surge"]["v4_load_multiplier_on_v6_blackout_x"] == 5.0
    assert m3["post_handshake_ptb_blackhole"]["rto_stall_4_retries_s"] == 15
    assert m3["post_handshake_ptb_blackhole"]["rto_stall_5_retries_s"] == 31

    m4 = data["model4_nat64_dns64_sizing"]
    hv = m4["hot_vip_scenarios"]
    assert hv["baseline_rfc6146_240s"]["lingering_ports"] == 600_000
    assert hv["baseline_rfc6146_240s"]["total_ports_required"] == 720_000
    assert hv["baseline_rfc6146_240s"]["safe_ipv4_at_70pct"] == 16
    assert hv["underprov_4_ipv4_oversub_x"] == 2.79
    assert hv["tuned_timeout_60s"]["total_ports_required"] == 270_000
    assert hv["tuned_timeout_60s"]["safe_ipv4_at_70pct"] == 6
    assert hv["http2_pooled_and_60s"]["total_ports_required"] == 150_000
    assert hv["http2_pooled_and_60s"]["safe_ipv4_at_70pct"] == 4
    assert hv["ipv4_pool_reduction_pct"] == 75.0
    gw = m4["gateway_cluster_sizing"]
    assert gw["total_gws_3az_ha"] == 6
    assert gw["steady_gbps_per_gw"] == 6.67
    assert gw["az_loss_gbps_per_gw"] == 10.0
    assert gw["total_session_table_gib"] == 1.43
    assert gw["sharded_session_mib_per_gw"] == 244.14

    print("SELFTEST PASS: all 4 NET-24 models verified.")


def print_text_report(data):
    m1 = data["model1_ipv4_exhaustion_dualstack"]
    ex = m1["rfc1918_exhaustion"]
    tax = m1["control_and_dataplane_tax"]
    mtu = m1["mtu_and_pps"]
    print("=== MODEL 1: RFC 1918 EXHAUSTION & DUAL-STACK VS IPV6-ONLY OVERHEAD ===")
    print(
        f"  10.0.0.0/8 = {ex['rfc1918_10_8_total']:,} IPs | 10k-node cluster (/24/node): "
        f"raw={ex['raw_pod_ips_per_cluster']:,}, aligned /10={ex['aligned_cluster_cidr_slash10']:,} "
        f"-> max {ex['max_flat_clusters_in_10_8']} flat clusters (8 clusters = {ex['eight_clusters_vs_10_8_ratio']}x 10/8)"
    )
    print(
        f"  Fragmentation @ 64 Pods/node: node /24 util={ex['node_cidr_util_at_64_pods_pct']}%, "
        f"cluster /10 util={ex['cluster_slash10_util_pct']}% | Cloud 16vCPU ENI IPv4 cap={ex['aws_eni_ipv4_max_pods_16vcpu']} Pods"
    )
    print(
        f"  Dual-Stack tax (5k Svc / 200k EP): EndpointSlices {tax['endpoint_slices_single']:,}->{tax['endpoint_slices_dual']:,}, "
        f"iptables {tax['iptables_rules_single']:,}->{tax['iptables_rules_dual']:,}, "
        f"conntrack {tax['conntrack_mib_single']}->{tax['conntrack_mib_dual']} MiB, "
        f"eBPF maps {tax['ebpf_maps_mib_single']}->{tax['ebpf_maps_mib_dual']} MiB"
    )
    print(
        f"  MTU/MSS: IPv4 1500B->MSS {mtu['ipv4_1500']['mss']}B ({mtu['ipv4_1500']['wire_eff_pct']}%), "
        f"IPv6 1500B->MSS {mtu['ipv6_1500']['mss']}B ({mtu['ipv6_1500']['wire_eff_pct']}%), "
        f"IPv6 1280B->MSS {mtu['ipv6_1280_min_mtu']['mss']}B (+{mtu['pps_penalty_1280_vs_v6_1500_pct']}% PPS vs v6-1500)"
    )

    m2 = data["model2_ndp_overflow_and_scan"]
    print(
        "\n=== MODEL 2: LINUX NDP gc_thresh OVERFLOW & RFC 6583 /64 SCAN AMPLIFICATION ==="
    )
    print(
        f"  Defaults: gc_thresh1/2/3 = {m2['linux_defaults']['gc_thresh1']}/{m2['linux_defaults']['gc_thresh2']}/"
        f"{m2['linux_defaults']['gc_thresh3']} | INCOMPLETE hold={m2['linux_defaults']['incomplete_hold_s']}s -> "
        f"overflows at >= {m2['linux_defaults']['min_scan_pps_to_overflow_1024']} pps"
    )
    for r in m2["scan_amplification_sweep"]:
        t_str = (
            f"{r['time_to_overflow_1024_s']}s"
            if r["time_to_overflow_1024_s"] is not None
            else "safe"
        )
        print(
            f"  Scan {r['scan_pps']:5,d} pps ({r['probe_bandwidth_kbps']:6.1f} Kbps): "
            f"INCOMPLETE={r['concurrent_incomplete_entries']:5,d}, NS={r['multicast_ns_pps']:5,d} pps, "
            f"hit-1024={t_str}, >8192={r['overflows_tuned_8192']}"
        )
    mem = m2["memory_at_tuned_8192"]
    print(
        f"  Tuned gc_thresh3={mem['gc_thresh3_tuned']}: base slab={mem['base_struct_mib']} MiB, "
        f"worst-case queued={mem['worst_case_with_unres_qlen_mib']} MiB | "
        f"SLAAC DAD Pod ready: {m2['slaac_dad_pod_startup']['baseline_netns_ready_ms']}ms -> "
        f"{m2['slaac_dad_pod_startup']['total_ready_with_dad_ms']}ms ({m2['slaac_dad_pod_startup']['slowdown_factor_x']}x)"
    )

    m3 = data["model3_happy_eyeballs_v2"]
    print("\n=== MODEL 3: HAPPY EYEBALLS V2 (RFC 8305) OUTAGE MASKING & P99 CLIFF ===")
    hp = m3["rfc8305_parameters"]
    print(
        f"  CAD={hp['connection_attempt_delay_ms']}ms: connect {hp['healthy_connect_ms']}ms -> {hp['he_fallback_connect_ms']}ms "
        f"(+{hp['connect_inflation_pct']}%), legacy serial={hp['serial_fallback_rpc_ms']}ms | "
        f"100% v6 blackout -> {m3['ipv4_failover_surge']['v4_load_multiplier_on_v6_blackout_x']}x IPv4 surge"
    )
    for r in m3["outage_masking_sweep"]:
        print(
            f"  v6_fail={r['v6_fail_pct']:5.1f}%: success={r['http_success_rate_pct']:5.1f}%, "
            f"mean_conn={r['mean_connect_ms']:5.1f}ms, P50={r['p50_ms']:5.1f}ms, "
            f"P95={r['p95_ms']:5.1f}ms, P99={r['p99_ms']:5.1f}ms (+{r['p99_inflation_vs_baseline_pct']}%)"
        )

    m4 = data["model4_nat64_dns64_sizing"]
    hv = m4["hot_vip_scenarios"]
    gw = m4["gateway_cluster_sizing"]
    print(
        "\n=== MODEL 4: STATEFUL NAT64 (RFC 6146) PORT POOL & 3-AZ GATEWAY SIZING ==="
    )
    for name, label in (
        ("baseline_rfc6146_240s", "Baseline (2,500 cps, TCP_TRANS=240s)"),
        ("tuned_timeout_60s", "Tuned timeout (2,500 cps, 60s)      "),
        ("http2_pooled_and_60s", "HTTP/2 pooled (500 cps, 60s)        "),
    ):
        s = hv[name]
        print(
            f"  {label}: active={s['active_conns']:,} + linger={s['lingering_ports']:,} = "
            f"{s['total_ports_required']:,} ports -> {s['safe_ipv4_at_70pct']} IPv4s @ 70% safe"
        )
    print(
        f"  4-IPv4 under-prov={hv['underprov_4_ipv4_capacity']:,} ports ({hv['underprov_4_ipv4_oversub_x']}x oversubscribed) | "
        f"Pooling+60s saves {hv['ipv4_pool_reduction_pct']}% IPv4 pool"
    )
    print(
        f"  3-AZ NAT64 GW pool (40 Gbps / 6 Mpps / 3M sessions): {gw['total_gws_3az_ha']} GWs ({gw['gws_per_az']}/AZ), "
        f"steady={gw['steady_gbps_per_gw']} Gbps/GW, 1-AZ loss={gw['az_loss_gbps_per_gw']} Gbps/GW, "
        f"table={gw['total_session_table_gib']} GiB ({gw['sharded_session_mib_per_gw']} MiB/GW sharded)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-24 quantitative models.")
    parser.add_argument(
        "--selftest", action="store_true", help="Run invariant self-tests."
    )
    parser.add_argument(
        "--json", action="store_true", help="Output all model results as JSON."
    )
    args = parser.parse_args(argv)

    if args.selftest:
        selftest()
        return 0
    data = run_all()
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print_text_report(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
