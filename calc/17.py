#!/usr/bin/env python3
"""Reproducible arithmetic for NET-17: Cloud-Native Security & Observability — NetworkPolicy, DNS Race & eBPF.

Models included (pure Python standard library):
  1. ndots5_dns_amplification_model()        -- Dual-stack UDP packet amplification for api.example.com under
                                                ndots:5 (10 pkts w/ 4 search domains, 8 w/ 3) vs ndots:2
                                                (2 pkts, -80% waste), plus 5,000 ms conntrack race stall.
  2. security_identity_and_hubble_ring()     -- Cilium 24-bit security identity space (16,777,216 IDs, 0
                                                policy recomputes on 1->5,000 scale) and Hubble ring buffer
                                                2^i - 1 validity check (4,095 / 16,383 / 65,535).
  3. prometheus_cardinality_explosion()      -- 50 services / 400 edges / 5 status classes: constant 2,000
                                                workload series vs 2,000*r^2 pod-IP explosion (50k -> 5M at
                                                2,500 Pods), and 4x rollout churn (20M series = 76.29 GiB).
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: ndots:5 DNS Amplification & 5,000 ms Conntrack Race Timeout
# ---------------------------------------------------------------------------

def ndots5_dns_amplification_model():
    """Quantify UDP query packet amplification under ndots:5 vs ndots:2."""
    def packets_for_domain(dots, ndots, search_domains, dual_stack=True):
        rounds = (search_domains + 1) if dots < ndots else 1
        return rounds * (2 if dual_stack else 1)

    ext_dots = 2  # api.example.com
    p_ndots5_4search = packets_for_domain(ext_dots, 5, 4)  # 10 pkts (8 wasted)
    p_ndots5_3search = packets_for_domain(ext_dots, 5, 3)  # 8 pkts (6 wasted)
    p_ndots2 = packets_for_domain(ext_dots, 2, 4)  # 2 pkts (0 wasted)
    reduction_pct = (1.0 - p_ndots2 / p_ndots5_4search) * 100.0  # 80.0%

    return {
        "api_example_com_dots": ext_dots,
        "ndots5_4search_udp_packets": p_ndots5_4search,
        "ndots5_4search_wasted_packets": p_ndots5_4search - 2,
        "ndots5_3search_udp_packets": p_ndots5_3search,
        "ndots2_udp_packets": p_ndots2,
        "ndots2_waste_reduction_pct": round(reduction_pct, 1),
        "conntrack_race_stall_ms": 5000,
        "nodelocal_dns_ip": "169.254.20.10",
        "nodelocal_conntrack_entries": 0,
        "nodelocal_success_ttl_s": 30,
        "nodelocal_nxdomain_ttl_s": 5,
    }


# ---------------------------------------------------------------------------
# Model 2: Cilium 24-Bit Security Identity & Hubble 2^i - 1 Ring Buffer
# ---------------------------------------------------------------------------

def security_identity_and_hubble_ring():
    """Verify Cilium 24-bit identity space and Hubble ring capacity power-of-two-minus-one rule."""
    def is_valid_hubble_ring(cap):
        return cap > 0 and ((cap & (cap + 1)) == 0)

    ring_checks = {}
    for cap in [4095, 4096, 16383, 65535, 65536]:
        ring_checks[str(cap)] = is_valid_hubble_ring(cap)

    return {
        "cilium_identity_bits": 24,
        "cilium_identity_space": 1 << 24,  # 16,777,216
        "same_label_scale_1_to_5000_policy_recomputes": 0,
        "hubble_ring_validity": ring_checks,
    }


# ---------------------------------------------------------------------------
# Model 3: Prometheus High-Cardinality O(r^2) Explosion & 2 h Head Block OOM
# ---------------------------------------------------------------------------

def prometheus_cardinality_explosion():
    """Reproduce NET-17 §4.1 workload vs pod_ip series counts and 2 h rollout RAM."""
    services = 50
    deps_per_svc = 8
    directed_edges = services * deps_per_svc  # 400
    status_classes = 5
    workload_series = directed_edges * status_classes  # 2,000

    tiers = []
    for r in [5, 10, 20, 50]:
        total_pods = services * r
        pod_ip_series = workload_series * (r * r)
        tiers.append({
            "replicas_per_svc_r": r,
            "total_pods": total_pods,
            "workload_series": workload_series,
            "pod_ip_series": pod_ip_series,
        })

    # 1 full rolling update within 2 h TSDB Head Block window -> (2r)*(2r) = 4*r^2
    rollout_2500_series = workload_series * ((2 * 50) ** 2)  # 20,000,000
    kib_per_series = 4.0
    rollout_2500_ram_gib = (rollout_2500_series * kib_per_series) / (1024.0**2)  # 76.29 GiB

    return {
        "directed_edges": directed_edges,
        "status_classes": status_classes,
        "workload_series_constant": workload_series,
        "scale_tiers": tiers,
        "rollout_2h_2500pods_series": rollout_2500_series,
        "rollout_2h_2500pods_ram_gib": round(rollout_2500_ram_gib, 2),
        "sample_limit_guardrail": 50_000,
    }


def run_all():
    return {
        "model1_ndots5_dns_race": ndots5_dns_amplification_model(),
        "model2_identity_hubble": security_identity_and_hubble_ring(),
        "model3_tsdb_cardinality": prometheus_cardinality_explosion(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_ndots5_dns_race"]
    assert m1["ndots5_4search_udp_packets"] == 10
    assert m1["ndots5_3search_udp_packets"] == 8
    assert m1["ndots2_udp_packets"] == 2
    assert m1["ndots2_waste_reduction_pct"] == 80.0
    assert m1["conntrack_race_stall_ms"] == 5000

    m2 = data["model2_identity_hubble"]
    assert m2["cilium_identity_space"] == 16_777_216
    assert m2["hubble_ring_validity"] == {
        "4095": True,
        "4096": False,
        "16383": True,
        "65535": True,
        "65536": False,
    }

    m3 = data["model3_tsdb_cardinality"]
    assert m3["workload_series_constant"] == 2000
    by_pods = {t["total_pods"]: t["pod_ip_series"] for t in m3["scale_tiers"]}
    assert by_pods == {250: 50_000, 500: 200_000, 1000: 800_000, 2500: 5_000_000}
    assert m3["rollout_2h_2500pods_series"] == 20_000_000
    assert m3["rollout_2h_2500pods_ram_gib"] == 76.29
    print("SELFTEST PASS: all 3 NET-17 models verified.")


def print_text_report(data):
    m1 = data["model1_ndots5_dns_race"]
    print("=== MODEL 1: ndots:5 AMPLIFICATION & 5 s CONNTRACK RACE ===")
    print(
        f"api.example.com (dual-stack): ndots:5 (4 search)={m1['ndots5_4search_udp_packets']} pkts, "
        f"(3 search)={m1['ndots5_3search_udp_packets']} pkts -> ndots:2={m1['ndots2_udp_packets']} pkts (-{m1['ndots2_waste_reduction_pct']:.0f}%)"
    )

    m2 = data["model2_identity_hubble"]
    print("\n=== MODEL 2: CILIUM 24-BIT IDENTITY & HUBBLE RING ===")
    print(f"24-bit IDs={m2['cilium_identity_space']:,} | Hubble ring 2^i-1 check={m2['hubble_ring_validity']}")

    m3 = data["model3_tsdb_cardinality"]
    print("\n=== MODEL 3: PROMETHEUS O(r^2) CARDINALITY EXPLOSION ===")
    for t in m3["scale_tiers"]:
        print(
            f"  {t['total_pods']:4,d} Pods (r={t['replicas_per_svc_r']:2d}): workload={t['workload_series']:,} "
            f"vs pod_ip={t['pod_ip_series']:>10,d} series"
        )
    print(
        f"2 h Head Block + 1 full rollout (2,500 Pods): {m3['rollout_2h_2500pods_series']:,} series "
        f"~= {m3['rollout_2h_2500pods_ram_gib']:.2f} GiB RAM (> 64 GiB OOM)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-17 quantitative models.")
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
