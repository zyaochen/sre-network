#!/usr/bin/env python3
"""Reproducible arithmetic for NET-15: Kubernetes Service Forwarding — iptables, IPVS, nftables & eBPF Socket LB.

Models included (pure Python standard library):
  1. endpointslice_broadcast_model()         -- Monolithic Endpoints O(N^2) Watch fan-out (300 B/ep: 300 MB /
                                                1,875 MB / 4.5 GB / 7.5 GB single flip; >=37.5 TB rollout =
                                                8.33 h @ 10 Gbps) vs EndpointSlice 100 ep/slice (-98%).
  2. iptables_probability_and_scale_model()  -- Short-circuit probability chain p_i = 1/(K-i+1) exact uniform
                                                verification, 10,000-service avg scan (5,000 rules), 0x4000
                                                masquerade mark, and Local policy 4:1 pod imbalance.
  3. graceful_shutdown_and_conntrack_model() -- Rolling-update 2 s 502 race window (SIGTERM 1 s vs 3 s
                                                EndpointSlice sync), preStop 8 s + 25 s drain < 45 s grace,
                                                stale UDP conntrack 30 s/120 s lock, and gRPC MaxConnectionAge.
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: Monolithic Endpoints O(N^2) Broadcast vs EndpointSlice Sharding
# ---------------------------------------------------------------------------

def endpointslice_broadcast_model():
    """Quantify API Server Watch egress for monolithic Endpoints vs EndpointSlice."""
    bytes_per_ep = 300
    max_ep_per_slice = 100
    etcd_limit_bytes = int(1.5 * (1024**2))  # 1,572,864 B

    scenarios = [
        ("1,000 nodes / 1,000 pods", 1000, 1000),
        ("2,500 nodes / 2,500 pods", 2500, 2500),
        ("3,000 nodes / 5,000 pods (K8s blog)", 3000, 5000),
        ("5,000 nodes / 5,000 pods", 5000, 5000),
    ]
    rows = []
    for label, nodes, pods in scenarios:
        mono_obj_mb = (pods * bytes_per_ep) / 1e6
        mono_flip_mb = (nodes * pods * bytes_per_ep) / 1e6
        slice_obj_kb = (min(pods, max_ep_per_slice) * bytes_per_ep) / 1e3
        slice_flip_mb = (nodes * min(pods, max_ep_per_slice) * bytes_per_ep) / 1e6
        savings_pct = (1.0 - slice_flip_mb / mono_flip_mb) * 100.0
        rows.append({
            "label": label,
            "nodes": nodes,
            "pods": pods,
            "slices": math.ceil(pods / max_ep_per_slice),
            "mono_obj_mb": round(mono_obj_mb, 2),
            "mono_single_flip_mb": round(mono_flip_mb, 1),
            "slice_obj_kb": round(slice_obj_kb, 1),
            "slice_single_flip_mb": round(slice_flip_mb, 1),
            "reduction_pct": round(savings_pct, 1),
        })

    # Full 5,000-pod rollout on 5,000-node cluster
    rollout_tb = (5000 * 7500.0) / 1e6  # 37.5 TB (decimal)
    rollout_10g_hours = (rollout_tb * 1e12 * 8.0) / 10e9 / 3600.0  # 8.33 h

    return {
        "bytes_per_endpoint": bytes_per_ep,
        "max_endpoints_per_slice": max_ep_per_slice,
        "etcd_1_5mib_bytes": etcd_limit_bytes,
        "scenarios": rows,
        "rollout_5000x5000_tb": round(rollout_tb, 1),
        "rollout_5000x5000_10g_hours": round(rollout_10g_hours, 2),
    }


# ---------------------------------------------------------------------------
# Model 2: iptables 1/k Probability Chain, Scale & Local Policy Skew
# ---------------------------------------------------------------------------

def iptables_probability_and_scale_model():
    """Verify exact uniform selection for p_i = 1/(K-i+1) and 10k-service scan cost."""
    def chain_effective_probs(k):
        rem = 1.0
        rule_ps = []
        eff_ps = []
        for i in range(1, k + 1):
            p_i = 1.0 / (k - i + 1)
            eff = rem * p_i
            rule_ps.append(round(p_i, 6))
            eff_ps.append(round(eff, 6))
            rem *= (1.0 - p_i)
        return rule_ps, eff_ps

    rule_p3, eff_p3 = chain_effective_probs(3)
    _, eff_p10 = chain_effective_probs(10)

    services = 10_000
    avg_rules_scanned = services // 2  # 5,000
    masq_mark_hex = hex(1 << 14)  # 0x4000

    return {
        "k3_rule_probabilities": rule_p3,
        "k3_effective_hit_probabilities": eff_p3,
        "k10_max_deviation_from_uniform": round(max(abs(p - 0.1) for p in eff_p10), 9),
        "services_count": services,
        "iptables_avg_rules_per_syn": avg_rules_scanned,
        "kube_mark_masq_hex": masq_mark_hex,
        "local_policy_1vs4_pod_load_skew_x": 4.0,
    }


# ---------------------------------------------------------------------------
# Model 3: Graceful Shutdown Race Window, UDP Conntrack & gRPC Rebalance
# ---------------------------------------------------------------------------

def graceful_shutdown_and_conntrack_model():
    """Quantify rolling-update 502 window, preStop margin, UDP blackhole, and gRPC jitter."""
    sigterm_close_s = 1.0
    endpointslice_sync_s = 3.0
    race_window_s = endpointslice_sync_s - sigterm_close_s  # 2.0 s

    prestop_s = 8.0
    max_drain_s = 25.0
    grace_period_s = 45.0
    grace_margin_s = grace_period_s - (prestop_s + max_drain_s)  # 12.0 s

    grpc_max_age_s = 180.0
    grpc_jitter_range_s = [round(grpc_max_age_s * 0.9, 1), round(grpc_max_age_s * 1.1, 1)]

    return {
        "no_prestop_502_race_window_s": race_window_s,
        "prestop_s": prestop_s,
        "endpointslice_sync_s": endpointslice_sync_s,
        "max_drain_s": max_drain_s,
        "termination_grace_period_s": grace_period_s,
        "grace_safety_margin_s": grace_margin_s,
        "udp_conntrack_timeout_s": 30,
        "udp_conntrack_assured_stream_s": 120,
        "grpc_max_conn_age_s": grpc_max_age_s,
        "grpc_jitter_window_s": grpc_jitter_range_s,
        "grpc_max_conn_age_grace_s": 15,
    }


def run_all():
    return {
        "model1_endpointslice_broadcast": endpointslice_broadcast_model(),
        "model2_iptables_prob_scale": iptables_probability_and_scale_model(),
        "model3_shutdown_udp_grpc": graceful_shutdown_and_conntrack_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_endpointslice_broadcast"]
    assert m1["etcd_1_5mib_bytes"] == 1_572_864
    sc = m1["scenarios"]
    assert (sc[0]["mono_single_flip_mb"], sc[0]["slice_single_flip_mb"], sc[0]["reduction_pct"]) == (300.0, 30.0, 90.0)
    assert (sc[1]["mono_single_flip_mb"], sc[1]["slice_single_flip_mb"], sc[1]["reduction_pct"]) == (1875.0, 75.0, 96.0)
    assert (sc[2]["mono_single_flip_mb"], sc[2]["slice_single_flip_mb"], sc[2]["reduction_pct"]) == (4500.0, 90.0, 98.0)
    assert (sc[3]["mono_single_flip_mb"], sc[3]["slice_single_flip_mb"], sc[3]["reduction_pct"]) == (7500.0, 150.0, 98.0)
    assert m1["rollout_5000x5000_tb"] == 37.5
    assert abs(m1["rollout_5000x5000_10g_hours"] - 8.33) < 0.02

    m2 = data["model2_iptables_prob_scale"]
    assert m2["k3_rule_probabilities"] == [0.333333, 0.5, 1.0]
    for p in m2["k3_effective_hit_probabilities"]:
        assert abs(p - 1.0 / 3.0) < 1e-5
    assert m2["k10_max_deviation_from_uniform"] < 1e-6
    assert m2["iptables_avg_rules_per_syn"] == 5000
    assert m2["kube_mark_masq_hex"] == "0x4000"

    m3 = data["model3_shutdown_udp_grpc"]
    assert m3["no_prestop_502_race_window_s"] == 2.0
    assert m3["prestop_s"] > m3["endpointslice_sync_s"]
    assert m3["grace_safety_margin_s"] == 12.0
    assert m3["udp_conntrack_assured_stream_s"] == 120
    assert m3["grpc_jitter_window_s"] == [162.0, 198.0]
    print("SELFTEST PASS: all 3 NET-15 models verified.")


def print_text_report(data):
    m1 = data["model1_endpointslice_broadcast"]
    print("=== MODEL 1: ENDPOINTS O(N^2) FAN-OUT vs ENDPOINTSLICE ===")
    for r in m1["scenarios"]:
        print(
            f"  {r['label']:36s}: mono={r['mono_single_flip_mb']:6.1f} MB vs "
            f"slice({r['slices']:2d})={r['slice_single_flip_mb']:5.1f} MB (-{r['reduction_pct']:.1f}%)"
        )
    print(f"5k x 5k rollout >= {m1['rollout_5000x5000_tb']:.1f} TB ({m1['rollout_5000x5000_10g_hours']:.2f} h @ 10 Gbps)")

    m2 = data["model2_iptables_prob_scale"]
    print("\n=== MODEL 2: IPTABLES 1/k CHAIN & SCALE ===")
    print(
        f"K=3 rule probs={m2['k3_rule_probabilities']} -> effective={m2['k3_effective_hit_probabilities']} | "
        f"10k svc avg scan={m2['iptables_avg_rules_per_syn']:,} rules | masq mark={m2['kube_mark_masq_hex']}"
    )

    m3 = data["model3_shutdown_udp_grpc"]
    print("\n=== MODEL 3: GRACEFUL SHUTDOWN, UDP CONNTRACK & gRPC ===")
    print(
        f"No-preStop race={m3['no_prestop_502_race_window_s']:.0f} s | preStop={m3['prestop_s']:.0f} s + "
        f"drain={m3['max_drain_s']:.0f} s < grace={m3['termination_grace_period_s']:.0f} s (+{m3['grace_safety_margin_s']:.0f} s margin)"
    )
    print(
        f"UDP conntrack: {m3['udp_conntrack_timeout_s']} s -> [ASSURED] {m3['udp_conntrack_assured_stream_s']} s | "
        f"gRPC MaxConnectionAge={m3['grpc_max_conn_age_s']:.0f} s (jitter {m3['grpc_jitter_window_s']} s)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-15 quantitative models.")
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
