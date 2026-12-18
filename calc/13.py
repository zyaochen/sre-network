#!/usr/bin/env python3
"""Reproducible arithmetic for NET-13: Edge Protection & Change Guardrails — DDoS, SYN Proxy & Global Outages.

Models included (pure Python standard library):
  1. amplification_and_anycast_dilution_model() -- CISA UDP amplification factors (SSDP 30.8x .. Memcached
                                                   51,000x / 51,200x), botnet uplink needed for 1.35 Tbps
                                                   (~27 Mbps), and 200G unicast (6.75x overload, 85.2% drop)
                                                   vs 200-PoP Anycast dilution (20-35 Gbps skewed peak).
  2. state_exhaustion_and_rapid_reset_model()   -- SYN backlog fill time (65,536 @ 1 Mpps = 65.5 ms),
                                                   nf_conntrack fill time (1,048,576 @ 20 kpps = 52.4 s,
                                                   320 MiB), tcp_synack_retries=5 wait (63 s), and HTTP/2
                                                   normal ceiling (2,000 rps @ 50 ms) vs 201M/398M Rapid Reset.
  3. gre_scrubbing_and_guardrail_model()        -- GRE 24 B overhead -> 1,476 B inner MTU / 1,436 B MSS
                                                   (93.37% wire efficiency), /32 RTBH saving 255 /24 IPs,
                                                   and NRE mechanical guardrail floors (75% PoP, 300 s confirm).
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: UDP Reflection Amplification & Anycast Basin Dilution
# ---------------------------------------------------------------------------

def amplification_and_anycast_dilution_model():
    """Quantify Memcached 51,000x amplification and 1.35 Tbps unicast vs Anycast dilution."""
    memcached_req_b = 15
    memcached_resp_b = 750 * 1024  # 750 KiB
    observed_baf = memcached_resp_b / memcached_req_b  # 51,200x
    cisa_baf_cap = 51_000.0

    attack_tbps = 1.35
    attack_gbps = attack_tbps * 1000.0  # 1,350 Gbps
    botnet_uplink_mbps = (attack_gbps * 1000.0) / cisa_baf_cap  # 26.47 Mbps (~27 Mbps)

    unicast_gbps = 200.0  # 2 x 100 Gbps
    unicast_overload_x = attack_gbps / unicast_gbps  # 6.75x
    unicast_drop_pct = (1.0 - unicast_gbps / attack_gbps) * 100.0  # 85.19% (~85.2%)

    anycast_pops = 200
    anycast_avg_gbps = attack_gbps / anycast_pops  # 6.75 Gbps/PoP
    anycast_skew_3x_gbps = anycast_avg_gbps * 3.0  # 20.25 Gbps
    anycast_skew_5x_gbps = anycast_avg_gbps * 5.0  # 33.75 Gbps

    return {
        "cisa_baf": {
            "ssdp_1900": 30.8,
            "dns_53_range": [28.0, 54.0],
            "cldap_389_range": [56.0, 70.0],
            "ntp_123_monlist": 556.9,
            "memcached_11211_cisa_cap": cisa_baf_cap,
            "memcached_15b_to_750kib": observed_baf,
        },
        "github_2018_attack_gbps": attack_gbps,
        "botnet_uplink_mbps_at_51000x": round(botnet_uplink_mbps, 2),
        "unicast_200g_overload_x": round(unicast_overload_x, 2),
        "unicast_200g_drop_pct": round(unicast_drop_pct, 1),
        "anycast_200pop_avg_gbps": round(anycast_avg_gbps, 2),
        "anycast_200pop_skew_3x_5x_gbps": [round(anycast_skew_3x_gbps, 2), round(anycast_skew_5x_gbps, 2)],
    }


# ---------------------------------------------------------------------------
# Model 2: SYN/Conntrack State Exhaustion & HTTP/2 Rapid Reset
# ---------------------------------------------------------------------------

def state_exhaustion_and_rapid_reset_model():
    """Quantify SYN backlog & conntrack fill times plus HTTP/2 Rapid Reset bypass."""
    syn_backlog = 65_536
    syn_rate_pps = 1_000_000
    syn_fill_ms = (syn_backlog / syn_rate_pps) * 1000.0  # 65.54 ms

    # tcp_synack_retries = 5 -> 1 + 2 + 4 + 8 + 16 + 32 = 63 s
    synack_wait_s = sum(1 << i for i in range(6))

    ct_max = 1_048_576
    ct_rate_pps = 20_000
    ct_fill_s = ct_max / ct_rate_pps  # 52.43 s
    ct_mem_mib = (ct_max * 320.0) / (1024.0**2)  # 320.0 MiB

    # HTTP/2 normal vs Rapid Reset
    h2_max_streams = 100
    rtt_s = 0.050  # 50 ms
    h2_normal_rps = h2_max_streams / rtt_s  # 2,000 rps
    cf_bots = 20_000
    cf_peak_rps = 201_000_000
    gcp_peak_rps = 398_000_000

    return {
        "syn_backlog": syn_backlog,
        "syn_fill_ms_at_1mpps": round(syn_fill_ms, 1),
        "synack_retries5_wait_s": synack_wait_s,
        "conntrack_max": ct_max,
        "conntrack_fill_s_at_20kpps": round(ct_fill_s, 1),
        "conntrack_mem_mib": round(ct_mem_mib, 1),
        "h2_normal_cap_rps_at_50ms": int(h2_normal_rps),
        "rapid_reset_cf_peak_mrps": cf_peak_rps / 1e6,
        "rapid_reset_cf_rps_per_bot": int(cf_peak_rps / cf_bots),
        "rapid_reset_gcp_peak_mrps": gcp_peak_rps / 1e6,
    }


# ---------------------------------------------------------------------------
# Model 3: GRE Scrubbing MTU & NRE Mechanical Guardrails
# ---------------------------------------------------------------------------

def gre_scrubbing_and_guardrail_model():
    """Verify GRE 24 B MTU/MSS budget, /32 RTBH collateral preservation, and NRE floors."""
    wire_mtu = 1500
    gre_encap_b = 20 + 4  # 24 B
    inner_mtu = wire_mtu - gre_encap_b  # 1476 B
    tcp_mss = inner_mtu - 40  # 1436 B
    wire_eff_pct = tcp_mss / (wire_mtu + 38.0) * 100.0  # 93.37%

    slash24_ips = 256
    rtbh_slash32_preserved_ips = slash24_ips - 1  # 255

    return {
        "gre_encap_bytes": gre_encap_b,
        "gre_inner_mtu": inner_mtu,
        "gre_tcp_mss": tcp_mss,
        "gre_wire_efficiency_pct": round(wire_eff_pct, 2),
        "rtbh_slash32_preserved_in_slash24": rtbh_slash32_preserved_ips,
        "commit_confirmed_s": 300,
        "canary_min_soak_min": 15,
        "min_active_pop_floor_pct": 75.0,
        "max_withdraw_trip_pct": 25.0,
    }


def run_all():
    return {
        "model1_amplification_dilution": amplification_and_anycast_dilution_model(),
        "model2_state_and_rapid_reset": state_exhaustion_and_rapid_reset_model(),
        "model3_gre_and_guardrails": gre_scrubbing_and_guardrail_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_amplification_dilution"]
    assert m1["cisa_baf"]["memcached_15b_to_750kib"] == 51200.0
    assert abs(m1["botnet_uplink_mbps_at_51000x"] - 26.47) < 0.05
    assert m1["unicast_200g_overload_x"] == 6.75
    assert m1["unicast_200g_drop_pct"] == 85.2
    assert m1["anycast_200pop_avg_gbps"] == 6.75
    assert m1["anycast_200pop_skew_3x_5x_gbps"] == [20.25, 33.75]

    m2 = data["model2_state_and_rapid_reset"]
    assert m2["syn_fill_ms_at_1mpps"] == 65.5
    assert m2["synack_retries5_wait_s"] == 63
    assert m2["conntrack_fill_s_at_20kpps"] == 52.4
    assert m2["conntrack_mem_mib"] == 320.0
    assert m2["h2_normal_cap_rps_at_50ms"] == 2000
    assert m2["rapid_reset_cf_rps_per_bot"] == 10050
    assert m2["rapid_reset_gcp_peak_mrps"] == 398.0

    m3 = data["model3_gre_and_guardrails"]
    assert m3["gre_inner_mtu"] == 1476
    assert m3["gre_tcp_mss"] == 1436
    assert m3["gre_wire_efficiency_pct"] == 93.37
    assert m3["rtbh_slash32_preserved_in_slash24"] == 255
    assert m3["min_active_pop_floor_pct"] == 75.0
    print("SELFTEST PASS: all 3 NET-13 models verified.")


def print_text_report(data):
    m1 = data["model1_amplification_dilution"]
    print("=== MODEL 1: UDP AMPLIFICATION & ANYCAST DILUTION ===")
    print(
        f"Memcached BAF: 15 B -> 750 KiB = {m1['cisa_baf']['memcached_15b_to_750kib']:,.0f}x (CISA cap 51,000x) | "
        f"1.35 Tbps needs only {m1['botnet_uplink_mbps_at_51000x']:.2f} Mbps botnet uplink"
    )
    print(
        f"200 Gbps unicast: {m1['unicast_200g_overload_x']:.2f}x overload ({m1['unicast_200g_drop_pct']:.1f}% drop) | "
        f"200-PoP Anycast: avg {m1['anycast_200pop_avg_gbps']:.2f} Gbps, 3x-5x skew = {m1['anycast_200pop_skew_3x_5x_gbps']} Gbps"
    )

    m2 = data["model2_state_and_rapid_reset"]
    print("\n=== MODEL 2: STATE EXHAUSTION & HTTP/2 RAPID RESET ===")
    print(
        f"SYN backlog ({m2['syn_backlog']:,}) @ 1 Mpps fills in {m2['syn_fill_ms_at_1mpps']:.1f} ms (wait {m2['synack_retries5_wait_s']} s) | "
        f"conntrack ({m2['conntrack_max']:,}, {m2['conntrack_mem_mib']:.0f} MiB) @ 20 kpps fills in {m2['conntrack_fill_s_at_20kpps']:.1f} s"
    )
    print(
        f"HTTP/2 normal cap @ 50 ms RTT = {m2['h2_normal_cap_rps_at_50ms']:,} rps/conn | "
        f"Rapid Reset: CF {m2['rapid_reset_cf_peak_mrps']:.0f}M rps ({m2['rapid_reset_cf_rps_per_bot']:,} rps/bot), GCP {m2['rapid_reset_gcp_peak_mrps']:.0f}M rps"
    )

    m3 = data["model3_gre_and_guardrails"]
    print("\n=== MODEL 3: GRE SCRUBBING MTU & NRE GUARDRAILS ===")
    print(
        f"GRE ({m3['gre_encap_bytes']} B): inner MTU={m3['gre_inner_mtu']} B, TCP MSS={m3['gre_tcp_mss']} B "
        f"(eff={m3['gre_wire_efficiency_pct']:.2f}%) | /32 RTBH saves {m3['rtbh_slash32_preserved_in_slash24']}/256 IPs | "
        f"PoP floor={m3['min_active_pop_floor_pct']:.0f}%, commit confirmed={m3['commit_confirmed_s']} s"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-13 quantitative models.")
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
