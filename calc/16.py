#!/usr/bin/env python3
"""Reproducible arithmetic for NET-16: Gateway API, Envoy, Sidecar & Ambient Mesh.

Models included (pure Python standard library):
  1. envoy_circuit_breaker_and_retry_model()     -- Envoy 1,024 default ceiling hitting 503 UO on 20k RPS x
                                                    80 ms (1,600 in-flight -> 576 rejected), Little's Law
                                                    2x headroom (3,200), 2-hop 3x3=9x retry storm, and
                                                    outlier detection linear backoff k*30 s capped at 300 s.
  2. locality_lb_overflow_model()                -- 3-AZ static-stability ceiling 66.7%, 2,400 RPS peak with
                                                    6/10 pods down in az-a (200% pinned overload vs 140%
                                                    overprovisioning factor keeping 56% local & spilling 44%).
  3. sidecar_vs_ambient_memory_and_keepalive()   -- Per-node & 5,000-Pod proxy memory (unpruned 120 MiB vs
                                                    pruned 50 MiB vs ztunnel 40-50 MiB -> >99% reduction)
                                                    plus Keep-Alive idle timeout ladder preventing 503 UC.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: Envoy 1024 Circuit Breaker Ceiling, Retry Amplification & Outlier
# ---------------------------------------------------------------------------

def envoy_circuit_breaker_and_retry_model():
    """Quantify default 1024 circuit breaker overflow and retry amplification."""
    default_limit = 1024
    rps = 20_000.0
    mean_latency_s = 0.080
    inflight = int(rps * mean_latency_s)  # 1,600
    rejected_uo = max(0, inflight - default_limit)  # 576
    recommended_limit = int(rps * mean_latency_s * 2.0)  # 3,200

    # 2 hops each retrying up to 3 attempts
    retry_amp_2hop = 3 * 3  # 9x
    outlier_backoff_s = [min(300, k * 30) for k in range(1, 12)]

    return {
        "default_max_connections": default_limit,
        "default_max_pending_requests": default_limit,
        "default_max_requests": default_limit,
        "default_max_retries": 3,
        "retry_budget_pct": 20.0,
        "inflight_20k_rps_80ms": inflight,
        "rejected_503_uo_under_default": rejected_uo,
        "recommended_2x_limit": recommended_limit,
        "two_hop_retry_amplification_x": retry_amp_2hop,
        "outlier_backoff_schedule_s": outlier_backoff_s,
        "panic_threshold_pct": 50.0,
    }


# ---------------------------------------------------------------------------
# Model 2: 3-AZ Locality LB Overflow & 140% Overprovisioning Factor
# ---------------------------------------------------------------------------

def locality_lb_overflow_model():
    """Model 3-AZ 66.7% headroom and Envoy 140% overprovisioning spillover."""
    zones = 3
    u_max_pct = ((zones - 1) / zones) * 100.0  # 66.7%

    pods_per_az = 10
    cap_per_pod_rps = 100
    total_cap_rps = zones * pods_per_az * cap_per_pod_rps  # 3,000
    peak_rps = 2_400
    peak_util_pct = (peak_rps / total_cap_rps) * 100.0  # 80.0%
    az_a_ingress_rps = peak_rps / zones  # 800

    # az-a loses 6 of 10 pods
    az_a_healthy = 4
    az_a_healthy_pct = (az_a_healthy / pods_per_az) * 100.0  # 40.0%
    az_a_cap_rps = az_a_healthy * cap_per_pod_rps  # 400
    hard_pinned_load_pct = (az_a_ingress_rps / az_a_cap_rps) * 100.0  # 200.0%

    overprov_factor = 1.4
    kept_local_pct = min(100.0, az_a_healthy_pct * overprov_factor)  # 56.0%
    spillover_pct = 100.0 - kept_local_pct  # 44.0%

    return {
        "zones": zones,
        "u_max_pct": round(u_max_pct, 1),
        "total_cap_rps": total_cap_rps,
        "peak_util_pct": round(peak_util_pct, 1),
        "az_a_healthy_pct": round(az_a_healthy_pct, 1),
        "hard_pinned_load_pct": round(hard_pinned_load_pct, 1),
        "overprovisioning_factor": overprov_factor,
        "kept_local_traffic_pct": round(kept_local_pct, 1),
        "spilled_cross_az_pct": round(spillover_pct, 1),
    }


# ---------------------------------------------------------------------------
# Model 3: Sidecar vs Ambient Memory Tax & Keep-Alive Idle Timeout Ladder
# ---------------------------------------------------------------------------

def sidecar_vs_ambient_memory_and_keepalive():
    """Reproduce NET-16 §3.1 proxy memory scaling and §4.2 Keep-Alive UC ladder."""
    unpruned_mib = 120
    pruned_mib = 50
    node_densities = [
        (20, 40),
        (50, 45),
        (100, 50),
    ]
    per_node_rows = []
    for pods, ztunnel_mib in node_densities:
        u = pods * unpruned_mib
        p = pods * pruned_mib
        per_node_rows.append({
            "pods_per_node": pods,
            "unpruned_sidecar_mib": u,
            "unpruned_sidecar_gib": round(u / 1024.0, 2),
            "pruned_sidecar_mib": p,
            "ztunnel_mib": ztunnel_mib,
        })

    # 100 nodes x 50 pods = 5,000 pods
    nodes = 100
    pods_5k_unpruned_mib = nodes * 50 * unpruned_mib  # 600,000 MiB = 585.94 GiB
    pods_5k_ztunnel_mib = nodes * 45  # 4,500 MiB = 4.39 GiB
    savings_pct = (1.0 - pods_5k_ztunnel_mib / pods_5k_unpruned_mib) * 100.0  # 99.25%

    return {
        "per_node_rows": per_node_rows,
        "cluster_5000_pods": {
            "unpruned_mib": pods_5k_unpruned_mib,
            "unpruned_gib": round(pods_5k_unpruned_mib / 1024.0, 2),
            "ztunnel_mib": pods_5k_ztunnel_mib,
            "ztunnel_gib": round(pods_5k_ztunnel_mib / 1024.0, 2),
            "memory_reduction_pct": round(savings_pct, 2),
        },
        "keepalive_safe_ladder_s": {
            "downstream_client": 45,
            "envoy_upstream_idle": 50,
            "backend_keepalive": 65,
            "envoy_to_backend_margin": 15,
        },
    }


def run_all():
    return {
        "model1_circuit_breaker_retry": envoy_circuit_breaker_and_retry_model(),
        "model2_locality_overflow": locality_lb_overflow_model(),
        "model3_memory_and_keepalive": sidecar_vs_ambient_memory_and_keepalive(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_circuit_breaker_retry"]
    assert m1["inflight_20k_rps_80ms"] == 1600
    assert m1["rejected_503_uo_under_default"] == 576
    assert m1["recommended_2x_limit"] == 3200
    assert m1["two_hop_retry_amplification_x"] == 9
    assert m1["outlier_backoff_schedule_s"][0] == 30 and m1["outlier_backoff_schedule_s"][-1] == 300

    m2 = data["model2_locality_overflow"]
    assert m2["u_max_pct"] == 66.7
    assert m2["hard_pinned_load_pct"] == 200.0
    assert m2["kept_local_traffic_pct"] == 56.0
    assert m2["spilled_cross_az_pct"] == 44.0

    m3 = data["model3_memory_and_keepalive"]
    rows = {r["pods_per_node"]: r for r in m3["per_node_rows"]}
    assert (rows[20]["unpruned_sidecar_mib"], rows[20]["pruned_sidecar_mib"], rows[20]["ztunnel_mib"]) == (2400, 1000, 40)
    assert (rows[50]["unpruned_sidecar_mib"], rows[50]["pruned_sidecar_mib"], rows[50]["ztunnel_mib"]) == (6000, 2500, 45)
    assert (rows[100]["unpruned_sidecar_mib"], rows[100]["unpruned_sidecar_gib"], rows[100]["ztunnel_mib"]) == (12000, 11.72, 50)
    c5k = m3["cluster_5000_pods"]
    assert c5k["unpruned_gib"] == 585.94 and c5k["ztunnel_gib"] == 4.39 and c5k["memory_reduction_pct"] > 99.0
    ka = m3["keepalive_safe_ladder_s"]
    assert ka["downstream_client"] < ka["envoy_upstream_idle"] < ka["backend_keepalive"]
    print("SELFTEST PASS: all 3 NET-16 models verified.")


def print_text_report(data):
    m1 = data["model1_circuit_breaker_retry"]
    print("=== MODEL 1: ENVOY 1024 CIRCUIT BREAKER & RETRY STORM ===")
    print(
        f"20k RPS x 80 ms = {m1['inflight_20k_rps_80ms']:,} in-flight -> default 1,024 rejects {m1['rejected_503_uo_under_default']} (503 UO) | "
        f"2x safe limit={m1['recommended_2x_limit']:,}, 2-hop retry storm={m1['two_hop_retry_amplification_x']}x"
    )

    m2 = data["model2_locality_overflow"]
    print("\n=== MODEL 2: 3-AZ LOCALITY LB OVERFLOW ===")
    print(
        f"3-AZ U_max={m2['u_max_pct']:.1f}% | 40% az-a healthy @ 80% peak: hard-pinned={m2['hard_pinned_load_pct']:.0f}% overload "
        f"vs 140% factor keeps {m2['kept_local_traffic_pct']:.0f}% local & spills {m2['spilled_cross_az_pct']:.0f}%"
    )

    m3 = data["model3_memory_and_keepalive"]
    print("\n=== MODEL 3: SIDECAR vs AMBIENT MEMORY & KEEP-ALIVE ===")
    for r in m3["per_node_rows"]:
        print(
            f"  {r['pods_per_node']:3d} Pods/node: unpruned={r['unpruned_sidecar_mib']:5,d} MiB, "
            f"pruned={r['pruned_sidecar_mib']:4,d} MiB, ztunnel={r['ztunnel_mib']:2d} MiB"
        )
    c5k = m3["cluster_5000_pods"]
    print(f"5,000 Pods: {c5k['unpruned_gib']:.2f} GiB -> {c5k['ztunnel_gib']:.2f} GiB (-{c5k['memory_reduction_pct']:.2f}%)")
    ka = m3["keepalive_safe_ladder_s"]
    print(f"Keep-Alive safe ladder: client {ka['downstream_client']} s < Envoy {ka['envoy_upstream_idle']} s < backend {ka['backend_keepalive']} s")


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-16 quantitative models.")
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
