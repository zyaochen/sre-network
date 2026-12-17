#!/usr/bin/env python3
"""Reproducible arithmetic for NET-02: IP Routing & Forwarding — LPM, PBR, ECMP & Asymmetric Paths.

Models included (pure Python standard library):
  1. cidr_and_lpm_model()             -- CIDR usable hosts for /24 (RFC vs cloud VPC) and /25, plus
                                         LPM more-specific /25 hijack fraction over /24 (50%).
  2. ecmp_birthday_collision_model()  -- Birthday-paradox collision probability for m=16 and m=64
                                         equal-cost paths across k=2..16 elephant flows.
  3. resilient_nexthop_remap_model()  -- Flow remapping on 16 -> 15 path failure: naive modulo hash
                                         (15/16 = 93.75%) vs Linux 5.13 resilient buckets=128 (6.25%).
  4. rp_filter_and_eyeballs_model()   -- Linux max(all, iface) rp_filter evaluation trap and RFC 8305
                                         Happy Eyeballs v2 +250 ms fallback latency over IPv6 blackhole.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: CIDR Subnet Host Counts & LPM Split Hijack
# ---------------------------------------------------------------------------

def cidr_and_lpm_model():
    """Compute CIDR total/usable hosts and /25-over-/24 LPM hijack share."""
    def hosts(prefix, reserved):
        total = 1 << (32 - prefix)
        return {"prefix": f"/{prefix}", "reserved": reserved, "total": total, "usable": total - reserved}

    s24_rfc = hosts(24, 2)
    s24_cloud = hosts(24, 4)
    s25_rfc = hosts(25, 2)
    hijack_share_pct = (s25_rfc["total"] / s24_rfc["total"]) * 100.0

    return {
        "slash24_rfc": s24_rfc,
        "slash24_cloud": s24_cloud,
        "slash25_rfc": s25_rfc,
        "lpm_slash25_over_slash24_hijack_pct": round(hijack_share_pct, 2),
    }


# ---------------------------------------------------------------------------
# Model 2: ECMP Birthday-Paradox Elephant-Flow Collision Probability
# ---------------------------------------------------------------------------

def _ecmp_collision(paths, flows):
    if flows <= 1:
        return 0.0
    if flows > paths:
        return 1.0
    no_coll = 1.0
    for i in range(flows):
        no_coll *= (paths - i) / paths
    return 1.0 - no_coll


def ecmp_birthday_collision_model():
    """Reproduce the NET-02 §3.1 ECMP collision table for m=16 and m=64."""
    flow_counts = [2, 4, 6, 8, 12, 16]
    rows = []
    for k in flow_counts:
        p16 = _ecmp_collision(16, k) * 100.0
        p64 = _ecmp_collision(64, k) * 100.0
        rows.append({
            "flows": k,
            "m16_collision_pct": round(p16, 4) if k == 16 else round(p16, 2),
            "m64_collision_pct": round(p64, 2),
        })
    return {"rows": rows}


# ---------------------------------------------------------------------------
# Model 3: Modulo ECMP vs Linux 5.13 Resilient Next-Hop Group Remapping
# ---------------------------------------------------------------------------

def resilient_nexthop_remap_model():
    """Compare flow remapping when 1 of 16 ECMP paths fails (N: 16 -> 15)."""
    n_before = 16
    n_after = 15
    # Exact key remapping fraction for H mod 16 != H mod 15 over period lcm(16,15)=240
    lcm_period = n_before * n_after  # 240
    unchanged = sum(1 for h in range(lcm_period) if (h % n_before) == (h % n_after))
    modulo_remap_pct = (1.0 - unchanged / lcm_period) * 100.0  # 15/16 = 93.75%

    buckets = 128
    buckets_per_path = buckets // n_before  # 8
    untouched_buckets = buckets - buckets_per_path  # 120
    resilient_remap_pct = (buckets_per_path / buckets) * 100.0  # 6.25%
    reduction_factor = modulo_remap_pct / resilient_remap_pct  # 15.0x

    return {
        "paths_before": n_before,
        "paths_after": n_after,
        "modulo_remap_pct": round(modulo_remap_pct, 2),
        "resilient_buckets": buckets,
        "buckets_per_path": buckets_per_path,
        "untouched_buckets": untouched_buckets,
        "resilient_remap_pct": round(resilient_remap_pct, 2),
        "remap_reduction_factor": round(reduction_factor, 1),
    }


# ---------------------------------------------------------------------------
# Model 4: Linux rp_filter max() Evaluation & Happy Eyeballs v2 Fallback
# ---------------------------------------------------------------------------

def rp_filter_and_eyeballs_model():
    """Model max(all, iface) rp_filter effective value and RFC 8305 +250 ms fallback."""
    rp_cases = [
        ("all=1, iface=0 (strict trap)", 1, 0),
        ("all=2, iface=2 (loose baseline)", 2, 2),
        ("all=0, iface=0 (DSR/overlay disabled)", 0, 0),
    ]
    rp_rows = [
        {"label": label, "all": a, "iface": i, "effective": max(a, i)}
        for label, a, i in rp_cases
    ]

    ipv4_rtt_ms = 15.0
    fallback_delay_ms = 250.0  # RFC 8305 recommended connection attempt delay
    blackhole_connect_ms = fallback_delay_ms + ipv4_rtt_ms  # 265 ms
    ra_lifetime_s = 1800  # 30 min default Router Advertisement lifetime

    return {
        "rp_filter_cases": rp_rows,
        "happy_eyeballs": {
            "ipv4_rtt_ms": ipv4_rtt_ms,
            "rfc8305_fallback_ms": fallback_delay_ms,
            "blackhole_connect_ms": blackhole_connect_ms,
            "ra_default_lifetime_s": ra_lifetime_s,
            "ra_default_lifetime_min": ra_lifetime_s // 60,
        },
    }


def run_all():
    return {
        "model1_cidr_lpm": cidr_and_lpm_model(),
        "model2_ecmp_collision": ecmp_birthday_collision_model(),
        "model3_resilient_nexthop": resilient_nexthop_remap_model(),
        "model4_rp_filter_eyeballs": rp_filter_and_eyeballs_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_cidr_lpm"]
    assert m1["slash24_rfc"]["usable"] == 254
    assert m1["slash24_cloud"]["usable"] == 252
    assert m1["slash25_rfc"]["usable"] == 126
    assert m1["lpm_slash25_over_slash24_hijack_pct"] == 50.0

    m2 = {r["flows"]: r for r in data["model2_ecmp_collision"]["rows"]}
    assert m2[2]["m16_collision_pct"] == 6.25
    assert m2[4]["m16_collision_pct"] == 33.35
    assert m2[6]["m16_collision_pct"] == 65.63
    assert m2[8]["m16_collision_pct"] == 87.92
    assert m2[12]["m16_collision_pct"] == 99.69
    assert m2[16]["m16_collision_pct"] == 99.9999
    assert m2[8]["m64_collision_pct"] == 36.6
    assert m2[16]["m64_collision_pct"] == 87.1

    m3 = data["model3_resilient_nexthop"]
    assert m3["modulo_remap_pct"] == 93.75
    assert m3["resilient_remap_pct"] == 6.25
    assert m3["untouched_buckets"] == 120
    assert m3["remap_reduction_factor"] == 15.0

    m4 = data["model4_rp_filter_eyeballs"]
    assert m4["rp_filter_cases"][0]["effective"] == 1
    assert m4["rp_filter_cases"][1]["effective"] == 2
    assert m4["rp_filter_cases"][2]["effective"] == 0
    assert m4["happy_eyeballs"]["blackhole_connect_ms"] == 265.0
    assert m4["happy_eyeballs"]["ra_default_lifetime_min"] == 30
    print("SELFTEST PASS: all 4 NET-02 models verified.")


def print_text_report(data):
    m1 = data["model1_cidr_lpm"]
    print("=== MODEL 1: CIDR HOST COUNTS & LPM HIJACK ===")
    print(
        f"/24 RFC usable={m1['slash24_rfc']['usable']}, cloud VPC usable={m1['slash24_cloud']['usable']}, "
        f"/25 RFC usable={m1['slash25_rfc']['usable']} | /25 steals {m1['lpm_slash25_over_slash24_hijack_pct']:.1f}% of /24"
    )

    print("\n=== MODEL 2: ECMP BIRTHDAY-PARADOX COLLISION ===")
    for r in data["model2_ecmp_collision"]["rows"]:
        print(
            f"  k={r['flows']:2d} elephant flows | m=16: {r['m16_collision_pct']:8.4f}% | "
            f"m=64: {r['m64_collision_pct']:6.2f}%"
        )

    m3 = data["model3_resilient_nexthop"]
    print("\n=== MODEL 3: ECMP NEXT-HOP REMOVAL (16 -> 15) ===")
    print(
        f"Modulo hash remap: {m3['modulo_remap_pct']:.2f}% vs Resilient ({m3['resilient_buckets']} buckets): "
        f"{m3['resilient_remap_pct']:.2f}% ({m3['untouched_buckets']} untouched, {m3['remap_reduction_factor']:.0f}x less churn)"
    )

    m4 = data["model4_rp_filter_eyeballs"]
    print("\n=== MODEL 4: rp_filter max() & HAPPY EYEBALLS v2 ===")
    for r in m4["rp_filter_cases"]:
        print(f"  {r['label']:36s} -> effective={r['effective']}")
    he = m4["happy_eyeballs"]
    print(
        f"IPv6 blackhole fallback: {he['rfc8305_fallback_ms']:.0f} ms + {he['ipv4_rtt_ms']:.0f} ms IPv4 RTT "
        f"= {he['blackhole_connect_ms']:.0f} ms (RA lifetime {he['ra_default_lifetime_s']} s / {he['ra_default_lifetime_min']} min)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-02 quantitative models.")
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
