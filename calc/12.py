#!/usr/bin/env python3
"""Reproducible arithmetic for NET-12: Multi-DC High Availability — Fiber Bounds, Multi-AZ, Cells & Region Drain.

Models included (pure Python standard library):
  1. fiber_and_chatty_chain_model()          -- ITU-T G.652 fiber bounds (50 / 1,000 / 1,500 / 10,000 km),
                                                20-hop serial RPC amplification (10 ms -> 300 ms -> 1,958.6 ms),
                                                and Little's Law connection pool inflation (10 -> 160 conns, 16x).
  2. static_stability_and_hairpin_model()    -- Static-stability ceiling U_max = (N-1)/N (50.0% / 66.7% /
                                                75.0%), 3-AZ flat-pool 2/3 cross-AZ hairpinning (2.67 hops / 4),
                                                10,000-slot cell routing, and L7 single-hop proxy latency.
  3. region_drain_convergence_and_hybrid()   -- Six-layer failover ladder (35 ms SRv6 -> 150 ms BFD -> 0.5 s L7
                                                -> 15 s Anycast -> 150 s GSLB -> 600 s stale client), AWS DX
                                                BFD (900 ms), IPsec VTI MSS 1360 B, and ULA 40-bit collision.
"""

import argparse
import json
import math
import sys

C_VACUUM_KM_S = 299_792.458
FIBER_N = 1.468


# ---------------------------------------------------------------------------
# Model 1: Fiber Propagation, 20x Serial Call Amplification & Little's Law
# ---------------------------------------------------------------------------

def fiber_and_chatty_chain_model():
    """Quantify G.652 fiber bounds, 20 serial RPCs, and Little's Law pool blowup."""
    v = C_VACUUM_KM_S / FIBER_N  # 204,218.3 km/s
    one_way_us_per_km = 1e6 / v  # 4.90 us/km
    rtt_us_per_km = 2.0 * one_way_us_per_km  # 9.79 us/km

    fiber_rows = []
    for km in [50, 1000, 1500, 10000]:
        ow = (km / v) * 1000.0
        fiber_rows.append({
            "km": km,
            "one_way_ms": round(ow, 2),
            "rtt_ms": round(2.0 * ow, 2),
        })

    k_calls = 20
    chain_rows = [
        {"tier": "Same AZ (0.5 ms RTT)", "rtt_ms": 0.5, "total_net_ms": round(k_calls * 0.5, 1)},
        {"tier": "Metro Multi-AZ (2.0 ms RTT)", "rtt_ms": 2.0, "total_net_ms": round(k_calls * 2.0, 1)},
        {"tier": "1,000 km pure fiber (9.79 ms)", "rtt_ms": 9.79, "total_net_ms": round(k_calls * 9.79, 1)},
        {"tier": "1,500 km cross-region (15.0 ms)", "rtt_ms": 15.0, "total_net_ms": round(k_calls * 15.0, 1)},
        {"tier": "10,000 km trans-Pacific (97.93 ms)", "rtt_ms": 97.93, "total_net_ms": round(k_calls * 97.93, 1)},
    ]

    # Little's Law L = lambda * W at 2,000 QPS
    qps = 2_000.0
    l_local = qps * 0.005  # 10 active conns
    l_remote = qps * 0.080  # 160 active conns (5-step SQL over 15 ms RTT)

    return {
        "v_fiber_km_s": round(v, 1),
        "one_way_us_per_km": round(one_way_us_per_km, 2),
        "rtt_us_per_km": round(rtt_us_per_km, 2),
        "fiber_rows": fiber_rows,
        "serial_calls_k": k_calls,
        "chain_rows": chain_rows,
        "littles_law": {
            "qps": int(qps),
            "local_hold_ms": 5.0,
            "local_active_conns": int(l_local),
            "remote_hold_ms": 80.0,
            "remote_active_conns": int(l_remote),
            "inflation_factor_x": round(l_remote / l_local, 1),
        },
    }


# ---------------------------------------------------------------------------
# Model 2: Static Stability, Cross-AZ Hairpinning & Cell Routing Latency
# ---------------------------------------------------------------------------

def static_stability_and_hairpin_model():
    """Compute Multi-AZ U_max, 3-AZ hairpinning waste, and Cell L7 proxy savings."""
    headrooms = []
    for n in [2, 3, 4]:
        headrooms.append({"domains_n": n, "u_max_pct": round((n - 1) / n * 100.0, 1)})

    # 3-AZ flat pool hairpinning
    local_hit_prob = 1.0 / 3.0
    cross_az_prob = 2.0 / 3.0
    avg_cross_hops_in_4 = 4.0 * cross_az_prob  # 2.67

    # Cell L7 single-hop proxy vs cross-region chatty call
    roaming_l7_proxy_ms = 14.69 + 20 * 0.5  # 24.69 ms (~25 ms)
    pseudo_active_active_ms = 15.0 + 20 * 15.0  # 315.0 ms

    # Shuffle-sharding blast radius example (N = 8 cells, k = 2 per tenant)
    n_cells = 8
    shuffle_blast_pct = (1.0 / math.comb(n_cells, 2)) * 100.0  # 1/28 = 3.57%

    return {
        "headrooms": headrooms,
        "flat_3az_local_hit_pct": round(local_hit_prob * 100.0, 1),
        "flat_3az_cross_az_pct": round(cross_az_prob * 100.0, 1),
        "flat_3az_4hop_avg_cross_az": round(avg_cross_hops_in_4, 2),
        "cell_virtual_slots": 10_000,
        "roaming_l7_single_hop_ms": round(roaming_l7_proxy_ms, 2),
        "pseudo_aa_chatty_ms": round(pseudo_active_active_ms, 1),
        "shuffle_shard_n8_k2_blast_pct": round(shuffle_blast_pct, 2),
    }


# ---------------------------------------------------------------------------
# Model 3: Six-Layer Failover Ladder, Hybrid BFD & IPsec VTI / ULA Bounds
# ---------------------------------------------------------------------------

def region_drain_convergence_and_hybrid():
    """Compare six-layer failover windows and hybrid cloud DX/IPsec/ULA parameters."""
    bfd_self_ms = 50 * 3  # 150 ms
    bfd_aws_dx_ms = 300 * 3  # 900 ms
    gslb_compliant_s = 30 * 3 + 60  # 150 s (2.50 min)

    ladder = [
        ("SRv6 TI-LFA optical/backbone", 0.035),
        ("Private DX eBGP + hardware BFD (50ms x 3)", bfd_self_ms / 1000.0),
        ("L7 cell gateway reverse proxy", 0.5),
        ("AWS Direct Connect BFD (300ms x 3)", bfd_aws_dx_ms / 1000.0),
        ("Anycast / NLB health withdraw", 15.0),
        ("Authoritative GSLB compliant (30s*3 + 60s)", float(gslb_compliant_s)),
        ("Non-compliant stale DNS / H2 client", 600.0),
    ]

    ipsec_safe_mtu = 1400
    ipsec_tcp_mss = ipsec_safe_mtu - 40  # 1360 B
    ula_collision_prob = 1.0 / (1 << 40)  # 9.09e-13 < 1e-12

    return {
        "bfd_self_ms": bfd_self_ms,
        "bfd_aws_dx_ms": bfd_aws_dx_ms,
        "gslb_compliant_s": gslb_compliant_s,
        "gslb_compliant_min": round(gslb_compliant_s / 60.0, 2),
        "convergence_ladder_s": [{"layer": k, "seconds": v} for k, v in ladder],
        "ipsec_vti_mtu": ipsec_safe_mtu,
        "ipsec_vti_tcp_mss": ipsec_tcp_mss,
        "ipv6_ula_40bit_collision_prob": ula_collision_prob,
    }


def run_all():
    return {
        "model1_fiber_and_chatty": fiber_and_chatty_chain_model(),
        "model2_static_stability_cells": static_stability_and_hairpin_model(),
        "model3_drain_and_hybrid": region_drain_convergence_and_hybrid(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_fiber_and_chatty"]
    assert m1["v_fiber_km_s"] == 204218.3
    assert m1["one_way_us_per_km"] == 4.9 and m1["rtt_us_per_km"] == 9.79
    fr = {r["km"]: (r["one_way_ms"], r["rtt_ms"]) for r in m1["fiber_rows"]}
    assert fr[50] == (0.24, 0.49)
    assert fr[1000] == (4.9, 9.79)
    assert fr[1500] == (7.35, 14.69)
    assert fr[10000] == (48.97, 97.93)
    totals = [r["total_net_ms"] for r in m1["chain_rows"]]
    assert totals == [10.0, 40.0, 195.8, 300.0, 1958.6], totals
    ll = m1["littles_law"]
    assert (ll["local_active_conns"], ll["remote_active_conns"], ll["inflation_factor_x"]) == (10, 160, 16.0)

    m2 = data["model2_static_stability_cells"]
    hr = {r["domains_n"]: r["u_max_pct"] for r in m2["headrooms"]}
    assert hr == {2: 50.0, 3: 66.7, 4: 75.0}
    assert m2["flat_3az_cross_az_pct"] == 66.7
    assert m2["flat_3az_4hop_avg_cross_az"] == 2.67
    assert m2["roaming_l7_single_hop_ms"] == 24.69
    assert m2["pseudo_aa_chatty_ms"] == 315.0

    m3 = data["model3_drain_and_hybrid"]
    assert m3["bfd_self_ms"] == 150 and m3["bfd_aws_dx_ms"] == 900
    assert m3["gslb_compliant_s"] == 150 and m3["gslb_compliant_min"] == 2.5
    assert m3["ipsec_vti_tcp_mss"] == 1360
    assert m3["ipv6_ula_40bit_collision_prob"] < 1e-12
    print("SELFTEST PASS: all 3 NET-12 models verified.")


def print_text_report(data):
    m1 = data["model1_fiber_and_chatty"]
    print("=== MODEL 1: FIBER BOUNDS, 20x SERIAL RPC & LITTLE'S LAW ===")
    print(f"G.652 fiber v = {m1['v_fiber_km_s']:,.1f} km/s ({m1['one_way_us_per_km']:.2f} us/km 1-way, {m1['rtt_us_per_km']:.2f} us/km RTT)")
    for r in m1["chain_rows"]:
        print(f"  {r['tier']:36s}: 20 x {r['rtt_ms']:5.2f} ms = {r['total_net_ms']:6.1f} ms")
    ll = m1["littles_law"]
    print(f"Little's Law @ {ll['qps']:,} QPS: {ll['local_hold_ms']:.0f} ms -> {ll['local_active_conns']} conns vs {ll['remote_hold_ms']:.0f} ms -> {ll['remote_active_conns']} conns ({ll['inflation_factor_x']:.0f}x)")

    m2 = data["model2_static_stability_cells"]
    print("\n=== MODEL 2: STATIC STABILITY, HAIRPINNING & CELLS ===")
    print("Headroom U_max: " + ", ".join(f"N={r['domains_n']}->{r['u_max_pct']:.1f}%" for r in m2["headrooms"]))
    print(
        f"3-AZ flat pool: {m2['flat_3az_cross_az_pct']:.1f}% cross-AZ ({m2['flat_3az_4hop_avg_cross_az']:.2f} hops/4) | "
        f"L7 1-hop cell proxy={m2['roaming_l7_single_hop_ms']:.2f} ms vs pseudo-AA={m2['pseudo_aa_chatty_ms']:.0f} ms"
    )

    m3 = data["model3_drain_and_hybrid"]
    print("\n=== MODEL 3: REGION DRAIN CONVERGENCE & HYBRID IPSEC ===")
    for item in m3["convergence_ladder_s"]:
        print(f"  {item['layer']:44s}: {item['seconds']:6.3f} s")
    print(f"IPsec VTI MTU={m3['ipsec_vti_mtu']} B -> TCP MSS={m3['ipsec_vti_tcp_mss']} B | ULA 40-bit collision={m3['ipv6_ula_40bit_collision_prob']:.2e}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-12 quantitative models.")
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
