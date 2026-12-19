#!/usr/bin/env python3
"""Reproducible arithmetic for NET-23: Cluster Internal DNS & Envoy xDS Storms.

Models included (pure Python standard library):
  1. ndots_amplification_and_coredns_saturation() -- ndots:5 search-path amplification (8x-10x external),
                                                     5,000-node / 100,000-pod CoreDNS QPS & vCPU sizing vs
                                                     ndots:2, FQDN trailing dot, and NodeLocal DNSCache
                                                     (80%/90%/95% local cache hit ratios).
  2. udp_conntrack_race_and_tail_latency()        -- Parallel A+AAAA same-source-port UDP conntrack DNAT
                                                     collision probability (R-1)/R, multi-search 5-second
                                                     timeout tail cliff, and per-node conntrack table
                                                     consumption vs NOTRACK / eBPF Socket-LB bypass.
  3. envoy_xds_eds_storm_model()                  -- Envoy SotW vs Delta xDS O(N*M) push bandwidth and CPU
                                                     during 1,000-pod rolling updates across 5k-20k proxies,
                                                     debounce_after/debounce_max trade-off, Sidecar scoping,
                                                     and EndpointSlice vs legacy Endpoints watch fanout.
  4. coredns_stale_cache_and_xds_nack_storm()     -- CoreDNS serve_stale (RFC 8767) outage masking window,
                                                     VPC ENI 1,024 PPS limit check, and xDS NACK retry storm
                                                     vs exponential backoff + admission validation.
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: ndots:5 Search-Path Amplification & CoreDNS QPS / CPU Saturation
# ---------------------------------------------------------------------------

def ndots_amplification_and_coredns_saturation():
    """Quantify DNS query amplification and CoreDNS sizing for a 5,000-node cluster (illustrative)."""
    nodes = 5_000
    pods = 100_000
    lookups_per_pod_s = 2.0
    total_logical_qps = int(pods * lookups_per_pod_s)  # 200,000

    # Traffic mix: 60% external (2 dots), 25% cross-ns <svc>.<ns> (1 dot), 15% same-ns <svc> (0 dots)
    ext_qps = int(total_logical_qps * 0.60)       # 120,000
    cross_ns_qps = int(total_logical_qps * 0.25)  #  50,000
    same_ns_qps = int(total_logical_qps * 0.15)   #  30,000

    dual_stack = 2  # A + AAAA
    coredns_qps_per_core = 30_000
    target_cpu_util = 0.70
    cores_per_pod = 2
    effective_qps_per_core = coredns_qps_per_core * target_cpu_util  # 21,000

    def size_coredns(qps):
        raw_cores = qps / coredns_qps_per_core
        safe_cores = math.ceil(qps / effective_qps_per_core)
        pods_needed = math.ceil(safe_cores / cores_per_pod)
        pods_ha = max(3, pods_needed)
        return {
            "qps": int(round(qps)),
            "amplification_vs_logical_x": round(qps / total_logical_qps, 2),
            "raw_cores_at_100pct": round(raw_cores, 2),
            "safe_cores_at_70pct": safe_cores,
            "coredns_pods_2vcpu": pods_needed,
            "coredns_pods_3az_ha": pods_ha,
        }

    # Scenario A: ndots:5 with 3 cluster search domains (no host search domain)
    ext_amp_s3 = (3 + 1) * dual_stack  # 8x
    qps_ndots5_s3 = ext_qps * ext_amp_s3 + cross_ns_qps * (2 * dual_stack) + same_ns_qps * dual_stack
    nx_ndots5_s3 = ext_qps * (3 * dual_stack) + cross_ns_qps * dual_stack

    # Scenario B: ndots:5 with 4 search domains (3 cluster + 1 VPC/host domain) -- baseline
    ext_amp_s4 = (4 + 1) * dual_stack  # 10x
    qps_ndots5_s4 = ext_qps * ext_amp_s4 + cross_ns_qps * (2 * dual_stack) + same_ns_qps * dual_stack
    nx_ndots5_s4 = ext_qps * (4 * dual_stack) + cross_ns_qps * dual_stack

    # Scenario C: ndots:2 (external 2-dot domains bypass search path -> 2 pkts; cross-ns still 4; same-ns 2)
    qps_ndots2 = ext_qps * dual_stack + cross_ns_qps * (2 * dual_stack) + same_ns_qps * dual_stack
    nx_ndots2 = cross_ns_qps * dual_stack

    # Scenario D: FQDN trailing dot on all external & cross-ns calls (0 search-path waste)
    qps_fqdn = total_logical_qps * dual_stack

    # Scenario E: ndots:2 + NodeLocal DNSCache at 80%, 90%, 95% local hit ratios
    nodelocal_rows = []
    for hit_pct in (80, 90, 95):
        miss_ratio = 1.0 - hit_pct / 100.0
        upstream_qps = qps_ndots2 * miss_ratio
        sized = size_coredns(upstream_qps)
        sized["local_hit_ratio_pct"] = hit_pct
        sized["reduction_vs_baseline_pct"] = round((1.0 - upstream_qps / qps_ndots5_s4) * 100.0, 2)
        nodelocal_rows.append(sized)

    # Also NodeLocal 90% hit directly on top of legacy ndots:5 (s=4)
    qps_ndots5_nodelocal90 = qps_ndots5_s4 * 0.10

    return {
        "cluster_scale": {
            "nodes": nodes,
            "pods": pods,
            "lookups_per_pod_s": lookups_per_pod_s,
            "total_logical_qps": total_logical_qps,
            "external_qps": ext_qps,
            "cross_ns_qps": cross_ns_qps,
            "same_ns_qps": same_ns_qps,
        },
        "external_domain_amp_factor": {
            "ndots5_3_search_dual_stack": ext_amp_s3,
            "ndots5_4_search_dual_stack": ext_amp_s4,
            "ndots2_or_fqdn_dual_stack": dual_stack,
        },
        "scenarios": {
            "baseline_ndots5_4search": {
                **size_coredns(qps_ndots5_s4),
                "wasted_nxdomain_qps": nx_ndots5_s4,
                "wasted_nxdomain_share_pct": round(nx_ndots5_s4 / qps_ndots5_s4 * 100.0, 2),
                "per_node_qps": round(qps_ndots5_s4 / nodes, 1),
            },
            "ndots5_3search": {
                **size_coredns(qps_ndots5_s3),
                "wasted_nxdomain_qps": nx_ndots5_s3,
                "wasted_nxdomain_share_pct": round(nx_ndots5_s3 / qps_ndots5_s3 * 100.0, 2),
            },
            "ndots2": {
                **size_coredns(qps_ndots2),
                "wasted_nxdomain_qps": nx_ndots2,
                "wasted_nxdomain_share_pct": round(nx_ndots2 / qps_ndots2 * 100.0, 2),
                "reduction_vs_baseline_pct": round((1.0 - qps_ndots2 / qps_ndots5_s4) * 100.0, 2),
                "per_node_qps": round(qps_ndots2 / nodes, 1),
            },
            "fqdn_trailing_dot": {
                **size_coredns(qps_fqdn),
                "wasted_nxdomain_qps": 0,
                "reduction_vs_baseline_pct": round((1.0 - qps_fqdn / qps_ndots5_s4) * 100.0, 2),
            },
            "ndots5_plus_nodelocal_90pct": {
                **size_coredns(qps_ndots5_nodelocal90),
                "reduction_vs_baseline_pct": round((1.0 - qps_ndots5_nodelocal90 / qps_ndots5_s4) * 100.0, 2),
            },
            "ndots2_plus_nodelocal": nodelocal_rows,
        },
    }


# ---------------------------------------------------------------------------
# Model 2: UDP Conntrack DNAT Race, 5-Second Tail Cliff & Table Pressure
# ---------------------------------------------------------------------------

def udp_conntrack_race_and_tail_latency():
    """Model parallel A+AAAA conntrack insert_failed race and UDP table exhaustion."""
    # Given R CoreDNS backends, probability two concurrent packets DNAT to different endpoints is (R-1)/R
    replica_counts = [2, 4, 10, 20, 35]
    p_overlap = 0.005  # Illustrative 0.5% kernel PREROUTING->POSTROUTING multi-core race window overlap

    replica_rows = []
    for r in replica_counts:
        p_diff = (r - 1) / r
        p_drop_pair = p_overlap * p_diff
        # External lookup under ndots:5 + 4 search domains executes k=5 sequential A+AAAA pairs
        p_5s_ndots5 = 1.0 - (1.0 - p_drop_pair) ** 5
        # External lookup under ndots:2 executes k=1 A+AAAA pair
        p_5s_ndots2 = p_drop_pair
        replica_rows.append({
            "coredns_replicas": r,
            "diff_backend_prob_pct": round(p_diff * 100.0, 2),
            "pair_drop_prob_pct": round(p_drop_pair * 100.0, 4),
            "lookup_5s_timeout_ndots5_pct": round(p_5s_ndots5 * 100.0, 2),
            "lookup_5s_timeout_ndots2_pct": round(p_5s_ndots2 * 100.0, 2),
        })

    # Per-node UDP conntrack table consumption (dense node: 100 Pods x 15 burst DNS qps = 1,500 UDP qps)
    node_udp_dns_qps = 1_500
    udp_timeout_s = 30
    udp_stream_timeout_s = 120
    ct_max_default = 65_536
    ct_max_tuned = 131_072
    entries_unreplied_30s = node_udp_dns_qps * udp_timeout_s        # 45,000
    entries_stream_120s = node_udp_dns_qps * udp_stream_timeout_s   # 180,000

    return {
        "kernel_overlap_prob_illustrative_pct": p_overlap * 100.0,
        "glibc_default_timeout_ms": 5_000,
        "glibc_default_attempts": 2,
        "glibc_default_double_drop_fail_ms": 10_000,
        "tuned_timeout_ms": 1_000,
        "replica_race_scaling": replica_rows,
        "node_conntrack_pressure": {
            "dense_node_udp_dns_qps": node_udp_dns_qps,
            "nf_conntrack_udp_timeout_s": udp_timeout_s,
            "nf_conntrack_udp_timeout_stream_s": udp_stream_timeout_s,
            "dns_entries_at_30s": entries_unreplied_30s,
            "dns_entries_at_120s": entries_stream_120s,
            "share_of_65536_at_30s_pct": round(entries_unreplied_30s / ct_max_default * 100.0, 2),
            "share_of_131072_at_30s_pct": round(entries_unreplied_30s / ct_max_tuned * 100.0, 2),
            "notrack_or_ebpf_socket_lb_entries": 0,
        },
    }


# ---------------------------------------------------------------------------
# Model 3: Envoy xDS / EDS O(N*M) Push Storm, Debounce & EndpointSlice
# ---------------------------------------------------------------------------

def envoy_xds_eds_storm_model():
    """Model SotW vs Delta xDS, Sidecar scoping, debounce_max, and EndpointSlice fanout."""
    m_services = 2_000
    ep_per_svc = 10
    total_endpoints = m_services * ep_per_svc  # 20,000
    bytes_per_ep = 150                         # Serialized EDS protobuf bytes per endpoint (illustrative)

    rolling_pods = 1_000
    events_per_pod = 2  # Old NotReady + New Ready
    roll_window_s = 60.0
    raw_events = rolling_pods * events_per_pod       # 2,000
    raw_event_rate_s = raw_events / roll_window_s    # 33.33 /s

    debounce_after_ms = 100
    debounce_max_s = 10.0
    # Continuous events every 30 ms (< 100 ms) reset debounce_after until debounce_max fires
    debounced_waves = int(roll_window_s / debounce_max_s)  # 6 waves in 60 s
    debounced_rate_s = 1.0 / debounce_max_s                # 0.10 waves/s
    debounce_push_reduction_pct = (1.0 - debounced_waves / raw_events) * 100.0  # 99.70%

    # Payload sizes per proxy push
    sotw_unscoped_bytes = total_endpoints * bytes_per_ep  # 3,000,000 B (2.86 MiB)
    scoped_services = 40                                  # Sidecar CRD egress scope: 40/2,000 = 2%
    sotw_scoped_bytes = scoped_services * ep_per_svc * bytes_per_ep  # 60,000 B (58.59 KiB)
    # Delta xDS pushing 10 changed services in a 10 s wave (each 10 endpoints * 150 B + 500 B header = 2,000 B)
    delta_10svc_bytes = 10 * (ep_per_svc * bytes_per_ep + 500)       # 20,000 B (19.53 KiB)
    # Scoped + Delta (only 1 relevant changed service in a proxy's scope -> 2,000 B)
    scoped_delta_bytes = ep_per_svc * bytes_per_ep + 500             # 2,000 B (1.95 KiB)

    cpu_ms_per_sotw_unscoped_push = 2.0   # Serialize + TLS frame + gRPC write for 3 MB
    cpu_ms_per_scoped_push = 0.20         # 60 KB payload
    cpu_ms_per_delta_push = 0.08          # 20 KB payload
    cpu_ms_per_scoped_delta_push = 0.05   # 2 KB payload
    istiod_vcpu = 8.0
    istiod_nic_gbps = 10.0

    scale_rows = []
    for n_proxies in (5_000, 10_000, 20_000):
        # 1. Unscoped SotW with debounce_max=10s (all N proxies receive 3 MB)
        wave_gb_sotw = (n_proxies * sotw_unscoped_bytes) / 1e9
        bw_gbps_sotw = (n_proxies * sotw_unscoped_bytes * 8.0 * debounced_rate_s) / 1e9
        cpu_s_wave_sotw = n_proxies * (cpu_ms_per_sotw_unscoped_push / 1000.0)
        nic_drain_s_sotw = (wave_gb_sotw * 8.0) / istiod_nic_gbps
        cpu_drain_s_sotw = cpu_s_wave_sotw / istiod_vcpu

        # 2. Unscoped SotW WITHOUT debounce (raw 33.33 events/s)
        bw_gbps_raw = (n_proxies * sotw_unscoped_bytes * 8.0 * raw_event_rate_s) / 1e9

        # 3. Sidecar-scoped SotW (10% affected proxy fanout per wave, 60 KB snapshot)
        affected_proxies = int(n_proxies * 0.10)
        wave_mb_scoped = (affected_proxies * sotw_scoped_bytes) / 1e6
        bw_mbps_scoped = (affected_proxies * sotw_scoped_bytes * 8.0 * debounced_rate_s) / 1e6
        cpu_s_wave_scoped = affected_proxies * (cpu_ms_per_scoped_push / 1000.0)

        # 4. Unscoped Delta xDS (all N proxies receive 20 KB delta)
        wave_mb_delta = (n_proxies * delta_10svc_bytes) / 1e6
        bw_mbps_delta = (n_proxies * delta_10svc_bytes * 8.0 * debounced_rate_s) / 1e6
        cpu_s_wave_delta = n_proxies * (cpu_ms_per_delta_push / 1000.0)

        # 5. Sidecar-scoped + Delta xDS (10% affected fanout, 2 KB delta)
        wave_mb_both = (affected_proxies * scoped_delta_bytes) / 1e6
        bw_mbps_both = (affected_proxies * scoped_delta_bytes * 8.0 * debounced_rate_s) / 1e6
        cpu_s_wave_both = affected_proxies * (cpu_ms_per_scoped_delta_push / 1000.0)

        scale_rows.append({
            "envoy_proxies": n_proxies,
            "raw_no_debounce_sotw_gbps": round(bw_gbps_raw, 1),
            "debounced_sotw_wave_gb": round(wave_gb_sotw, 2),
            "debounced_sotw_sustained_gbps": round(bw_gbps_sotw, 2),
            "debounced_sotw_cpu_sec_per_wave": round(cpu_s_wave_sotw, 2),
            "debounced_sotw_cpu_drain_s_on_8vcpu": round(cpu_drain_s_sotw, 2),
            "debounced_sotw_nic_drain_s_on_10g": round(nic_drain_s_sotw, 2),
            "scoped_sotw_wave_mb": round(wave_mb_scoped, 2),
            "scoped_sotw_sustained_mbps": round(bw_mbps_scoped, 2),
            "scoped_sotw_cpu_sec_per_wave": round(cpu_s_wave_scoped, 2),
            "unscoped_delta_wave_mb": round(wave_mb_delta, 2),
            "unscoped_delta_sustained_mbps": round(bw_mbps_delta, 2),
            "unscoped_delta_cpu_sec_per_wave": round(cpu_s_wave_delta, 2),
            "scoped_plus_delta_wave_mb": round(wave_mb_both, 2),
            "scoped_plus_delta_sustained_mbps": round(bw_mbps_both, 2),
            "scoped_plus_delta_cpu_sec_per_wave": round(cpu_s_wave_both, 3),
        })

    # Legacy Endpoints vs EndpointSlice API Server watch fanout (1 large Service with 5,000 pods across 5,000 nodes)
    large_svc_pods = 5_000
    json_bytes_per_ep = 300
    legacy_ep_obj_mb = (large_svc_pods * json_bytes_per_ep) / 1e6     # 1.50 MB
    slice_ep_obj_kb = (100 * json_bytes_per_ep) / 1e3                 # 30.0 KB
    watch_nodes = 5_000
    legacy_fanout_gb = (legacy_ep_obj_mb * watch_nodes) / 1e3         # 7.50 GB per single pod update
    slice_fanout_mb = (slice_ep_obj_kb * watch_nodes) / 1e3           # 150.0 MB per single pod update

    return {
        "cluster_mesh": {
            "services": m_services,
            "endpoints_per_service": ep_per_svc,
            "total_endpoints": total_endpoints,
            "rolling_pods": rolling_pods,
            "roll_window_s": roll_window_s,
            "raw_events": raw_events,
            "raw_event_rate_s": round(raw_event_rate_s, 2),
            "debounce_after_ms": debounce_after_ms,
            "debounce_max_s": debounce_max_s,
            "debounced_waves_in_60s": debounced_waves,
            "debounce_push_reduction_pct": round(debounce_push_reduction_pct, 2),
        },
        "payload_sizes": {
            "sotw_unscoped_mb": round(sotw_unscoped_bytes / 1e6, 2),
            "sotw_unscoped_mib": round(sotw_unscoped_bytes / (1024 * 1024), 2),
            "sotw_scoped_kb": round(sotw_scoped_bytes / 1e3, 2),
            "delta_10svc_kb": round(delta_10svc_bytes / 1e3, 2),
            "scoped_delta_kb": round(scoped_delta_bytes / 1e3, 2),
        },
        "proxy_scale_comparison": scale_rows,
        "endpointslice_vs_endpoints": {
            "large_service_pods": large_svc_pods,
            "watch_nodes": watch_nodes,
            "legacy_endpoints_obj_mb": round(legacy_ep_obj_mb, 2),
            "endpointslice_100_obj_kb": round(slice_ep_obj_kb, 1),
            "legacy_single_change_fanout_gb": round(legacy_fanout_gb, 2),
            "endpointslice_single_change_fanout_mb": round(slice_fanout_mb, 1),
            "fanout_reduction_pct": round((1.0 - (slice_fanout_mb / 1e3) / legacy_fanout_gb) * 100.0, 2),
        },
    }


# ---------------------------------------------------------------------------
# Model 4: CoreDNS serve_stale / VPC PPS Ceiling & xDS NACK Storm
# ---------------------------------------------------------------------------

def coredns_stale_cache_and_xds_nack_storm():
    """Model RFC 8767 serve_stale outage masking, VPC ENI PPS cap, and xDS NACK storms."""
    upstream_outage_s = 120
    cache_ttl_s = 30
    stale_ttl_s = 300
    blackout_without_stale_s = max(0, upstream_outage_s - cache_ttl_s)  # 90 s
    blackout_with_stale_s = max(0, upstream_outage_s - stale_ttl_s)     # 0 s

    # Cloud VPC DNS resolver ENI limit (e.g., AWS Route 53 Resolver 1,024 PPS per ENI)
    vpc_eni_pps_limit = 1_024
    # Suppose 10 CoreDNS pods forward uncached external + wasted NXDOMAIN queries to VPC resolver
    coredns_pods_forwarding = 10
    # If negative cache is disabled under baseline ndots:5 (960,000 wasted ext NXDOMAIN + 240,000 valid ext)
    ext_unnegcached_qps = 1_200_000
    pps_per_coredns_eni_no_neg = ext_unnegcached_qps / coredns_pods_forwarding  # 120,000 PPS >> 1,024!
    # With ndots:2 + NodeLocal 90% hit + CoreDNS cache 90% hit on remaining -> upstream forward QPS
    ext_forwarded_qps_optimized = 240_000 * 0.10 * 0.10  # 2,400 QPS cluster-wide -> 240 PPS/pod < 1,024!
    pps_per_coredns_eni_opt = ext_forwarded_qps_optimized / coredns_pods_forwarding  # 240 PPS

    # xDS NACK storm across 10,000 proxies against 5 Istiod replicas
    proxies = 10_000
    istiod_replicas = 5
    unthrottled_nack_rate_per_proxy = 2.0
    unthrottled_total_nack_s = int(proxies * unthrottled_nack_rate_per_proxy)  # 20,000 /s
    unthrottled_per_istiod_s = int(unthrottled_total_nack_s / istiod_replicas) # 4,000 /s

    backoff_mean_interval_s = 15.0  # Exponential backoff 0.5s..30s with jitter
    backoff_total_req_s = round(proxies / backoff_mean_interval_s, 1)          # 666.7 /s
    backoff_per_istiod_s = round(backoff_total_req_s / istiod_replicas, 1)     # 133.3 /s
    nack_reduction_pct = round((1.0 - backoff_total_req_s / unthrottled_total_nack_s) * 100.0, 2)

    return {
        "serve_stale_outage_masking": {
            "upstream_outage_s": upstream_outage_s,
            "default_cache_ttl_s": cache_ttl_s,
            "serve_stale_window_s": stale_ttl_s,
            "blackout_without_stale_s": blackout_without_stale_s,
            "blackout_without_stale_pct": round(blackout_without_stale_s / upstream_outage_s * 100.0, 2),
            "blackout_with_stale_s": blackout_with_stale_s,
        },
        "vpc_dns_eni_pps_limit": {
            "aws_eni_pps_cap": vpc_eni_pps_limit,
            "coredns_pods": coredns_pods_forwarding,
            "pps_per_pod_without_negcache_ndots5": int(pps_per_coredns_eni_no_neg),
            "overload_factor_vs_eni_cap_x": round(pps_per_coredns_eni_no_neg / vpc_eni_pps_limit, 1),
            "pps_per_pod_optimized": int(pps_per_coredns_eni_opt),
            "headroom_pct_optimized": round((1.0 - pps_per_coredns_eni_opt / vpc_eni_pps_limit) * 100.0, 2),
        },
        "xds_nack_storm": {
            "envoy_proxies": proxies,
            "istiod_replicas": istiod_replicas,
            "unthrottled_total_nack_s": unthrottled_total_nack_s,
            "unthrottled_per_istiod_s": unthrottled_per_istiod_s,
            "backoff_total_req_s": backoff_total_req_s,
            "backoff_per_istiod_s": backoff_per_istiod_s,
            "reduction_pct": nack_reduction_pct,
        },
    }


def run_all():
    return {
        "model1_ndots_coredns": ndots_amplification_and_coredns_saturation(),
        "model2_conntrack_race": udp_conntrack_race_and_tail_latency(),
        "model3_xds_eds_storm": envoy_xds_eds_storm_model(),
        "model4_stale_and_nack": coredns_stale_cache_and_xds_nack_storm(),
    }


def selftest():
    data = run_all()

    m1 = data["model1_ndots_coredns"]
    s = m1["scenarios"]
    assert m1["external_domain_amp_factor"]["ndots5_3_search_dual_stack"] == 8
    assert m1["external_domain_amp_factor"]["ndots5_4_search_dual_stack"] == 10
    assert s["baseline_ndots5_4search"]["qps"] == 1_460_000
    assert s["baseline_ndots5_4search"]["wasted_nxdomain_qps"] == 1_060_000
    assert s["baseline_ndots5_4search"]["wasted_nxdomain_share_pct"] == 72.60
    assert s["baseline_ndots5_4search"]["coredns_pods_2vcpu"] == 35
    assert s["ndots5_3search"]["qps"] == 1_220_000
    assert s["ndots2"]["qps"] == 500_000
    assert s["ndots2"]["reduction_vs_baseline_pct"] == 65.75
    assert s["ndots2"]["coredns_pods_2vcpu"] == 12
    assert s["fqdn_trailing_dot"]["qps"] == 400_000
    nl = {r["local_hit_ratio_pct"]: r for r in s["ndots2_plus_nodelocal"]}
    assert nl[80]["qps"] == 100_000 and nl[80]["reduction_vs_baseline_pct"] == 93.15
    assert nl[90]["qps"] == 50_000 and nl[90]["reduction_vs_baseline_pct"] == 96.58
    assert nl[95]["qps"] == 25_000 and nl[95]["reduction_vs_baseline_pct"] == 98.29

    m2 = data["model2_conntrack_race"]
    r_map = {r["coredns_replicas"]: r for r in m2["replica_race_scaling"]}
    assert r_map[2]["diff_backend_prob_pct"] == 50.0
    assert r_map[10]["diff_backend_prob_pct"] == 90.0
    assert r_map[10]["lookup_5s_timeout_ndots5_pct"] == 2.23
    assert r_map[10]["lookup_5s_timeout_ndots2_pct"] == 0.45
    assert r_map[35]["diff_backend_prob_pct"] == 97.14
    ct = m2["node_conntrack_pressure"]
    assert ct["dns_entries_at_30s"] == 45_000
    assert ct["share_of_65536_at_30s_pct"] == 68.66
    assert ct["notrack_or_ebpf_socket_lb_entries"] == 0

    m3 = data["model3_xds_eds_storm"]
    assert m3["cluster_mesh"]["debounce_push_reduction_pct"] == 99.70
    p_map = {r["envoy_proxies"]: r for r in m3["proxy_scale_comparison"]}
    assert p_map[5_000]["debounced_sotw_sustained_gbps"] == 12.0
    assert p_map[10_000]["debounced_sotw_wave_gb"] == 30.0
    assert p_map[10_000]["debounced_sotw_sustained_gbps"] == 24.0
    assert p_map[10_000]["debounced_sotw_nic_drain_s_on_10g"] == 24.0
    assert p_map[10_000]["scoped_sotw_sustained_mbps"] == 48.0
    assert p_map[10_000]["unscoped_delta_sustained_mbps"] == 160.0
    assert p_map[10_000]["scoped_plus_delta_sustained_mbps"] == 1.6
    assert p_map[20_000]["debounced_sotw_sustained_gbps"] == 48.0
    ep = m3["endpointslice_vs_endpoints"]
    assert ep["legacy_single_change_fanout_gb"] == 7.50
    assert ep["endpointslice_single_change_fanout_mb"] == 150.0
    assert ep["fanout_reduction_pct"] == 98.0

    m4 = data["model4_stale_and_nack"]
    assert m4["serve_stale_outage_masking"]["blackout_without_stale_s"] == 90
    assert m4["serve_stale_outage_masking"]["blackout_with_stale_s"] == 0
    assert m4["vpc_dns_eni_pps_limit"]["pps_per_pod_without_negcache_ndots5"] == 120_000
    assert m4["vpc_dns_eni_pps_limit"]["pps_per_pod_optimized"] == 240
    assert m4["xds_nack_storm"]["unthrottled_total_nack_s"] == 20_000
    assert m4["xds_nack_storm"]["backoff_total_req_s"] == 666.7
    assert m4["xds_nack_storm"]["reduction_pct"] == 96.67

    print("SELFTEST PASS: all 4 NET-23 models verified.")


def print_text_report(data):
    m1 = data["model1_ndots_coredns"]
    s = m1["scenarios"]
    print("=== MODEL 1: ndots:5 AMPLIFICATION & COREDNS SIZING (5,000 NODES / 100,000 PODS) ===")
    print(
        f"Logical lookups: {m1['cluster_scale']['total_logical_qps']:,}/s | "
        f"External amp: 3-search={m1['external_domain_amp_factor']['ndots5_3_search_dual_stack']}x, "
        f"4-search={m1['external_domain_amp_factor']['ndots5_4_search_dual_stack']}x"
    )
    b = s["baseline_ndots5_4search"]
    print(
        f"  Baseline (ndots:5, 4 search): {b['qps']:,} QPS ({b['amplification_vs_logical_x']}x), "
        f"NXDOMAIN waste={b['wasted_nxdomain_qps']:,} ({b['wasted_nxdomain_share_pct']}%), "
        f"need {b['safe_cores_at_70pct']} vCPU ({b['coredns_pods_2vcpu']} Pods @ 2 vCPU)"
    )
    n2 = s["ndots2"]
    print(
        f"  ndots:2:                      {n2['qps']:,} QPS (-{n2['reduction_vs_baseline_pct']}%), "
        f"need {n2['safe_cores_at_70pct']} vCPU ({n2['coredns_pods_2vcpu']} Pods @ 2 vCPU)"
    )
    fq = s["fqdn_trailing_dot"]
    print(
        f"  FQDN trailing dot:            {fq['qps']:,} QPS (-{fq['reduction_vs_baseline_pct']}%), "
        f"need {fq['safe_cores_at_70pct']} vCPU ({fq['coredns_pods_2vcpu']} Pods @ 2 vCPU)"
    )
    for row in s["ndots2_plus_nodelocal"]:
        print(
            f"  ndots:2 + NodeLocal ({row['local_hit_ratio_pct']}%):    {row['qps']:,} QPS "
            f"(-{row['reduction_vs_baseline_pct']}%), need {row['safe_cores_at_70pct']} vCPU "
            f"({row['coredns_pods_3az_ha']} Pods 3-AZ HA)"
        )

    m2 = data["model2_conntrack_race"]
    print("\n=== MODEL 2: UDP CONNTRACK DNAT RACE & 5-SECOND TAIL CLIFF ===")
    for r in m2["replica_race_scaling"]:
        print(
            f"  CoreDNS R={r['coredns_replicas']:2d}: diff-backend={r['diff_backend_prob_pct']:5.2f}%, "
            f"P(5s timeout | ndots:5)={r['lookup_5s_timeout_ndots5_pct']:4.2f}%, "
            f"P(5s timeout | ndots:2)={r['lookup_5s_timeout_ndots2_pct']:4.2f}%"
        )
    ct = m2["node_conntrack_pressure"]
    print(
        f"  Dense node ({ct['dense_node_udp_dns_qps']:,} UDP DNS QPS, 30s timeout): "
        f"{ct['dns_entries_at_30s']:,} entries ({ct['share_of_65536_at_30s_pct']}% of 65,536) vs NOTRACK=0"
    )

    m3 = data["model3_xds_eds_storm"]
    print("\n=== MODEL 3: ENVOY xDS / EDS O(N*M) PUSH STORM (1,000 ROLLING PODS / 60s) ===")
    cm = m3["cluster_mesh"]
    print(
        f"Raw events={cm['raw_events']:,} ({cm['raw_event_rate_s']}/s) -> debounce_max={cm['debounce_max_s']}s: "
        f"{cm['debounced_waves_in_60s']} waves (-{cm['debounce_push_reduction_pct']}%)"
    )
    for r in m3["proxy_scale_comparison"]:
        print(
            f"  N={r['envoy_proxies']:6,d} Envoys: SotW(debounced)={r['debounced_sotw_sustained_gbps']:5.2f} Gbps "
            f"(10G NIC drain={r['debounced_sotw_nic_drain_s_on_10g']:4.1f}s) | "
            f"Scoped SotW={r['scoped_sotw_sustained_mbps']:5.1f} Mbps | "
            f"Unscoped Delta={r['unscoped_delta_sustained_mbps']:5.1f} Mbps | "
            f"Scoped+Delta={r['scoped_plus_delta_sustained_mbps']:4.1f} Mbps"
        )
    ep = m3["endpointslice_vs_endpoints"]
    print(
        f"  EndpointSlice (5,000-pod Svc, 5,000 nodes): {ep['legacy_single_change_fanout_gb']:.2f} GB -> "
        f"{ep['endpointslice_single_change_fanout_mb']:.1f} MB (-{ep['fanout_reduction_pct']}%)"
    )

    m4 = data["model4_stale_and_nack"]
    print("\n=== MODEL 4: COREDNS serve_stale, VPC ENI LIMIT & xDS NACK STORM ===")
    ss = m4["serve_stale_outage_masking"]
    print(
        f"  120s upstream outage: cache=30s -> {ss['blackout_without_stale_s']}s blackout "
        f"({ss['blackout_without_stale_pct']}%) vs serve_stale=300s -> {ss['blackout_with_stale_s']}s"
    )
    vpc = m4["vpc_dns_eni_pps_limit"]
    print(
        f"  VPC ENI cap ({vpc['aws_eni_pps_cap']} PPS): no-negcache ndots:5={vpc['pps_per_pod_without_negcache_ndots5']:,} PPS/pod "
        f"({vpc['overload_factor_vs_eni_cap_x']}x over) vs optimized={vpc['pps_per_pod_optimized']} PPS/pod"
    )
    nk = m4["xds_nack_storm"]
    print(
        f"  xDS NACK storm (10,000 Envoys / 5 Istiod): unthrottled={nk['unthrottled_total_nack_s']:,}/s "
        f"({nk['unthrottled_per_istiod_s']:,}/pod) -> backoff={nk['backoff_total_req_s']}/s (-{nk['reduction_pct']}%)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-23 quantitative models.")
    parser.add_argument("--selftest", action="store_true", help="Run invariant self-tests.")
    parser.add_argument("--json", action="store_true", help="Output all model results as JSON.")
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
