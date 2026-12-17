#!/usr/bin/env python3
"""Reproducible arithmetic for NET-07: Data Center Routing — BGP to the Host, eBGP, Polarization & BFD.

Models included (pure Python standard library):
  1. private_asn_and_unnumbered_model() -- RFC 6996 16-bit (1,023) vs 32-bit (94,967,295) private ASN
                                           space, and RFC 8950 Unnumbered link-address savings on a
                                           64-Spine x 512-Leaf + 10,000 dual-homed host fabric.
  2. ecmp_polarization_model()          -- Exact simulation of 10,000 flows across same-seed Leaf->Spine
                                           (4->4 causes 100% single-uplink polarization, 75% waste;
                                           6->4 wastes 50% uplinks) plus m=16/64 birthday collision.
  3. bfd_convergence_model()            -- Hardware BFD (50 ms x 3 = 150 ms) vs Host bfdd (100 ms x 3
                                           = 300 ms) vs aggressive (10 ms x 3 = 30 ms) and speedup over
                                           90 s RFC 4271 / 180 s legacy BGP Hold Timers.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: RFC 6996 Private ASN Capacity & RFC 8950 Unnumbered Savings
# ---------------------------------------------------------------------------

def private_asn_and_unnumbered_model():
    """Compute 16-bit/32-bit private ASN counts and /31 P2P links eliminated by Unnumbered."""
    asn16_count = 65534 - 64512 + 1  # 1,023
    asn32_count = 4294967294 - 4200000000 + 1  # 94,967,295

    spine_leaf_links = 64 * 512  # 32,768
    dual_homed_host_links = 10_000 * 2  # 20,000
    total_p2p_links = spine_leaf_links + dual_homed_host_links  # 52,768
    slash31_ips_saved = total_p2p_links * 2  # 105,536 IPv4 addresses

    return {
        "asn16_private_count": asn16_count,
        "asn32_private_count": asn32_count,
        "spine_leaf_links": spine_leaf_links,
        "dual_homed_host_links": dual_homed_host_links,
        "total_p2p_links": total_p2p_links,
        "slash31_ipv4_ips_saved": slash31_ips_saved,
    }


# ---------------------------------------------------------------------------
# Model 2: Cascaded ECMP Hash Polarization & Birthday-Paradox Collision
# ---------------------------------------------------------------------------

def _ecmp_collision_pct(paths, flows):
    no_coll = 1.0
    for i in range(flows):
        no_coll *= (paths - i) / paths
    return (1.0 - no_coll) * 100.0


def ecmp_polarization_model():
    """Simulate identical hash H(x) at Leaf & Spine (4->4 and 6->4) plus elephant collision."""
    total_flows = 10_000
    # Use deterministic uniform hash values H(x) = 0..9999
    # Case A: 4 Spines at Leaf, 4 uplinks at Spine-0, identical H(x) mod 4
    spine0_flows_4x4 = [h for h in range(total_flows) if (h % 4) == 0]
    counts_4x4 = [0, 0, 0, 0]
    for h in spine0_flows_4x4:
        counts_4x4[h % 4] += 1
    shares_4x4_pct = [round(c / len(spine0_flows_4x4) * 100.0, 1) for c in counts_4x4]
    idle_uplinks_4x4_pct = (sum(1 for c in counts_4x4 if c == 0) / 4.0) * 100.0

    # Case B: 6 Spines at Leaf, 4 uplinks at Spine-0, identical H(x) mod 6 then mod 4
    spine0_flows_6x4 = [h for h in range(total_flows) if (h % 6) == 0]
    counts_6x4 = [0, 0, 0, 0]
    for h in spine0_flows_6x4:
        counts_6x4[h % 4] += 1
    idle_uplinks_6x4_pct = (sum(1 for c in counts_6x4 if c == 0) / 4.0) * 100.0

    return {
        "total_flows": total_flows,
        "case_4x4": {
            "spine0_flows": len(spine0_flows_4x4),
            "uplink_shares_pct": shares_4x4_pct,
            "wasted_uplink_bw_pct": idle_uplinks_4x4_pct,
        },
        "case_6x4": {
            "spine0_flows": len(spine0_flows_6x4),
            "active_uplinks": [i for i, c in enumerate(counts_6x4) if c > 0],
            "wasted_uplink_bw_pct": idle_uplinks_6x4_pct,
        },
        "birthday_m16_k8_pct": round(_ecmp_collision_pct(16, 8), 2),
        "birthday_m64_k8_pct": round(_ecmp_collision_pct(64, 8), 2),
    }


# ---------------------------------------------------------------------------
# Model 3: BFD Detection Tiers vs BGP Hold Timer Blackhole
# ---------------------------------------------------------------------------

def bfd_convergence_model():
    """Compare BFD detection tiers against 90 s RFC 4271 and 180 s default Hold Timer."""
    bgp_rfc4271_hold_ms = 90_000
    bgp_legacy_hold_ms = 180_000

    tiers = [
        ("Switch ASIC hardware BFD (50 ms x 3)", 50, 3, 165),
        ("Host userspace bfdd (100 ms x 3)", 100, 3, 320),
        ("Over-aggressive host BFD (10 ms x 3)", 10, 3, 30),
    ]
    rows = []
    for label, rx_ms, mult, ecmp_cutover_ms in tiers:
        detect_ms = rx_ms * mult
        rows.append({
            "label": label,
            "rx_ms": rx_ms,
            "mult": mult,
            "detect_ms": detect_ms,
            "ecmp_cutover_ms": ecmp_cutover_ms,
            "speedup_vs_180s_x": round(bgp_legacy_hold_ms / detect_ms),
            "speedup_vs_90s_x": round(bgp_rfc4271_hold_ms / detect_ms),
        })
    return {
        "bgp_rfc4271_hold_ms": bgp_rfc4271_hold_ms,
        "bgp_legacy_hold_ms": bgp_legacy_hold_ms,
        "graceful_restart_s": 120,
        "tiers": rows,
    }


def run_all():
    return {
        "model1_asn_unnumbered": private_asn_and_unnumbered_model(),
        "model2_ecmp_polarization": ecmp_polarization_model(),
        "model3_bfd_convergence": bfd_convergence_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_asn_unnumbered"]
    assert m1["asn16_private_count"] == 1023
    assert m1["asn32_private_count"] == 94_967_295
    assert m1["spine_leaf_links"] == 32768
    assert m1["total_p2p_links"] == 52768
    assert m1["slash31_ipv4_ips_saved"] == 105536

    m2 = data["model2_ecmp_polarization"]
    assert m2["case_4x4"]["spine0_flows"] == 2500
    assert m2["case_4x4"]["uplink_shares_pct"] == [100.0, 0.0, 0.0, 0.0]
    assert m2["case_4x4"]["wasted_uplink_bw_pct"] == 75.0
    assert m2["case_6x4"]["active_uplinks"] == [0, 2]
    assert m2["case_6x4"]["wasted_uplink_bw_pct"] == 50.0
    assert m2["birthday_m16_k8_pct"] == 87.92
    assert m2["birthday_m64_k8_pct"] == 36.6

    m3 = data["model3_bfd_convergence"]
    assert m3["tiers"][0]["detect_ms"] == 150
    assert m3["tiers"][0]["speedup_vs_180s_x"] == 1200
    assert m3["tiers"][0]["speedup_vs_90s_x"] == 600
    assert m3["tiers"][1]["detect_ms"] == 300
    assert m3["tiers"][2]["detect_ms"] == 30
    print("SELFTEST PASS: all 3 NET-07 models verified.")


def print_text_report(data):
    m1 = data["model1_asn_unnumbered"]
    print("=== MODEL 1: PRIVATE ASN SPACE & UNNUMBERED SAVINGS ===")
    print(f"16-bit private ASNs: {m1['asn16_private_count']:,} | 32-bit private ASNs: {m1['asn32_private_count']:,}")
    print(
        f"64x512 Spine-Leaf ({m1['spine_leaf_links']:,}) + 10k dual-homed ({m1['dual_homed_host_links']:,}) "
        f"= {m1['total_p2p_links']:,} links -> saves {m1['slash31_ipv4_ips_saved']:,} /31 IPv4s"
    )

    m2 = data["model2_ecmp_polarization"]
    print("\n=== MODEL 2: CASCADED ECMP HASH POLARIZATION ===")
    print(
        f"4->4 same seed: Spine-0 shares={m2['case_4x4']['uplink_shares_pct']} "
        f"(wasted {m2['case_4x4']['wasted_uplink_bw_pct']:.0f}%) | "
        f"6->4 same seed: active={m2['case_6x4']['active_uplinks']} (wasted {m2['case_6x4']['wasted_uplink_bw_pct']:.0f}%)"
    )
    print(f"Elephant collision: m=16,k=8 -> {m2['birthday_m16_k8_pct']:.2f}% | m=64,k=8 -> {m2['birthday_m64_k8_pct']:.2f}%")

    print("\n=== MODEL 3: BFD CONVERGENCE vs BGP HOLD TIMER ===")
    for t in data["model3_bfd_convergence"]["tiers"]:
        print(
            f"  {t['label']:38s}: detect={t['detect_ms']:3d} ms, cutover~{t['ecmp_cutover_ms']:3d} ms "
            f"({t['speedup_vs_180s_x']:,}x faster than 180 s)"
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-07 quantitative models.")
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
