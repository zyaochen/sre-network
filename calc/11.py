#!/usr/bin/env python3
"""Reproducible arithmetic for NET-11: Internet Border & Global Traffic — AS, Peering, BGP Security, Anycast & GSLB.

Models included (pure Python standard library):
  1. transit_95th_and_prefix_space_model()  -- 30-day 5-min 95th-percentile billing samples (8,640 pts,
                                               36 h burst exemption), DFZ /24 minimum (256 IPs) vs
                                               /22 (1,024 IPs) & /20->/21 (4,096->2,048 IPs) hijack/leak
                                               geometry, and LOCAL_PREF routing ladder.
  2. anycast_trombone_and_dnswait_model()   -- 14,000 km trans-Pacific trombone RTT (137.11 ms vs 8 ms
                                               local PNI), compliant GeoDNS failover window (10s*3+60s
                                               = 90 s), and Maglev 65,537-slot hash table.
  3. peering_loss_mathis_and_headroom_model()-- 60 ms RTT Mathis TCP bound collapse from 0.01% loss
                                               (19.47 Mbps) to 8% peak peering loss (0.69 Mbps), plus
                                               4-PoP headroom (75.0%) and >=75% anti-self-lockout floor.
"""

import argparse
import json
import math
import sys

C_VACUUM_KM_S = 299_792.458
FIBER_N = 1.468


# ---------------------------------------------------------------------------
# Model 1: 95th-Percentile Transit Billing & Prefix Hijack / Leak Geometry
# ---------------------------------------------------------------------------

def transit_95th_and_prefix_space_model():
    """Quantify 95th-percentile billing exemption and LPM prefix split geometry."""
    days = 30
    sample_min = 5
    total_samples = days * 24 * (60 // sample_min)  # 8,640
    exempt_samples = int(total_samples * 0.05)  # 432
    exempt_hours = (exempt_samples * sample_min) / 60.0  # 36.0 h

    prefixes = {}
    for pfx in [20, 21, 22, 24]:
        prefixes[f"/{pfx}"] = 1 << (32 - pfx)

    return {
        "billing_30d_samples": total_samples,
        "exempt_top5pct_samples": exempt_samples,
        "exempt_burst_hours": exempt_hours,
        "prefix_ip_counts": prefixes,
        "youtube_2008_hijacked_share_pct": round(prefixes["/24"] / prefixes["/22"] * 100.0, 1),
        "verizon_2019_subblock_ratio": prefixes["/20"] // prefixes["/21"],
        "local_pref_ladder": {"pni": 300, "ixp": 200, "transit": 100, "drain": 50},
        "bgp_timers_s": {
            "rfc4271_hold": 90,
            "rfc4271_keepalive": 30,
            "frr_cisco_hold": 180,
            "frr_cisco_keepalive": 60,
        },
    }


# ---------------------------------------------------------------------------
# Model 2: Anycast Trombone Propagation & GeoDNS Failover Window
# ---------------------------------------------------------------------------

def anycast_trombone_and_dnswait_model():
    """Compute 14,000 km Anycast trombone RTT and compliant DNS failover lower bound."""
    v = C_VACUUM_KM_S / FIBER_N
    km = 14_000.0
    one_way_ms = (km / v) * 1000.0  # 68.55 ms
    rtt_ms = 2.0 * one_way_ms  # 137.11 ms
    local_pni_rtt_ms = 8.0

    # arith.py dnswait 10 3 60
    probe_s = 10
    fail_count = 3
    ttl_s = 60
    dns_failover_s = probe_s * fail_count + ttl_s  # 90 s

    return {
        "trombone_km": km,
        "trombone_one_way_ms": round(one_way_ms, 2),
        "trombone_rtt_ms": round(rtt_ms, 2),
        "local_pni_rtt_ms": local_pni_rtt_ms,
        "trombone_slowdown_x": round(rtt_ms / local_pni_rtt_ms, 1),
        "dns_compliant_failover_s": dns_failover_s,
        "maglev_table_slots": 65_537,
        "unimog_second_hop_pct_cap": 1.0,
    }


# ---------------------------------------------------------------------------
# Model 3: Peering 8% Loss Mathis Collapse & Anti-Self-Lockout PoP Floor
# ---------------------------------------------------------------------------

def peering_loss_mathis_and_headroom_model():
    """Reproduce NET-11 §5.1 Mathis 0.01% vs 8% loss and 4-PoP headroom / floor."""
    mss_b = 1460
    rtt_s = 0.060  # 60 ms

    def mathis_mbps(loss_pct):
        p = loss_pct / 100.0
        return (mss_b * 8.0) / (rtt_s * math.sqrt(p)) / 1e6

    bw_normal = mathis_mbps(0.01)  # 19.47 Mbps
    bw_congested = mathis_mbps(8.0)  # 0.69 Mbps
    collapse_ratio = bw_normal / bw_congested  # 28.28x

    pops_n = 4
    headroom_u_max_pct = ((pops_n - 1) / pops_n) * 100.0  # 75.0%
    min_active_pop_floor_pct = 75.0
    max_auto_withdraw_pct = 100.0 - min_active_pop_floor_pct  # 25.0%

    return {
        "mss_bytes": mss_b,
        "rtt_ms": 60.0,
        "mathis_0_01pct_mbps": round(bw_normal, 2),
        "mathis_8pct_mbps": round(bw_congested, 2),
        "throughput_collapse_x": round(collapse_ratio, 2),
        "pops_n": pops_n,
        "headroom_u_max_pct": round(headroom_u_max_pct, 1),
        "min_active_pop_floor_pct": min_active_pop_floor_pct,
        "max_auto_withdraw_pct": max_auto_withdraw_pct,
        "well_known_communities": {
            "GSHUT": "65535:0",
            "NO_EXPORT": "65535:65281",
            "BLACKHOLE": "65535:666",
        },
    }


def run_all():
    return {
        "model1_transit_and_prefixes": transit_95th_and_prefix_space_model(),
        "model2_anycast_and_dnswait": anycast_trombone_and_dnswait_model(),
        "model3_mathis_and_headroom": peering_loss_mathis_and_headroom_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_transit_and_prefixes"]
    assert m1["billing_30d_samples"] == 8640
    assert m1["exempt_burst_hours"] == 36.0
    assert m1["prefix_ip_counts"] == {"/20": 4096, "/21": 2048, "/22": 1024, "/24": 256}
    assert m1["youtube_2008_hijacked_share_pct"] == 25.0
    assert m1["verizon_2019_subblock_ratio"] == 2

    m2 = data["model2_anycast_and_dnswait"]
    assert m2["trombone_one_way_ms"] == 68.55
    assert m2["trombone_rtt_ms"] == 137.11
    assert m2["trombone_slowdown_x"] == 17.1
    assert m2["dns_compliant_failover_s"] == 90
    assert m2["maglev_table_slots"] == 65537

    m3 = data["model3_mathis_and_headroom"]
    assert m3["mathis_0_01pct_mbps"] == 19.47
    assert m3["mathis_8pct_mbps"] == 0.69
    assert abs(m3["throughput_collapse_x"] - 28.28) < 0.05
    assert m3["headroom_u_max_pct"] == 75.0
    assert m3["min_active_pop_floor_pct"] == 75.0
    assert m3["max_auto_withdraw_pct"] == 25.0
    print("SELFTEST PASS: all 3 NET-11 models verified.")


def print_text_report(data):
    m1 = data["model1_transit_and_prefixes"]
    print("=== MODEL 1: 95TH-PERCENTILE BILLING & PREFIX GEOMETRY ===")
    print(
        f"30d @ 5 min = {m1['billing_30d_samples']:,} samples -> top 5% exempt = "
        f"{m1['exempt_top5pct_samples']} samples ({m1['exempt_burst_hours']:.0f} h)"
    )
    print(
        f"Prefixes: /24={m1['prefix_ip_counts']['/24']}, /22={m1['prefix_ip_counts']['/22']:,}, "
        f"/21={m1['prefix_ip_counts']['/21']:,}, /20={m1['prefix_ip_counts']['/20']:,} | "
        f"LOCAL_PREF={m1['local_pref_ladder']}"
    )

    m2 = data["model2_anycast_and_dnswait"]
    print("\n=== MODEL 2: ANYCAST TROMBONE RTT & GEODNS FAILOVER ===")
    print(
        f"14,000 km fiber: one-way={m2['trombone_one_way_ms']:.2f} ms, RTT={m2['trombone_rtt_ms']:.2f} ms "
        f"({m2['trombone_slowdown_x']:.1f}x vs {m2['local_pni_rtt_ms']:.0f} ms local PNI)"
    )
    print(
        f"Compliant GeoDNS failover (10s*3 + 60s TTL) = {m2['dns_compliant_failover_s']} s | "
        f"Maglev table = {m2['maglev_table_slots']} slots"
    )

    m3 = data["model3_mathis_and_headroom"]
    print("\n=== MODEL 3: PEERING 8% LOSS MATHIS & ANTI-SELF-LOCKOUT ===")
    print(
        f"60 ms RTT Mathis: 0.01% -> {m3['mathis_0_01pct_mbps']:.2f} Mbps | "
        f"8% -> {m3['mathis_8pct_mbps']:.2f} Mbps ({m3['throughput_collapse_x']:.1f}x collapse)"
    )
    print(
        f"{m3['pops_n']}-PoP headroom U_max={m3['headroom_u_max_pct']:.1f}% | "
        f"min active PoP floor={m3['min_active_pop_floor_pct']:.0f}% (max withdraw {m3['max_auto_withdraw_pct']:.0f}%)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-11 quantitative models.")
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
