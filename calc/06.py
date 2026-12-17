#!/usr/bin/env python3
"""Reproducible arithmetic for NET-06: Data Center Topology — Clos Spine-Leaf, Oversubscription & Failure Domains.

Models included (pure Python standard library):
  1. clos_scale_model()               -- 2-tier (k^2/2) and 3-tier (k^3/4) non-blocking port scale
                                         and switch counts for radix k = 32, 48, 64, 128 (breakout).
  2. oversubscription_model()         -- 1U ToR (48 x 25G = 1,200 Gbps) at 1:1, 2:1, and 3:1 ratios:
                                         uplink optics savings and 3:1 burst net buildup (100 MB/ms).
  3. multiplane_headroom_model()      -- Static-stability headroom U_max = (M-1)/M for M = 2, 4, 8, 16
                                         Spine planes and post-failure overload (78.5% -> 104.7% on 4-plane).
  4. optics_failure_and_quorum_model()-- 3-tier k=64 Clos optics count (393,216) annual/daily failures
                                         at 0.5% AFR, plus Raft/etcd quorum Q = floor(N/2) + 1.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: Folded Clos Non-Blocking Port Scale (2-Tier & 3-Tier)
# ---------------------------------------------------------------------------

def clos_scale_model():
    """Compute non-blocking endpoints and switch counts for even radix k."""
    rows = []
    for k in [32, 48, 64, 128]:
        two_tier_ports = (k * k) // 2
        two_tier_switches = (3 * k) // 2
        three_tier_ports = (k * k * k) // 4
        three_tier_switches = (5 * k * k) // 4
        rows.append({
            "radix_k": k,
            "two_tier_ports": two_tier_ports,
            "two_tier_switches": two_tier_switches,
            "three_tier_ports": three_tier_ports,
            "three_tier_switches": three_tier_switches,
        })
    return {"rows": rows}


# ---------------------------------------------------------------------------
# Model 2: ToR Oversubscription Ratio & Optics Savings
# ---------------------------------------------------------------------------

def oversubscription_model():
    """Compare 1:1, 2:1, and 3:1 oversubscription on a 48x25G ToR with 100G uplinks."""
    downlink_ports = 48
    downlink_gbps = 25.0
    total_down_gbps = downlink_ports * downlink_gbps  # 1,200 Gbps
    uplink_speed_gbps = 100.0
    baseline_uplinks = int(total_down_gbps / uplink_speed_gbps)  # 12

    rows = []
    for ratio_str, uplinks in [("1:1", 12), ("2:1", 6), ("3:1", 4)]:
        total_up_gbps = uplinks * uplink_speed_gbps
        os_ratio = total_down_gbps / total_up_gbps
        savings_pct = (1.0 - uplinks / baseline_uplinks) * 100.0
        excess_gbps = max(0.0, total_down_gbps - total_up_gbps)
        excess_mb_per_ms = (excess_gbps * 1e9 / 8.0) / 1e3 / 1e6  # decimal MB per ms
        rows.append({
            "ratio_label": ratio_str,
            "uplinks_100g": uplinks,
            "total_uplink_gbps": total_up_gbps,
            "oversubscription": round(os_ratio, 1),
            "uplink_optics_savings_pct": round(savings_pct, 1),
            "all_burst_excess_gbps": excess_gbps,
            "all_burst_excess_mb_per_ms": round(excess_mb_per_ms, 1),
        })
    return {
        "downlink_ports": downlink_ports,
        "downlink_gbps": downlink_gbps,
        "total_downlink_gbps": total_down_gbps,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Model 3: Multi-Plane Spine Headroom & Single-Plane Failure Amplification
# ---------------------------------------------------------------------------

def multiplane_headroom_model():
    """Compute U_max(M) = (M-1)/M and overload when steady load exceeds U_max."""
    planes = []
    for m in [2, 4, 8, 16]:
        loss_pct = (1.0 / m) * 100.0
        u_max_pct = ((m - 1) / m) * 100.0
        planes.append({
            "planes_m": m,
            "single_plane_loss_pct": round(loss_pct, 2),
            "max_steady_util_pct": round(u_max_pct, 2),
            "max_steady_util_1dp_pct": round(u_max_pct, 1),
        })

    # Incident checks from NET-06 §3.2 and §5.3 Case 2
    two_plane_55_after = 55.0 * 2.0 / 1.0  # 110.0%
    four_plane_785_after = 78.5 * 4.0 / 3.0  # 104.67% -> 104.7%

    return {
        "planes": planes,
        "two_plane_at_55pct_after_1_down": round(two_plane_55_after, 1),
        "four_plane_at_78_5pct_after_1_down": round(four_plane_785_after, 1),
    }


# ---------------------------------------------------------------------------
# Model 4: Clos Optics Failure Rate & Consensus Quorum Anti-Affinity
# ---------------------------------------------------------------------------

def optics_failure_and_quorum_model():
    """Compute 3-tier k=64 optics fleet failure volume and Raft quorum thresholds."""
    host_ports = (64**3) // 4  # 65,536
    # 3 tiers of links: Host-Leaf, Leaf-PodSpine, PodSpine-SuperSpine (each = 65,536 links)
    total_links = 3 * host_ports  # 196,608
    total_optics = 2 * total_links  # 393,216
    afr = 0.005  # 0.5% annual failure rate
    annual_failures = round(total_optics * afr)  # 1,966
    daily_failures = annual_failures / 365.0  # 5.39

    quorums = []
    for n in [3, 5, 7]:
        q = (n // 2) + 1
        quorums.append({"replicas": n, "quorum": q, "max_faults": n - q})

    return {
        "host_ports_k64_3tier": host_ports,
        "total_links": total_links,
        "total_optics": total_optics,
        "afr_pct": afr * 100.0,
        "annual_failed_optics": annual_failures,
        "daily_failed_optics": round(daily_failures, 2),
        "raft_quorums": quorums,
    }


def run_all():
    return {
        "model1_clos_scale": clos_scale_model(),
        "model2_oversubscription": oversubscription_model(),
        "model3_multiplane_headroom": multiplane_headroom_model(),
        "model4_optics_and_quorum": optics_failure_and_quorum_model(),
    }


def selftest():
    data = run_all()
    m1 = {r["radix_k"]: r for r in data["model1_clos_scale"]["rows"]}
    assert m1[32]["two_tier_ports"] == 512 and m1[32]["three_tier_ports"] == 8192
    assert m1[48]["two_tier_ports"] == 1152 and m1[48]["three_tier_ports"] == 27648
    assert m1[64]["two_tier_ports"] == 2048 and m1[64]["two_tier_switches"] == 96
    assert m1[64]["three_tier_ports"] == 65536
    assert m1[128]["two_tier_ports"] == 8192 and m1[128]["three_tier_ports"] == 524288

    m2 = {r["ratio_label"]: r for r in data["model2_oversubscription"]["rows"]}
    assert m2["1:1"]["uplink_optics_savings_pct"] == 0.0
    assert m2["2:1"]["uplink_optics_savings_pct"] == 50.0
    assert m2["3:1"]["uplink_optics_savings_pct"] == 66.7
    assert m2["3:1"]["all_burst_excess_gbps"] == 800.0
    assert m2["3:1"]["all_burst_excess_mb_per_ms"] == 100.0

    m3 = data["model3_multiplane_headroom"]
    by_m = {r["planes_m"]: r for r in m3["planes"]}
    assert by_m[2]["max_steady_util_1dp_pct"] == 50.0
    assert by_m[4]["max_steady_util_1dp_pct"] == 75.0
    assert by_m[8]["max_steady_util_1dp_pct"] == 87.5
    assert by_m[16]["max_steady_util_1dp_pct"] == 93.8
    assert m3["two_plane_at_55pct_after_1_down"] == 110.0
    assert m3["four_plane_at_78_5pct_after_1_down"] == 104.7

    m4 = data["model4_optics_and_quorum"]
    assert m4["total_links"] == 196608
    assert m4["total_optics"] == 393216
    assert m4["annual_failed_optics"] == 1966
    assert m4["daily_failed_optics"] > 5.3
    assert m4["raft_quorums"][0]["quorum"] == 2
    print("SELFTEST PASS: all 4 NET-06 models verified.")


def print_text_report(data):
    print("=== MODEL 1: FOLDED CLOS NON-BLOCKING SCALE ===")
    for r in data["model1_clos_scale"]["rows"]:
        print(
            f"  k={r['radix_k']:3d} | 2-tier: {r['two_tier_ports']:5,d} ports ({r['two_tier_switches']:3d} sw) | "
            f"3-tier: {r['three_tier_ports']:7,d} ports ({r['three_tier_switches']:6,d} sw)"
        )

    m2 = data["model2_oversubscription"]
    print(f"\n=== MODEL 2: ToR OVERSUBSCRIPTION ({m2['downlink_ports']}x{m2['downlink_gbps']:.0f}G = {m2['total_downlink_gbps']:.0f} Gbps) ===")
    for r in m2["rows"]:
        print(
            f"  {r['ratio_label']} ({r['uplinks_100g']:2d}x100G = {r['total_uplink_gbps']:4.0f}G): "
            f"optics saved={r['uplink_optics_savings_pct']:4.1f}%, burst excess={r['all_burst_excess_mb_per_ms']:5.1f} MB/ms"
        )

    m3 = data["model3_multiplane_headroom"]
    print("\n=== MODEL 3: MULTI-PLANE SPINE HEADROOM ===")
    for p in m3["planes"]:
        print(
            f"  M={p['planes_m']:2d} planes | 1 down loses {p['single_plane_loss_pct']:5.2f}% -> "
            f"U_max = {p['max_steady_util_1dp_pct']:4.1f}% ({p['max_steady_util_pct']:.2f}%)"
        )
    print(f"  Case 2 overload: 4-plane at 78.5% -> 1 Spine down hits {m3['four_plane_at_78_5pct_after_1_down']:.1f}%")

    m4 = data["model4_optics_and_quorum"]
    print("\n=== MODEL 4: OPTICS FAILURE FLEET & RAFT QUORUM ===")
    print(
        f"k=64 3-tier: {m4['total_links']:,} links, {m4['total_optics']:,} optics @ {m4['afr_pct']:.1f}% AFR "
        f"-> {m4['annual_failed_optics']:,}/yr ({m4['daily_failed_optics']:.2f}/day)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-06 quantitative models.")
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
