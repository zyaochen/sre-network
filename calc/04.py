#!/usr/bin/env python3
"""Reproducible arithmetic for NET-04: UDP, QUIC & Application Handshakes (DNS, TLS 1.3, HTTP/3).

Models included (pure Python standard library):
  1. dns_timeout_and_ndots_model()  -- resolv.conf timeout:5 vs timeout:1 failover (80% reduction),
                                       ndots:5 search-domain amplification (8 UDP pkts, 20 s delay
                                       on dead primary), and GSLB DNS failover lower bound (150 s).
  2. edns0_and_quic_budget_model()  -- IPv6 1280 B MTU -> EDNS0 1232 B payload ceiling, and RFC 9000
                                       1200 B Initial padding -> 3x = 3600 B anti-amplification cap.
  3. handshake_rtt_budget_model()   -- 50 ms RTT first-byte handshake budget across TCP+TLS 1.2
                                       (200 ms), TCP+TLS 1.3 (150 ms), HTTP/3 1-RTT (100 ms), and
                                       HTTP/3 0-RTT (50 ms).
  4. curl_diff_and_quic_pto_model() -- Adjacent-timestamp subtraction on the 240 ms curl -w sample
                                       (120/28/32/60 ms) and RFC 9002 QUIC PTO vs TCP 200 ms RTO.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: DNS resolv.conf Failover, ndots:5 Amplification & GSLB TTL Wait
# ---------------------------------------------------------------------------

def dns_timeout_and_ndots_model():
    """Quantify resolv.conf timeout delays, ndots search amplification, and dnswait."""
    default_timeout_s = 5.0
    default_attempts = 2
    tuned_timeout_s = 1.0

    single_dead_error_s = default_timeout_s * default_attempts  # 10 s
    default_failover_s = default_timeout_s  # 5 s
    tuned_failover_s = tuned_timeout_s  # 1 s
    failover_reduction_pct = (1.0 - tuned_failover_s / default_failover_s) * 100.0  # 80%

    # ndots:5 with 3 search suffixes -> 3 NXDOMAIN trials + 1 root = 4 rounds x (A + AAAA) = 8 pkts
    search_suffixes = 3
    rounds = search_suffixes + 1  # 4
    queries_per_round = 2  # A + AAAA
    total_udp_pkts = rounds * queries_per_round  # 8
    dead_primary_search_only_s = search_suffixes * default_timeout_s  # 15 s
    dead_primary_total_before_syn_s = rounds * default_timeout_s  # 20 s

    # GSLB DNS compliant failover lower bound: 30 s x 3 + 60 s TTL = 150 s (2.50 min)
    gslb_failover_s = 30.0 * 3 + 60.0

    return {
        "single_dead_error_s": single_dead_error_s,
        "default_failover_s": default_failover_s,
        "tuned_failover_s": tuned_failover_s,
        "failover_reduction_pct": round(failover_reduction_pct, 1),
        "ndots5_rounds": rounds,
        "ndots5_total_udp_pkts": total_udp_pkts,
        "dead_primary_search_only_s": dead_primary_search_only_s,
        "dead_primary_total_before_syn_s": dead_primary_total_before_syn_s,
        "gslb_failover_s": gslb_failover_s,
        "gslb_failover_min": round(gslb_failover_s / 60.0, 2),
    }


# ---------------------------------------------------------------------------
# Model 2: EDNS0 1232 B & QUIC 3x Anti-Amplification Budget
# ---------------------------------------------------------------------------

def edns0_and_quic_budget_model():
    """Compute EDNS0 zero-fragmentation payload and QUIC unverified 3x cap."""
    ipv6_min_mtu = 1280
    ipv6_hdr = 40
    udp_hdr = 8
    edns0_max_b = ipv6_min_mtu - ipv6_hdr - udp_hdr  # 1232 B

    quic_initial_min_b = 1200
    anti_amp_factor = 3
    quic_unverified_cap_b = quic_initial_min_b * anti_amp_factor  # 3600 B
    cert_chain_recommended_max_b = 2800
    cert_headroom_b = quic_unverified_cap_b - cert_chain_recommended_max_b  # 800 B

    return {
        "ipv6_min_mtu_b": ipv6_min_mtu,
        "edns0_max_payload_b": edns0_max_b,
        "quic_initial_min_b": quic_initial_min_b,
        "anti_amp_factor": anti_amp_factor,
        "quic_unverified_cap_b": quic_unverified_cap_b,
        "cert_chain_recommended_max_b": cert_chain_recommended_max_b,
        "remaining_handshake_headroom_b": cert_headroom_b,
    }


# ---------------------------------------------------------------------------
# Model 3: Handshake First-Byte RTT Budget at 50 ms RTT
# ---------------------------------------------------------------------------

def handshake_rtt_budget_model():
    """Compare cumulative first-byte latency at RTT = 50 ms across 4 stacks."""
    rtt_ms = 50.0
    stacks = [
        ("TCP + TLS 1.2 + HTTP", 1, 2, 1),
        ("TCP + TLS 1.3 + HTTP", 1, 1, 1),
        ("HTTP/3 (QUIC 1-RTT)", 0, 1, 1),
        ("HTTP/3 (QUIC 0-RTT)", 0, 0, 1),
    ]
    rows = []
    for label, tcp_rtts, crypto_rtts, http_rtts in stacks:
        tot_rtts = tcp_rtts + crypto_rtts + http_rtts
        rows.append({
            "label": label,
            "tcp_rtts": tcp_rtts,
            "crypto_rtts": crypto_rtts,
            "http_rtts": http_rtts,
            "total_rtts": tot_rtts,
            "total_ms": tot_rtts * rtt_ms,
        })
    saving_vs_tls12_ms = rows[0]["total_ms"] - rows[2]["total_ms"]  # 100 ms
    saving_vs_tls13_ms = rows[1]["total_ms"] - rows[2]["total_ms"]  # 50 ms
    return {
        "rtt_ms": rtt_ms,
        "stacks": rows,
        "h3_saving_vs_tls12_ms": saving_vs_tls12_ms,
        "h3_saving_vs_tls13_ms": saving_vs_tls13_ms,
    }


# ---------------------------------------------------------------------------
# Model 4: curl -w Four-Stage Subtraction & RFC 9002 QUIC PTO
# ---------------------------------------------------------------------------

def curl_diff_and_quic_pto_model():
    """Subtract adjacent curl -w timestamps (240 ms sample) and evaluate QUIC PTO."""
    t_dns = 120.0
    t_connect = 148.0
    t_appconnect = 180.0
    t_starttransfer = 240.0

    stages = {
        "dns_ms": t_dns - 0.0,
        "tcp_ms": t_connect - t_dns,
        "tls_ms": t_appconnect - t_connect,
        "ttfb_app_ms": t_starttransfer - t_appconnect,
        "total_ms": t_starttransfer,
        "dns_share_pct": round((t_dns / t_starttransfer) * 100.0, 1),
    }

    # RFC 9002 PTO = smoothed_rtt + max(4 * rttvar, 1 ms) + max_ack_delay
    srtt_ms = 28.0
    rttvar_ms = 2.0
    max_ack_delay_ms = 25.0
    pto_ms = srtt_ms + max(4.0 * rttvar_ms, 1.0) + max_ack_delay_ms  # 61 ms

    return {
        "curl_stages": stages,
        "quic_pto_example": {
            "smoothed_rtt_ms": srtt_ms,
            "rttvar_ms": rttvar_ms,
            "max_ack_delay_ms": max_ack_delay_ms,
            "pto_ms": pto_ms,
        },
    }


def run_all():
    return {
        "model1_dns_timeout_ndots": dns_timeout_and_ndots_model(),
        "model2_edns0_quic_budget": edns0_and_quic_budget_model(),
        "model3_handshake_rtt": handshake_rtt_budget_model(),
        "model4_curl_and_pto": curl_diff_and_quic_pto_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_dns_timeout_ndots"]
    assert m1["single_dead_error_s"] == 10.0
    assert m1["default_failover_s"] == 5.0
    assert m1["tuned_failover_s"] == 1.0
    assert m1["failover_reduction_pct"] == 80.0
    assert m1["ndots5_total_udp_pkts"] == 8
    assert m1["dead_primary_search_only_s"] == 15.0
    assert m1["dead_primary_total_before_syn_s"] == 20.0
    assert m1["gslb_failover_s"] == 150.0
    assert m1["gslb_failover_min"] == 2.5

    m2 = data["model2_edns0_quic_budget"]
    assert m2["edns0_max_payload_b"] == 1232
    assert m2["quic_unverified_cap_b"] == 3600
    assert m2["remaining_handshake_headroom_b"] == 800

    m3 = data["model3_handshake_rtt"]
    totals = [r["total_ms"] for r in m3["stacks"]]
    assert totals == [200.0, 150.0, 100.0, 50.0], totals
    assert m3["h3_saving_vs_tls12_ms"] == 100.0
    assert m3["h3_saving_vs_tls13_ms"] == 50.0

    m4 = data["model4_curl_and_pto"]
    cs = m4["curl_stages"]
    assert (cs["dns_ms"], cs["tcp_ms"], cs["tls_ms"], cs["ttfb_app_ms"]) == (120.0, 28.0, 32.0, 60.0)
    assert cs["dns_share_pct"] == 50.0
    assert m4["quic_pto_example"]["pto_ms"] == 61.0
    print("SELFTEST PASS: all 4 NET-04 models verified.")


def print_text_report(data):
    m1 = data["model1_dns_timeout_ndots"]
    print("=== MODEL 1: DNS FAILOVER, ndots:5 & GSLB TTL ===")
    print(
        f"Primary dead failover: {m1['default_failover_s']:.0f} s -> {m1['tuned_failover_s']:.0f} s "
        f"(-{m1['failover_reduction_pct']:.0f}%) | single dead error: {m1['single_dead_error_s']:.0f} s"
    )
    print(
        f"ndots:5 (3 suffixes): {m1['ndots5_rounds']} rounds = {m1['ndots5_total_udp_pkts']} UDP pkts "
        f"(dead primary: {m1['dead_primary_search_only_s']:.0f} s search -> {m1['dead_primary_total_before_syn_s']:.0f} s total)"
    )
    print(f"GSLB compliant failover (30s*3 + 60s): {m1['gslb_failover_s']:.0f} s ({m1['gslb_failover_min']:.2f} min)")

    m2 = data["model2_edns0_quic_budget"]
    print("\n=== MODEL 2: EDNS0 & QUIC ANTI-AMPLIFICATION BUDGET ===")
    print(
        f"EDNS0 zero-frag max = {m2['edns0_max_payload_b']} B (IPv6 1280 - 40 - 8) | "
        f"QUIC 3x cap = {m2['quic_unverified_cap_b']} B (cert budget <= {m2['cert_chain_recommended_max_b']} B)"
    )

    m3 = data["model3_handshake_rtt"]
    print(f"\n=== MODEL 3: FIRST-BYTE HANDSHAKE BUDGET (RTT={m3['rtt_ms']:.0f} ms) ===")
    for s in m3["stacks"]:
        print(f"  {s['label']:24s}: {s['total_rtts']} RTT = {s['total_ms']:5.0f} ms")

    m4 = data["model4_curl_and_pto"]
    cs = m4["curl_stages"]
    print("\n=== MODEL 4: curl -w STAGE DIFF & QUIC PTO ===")
    print(
        f"240 ms sample: DNS={cs['dns_ms']:.0f} ms ({cs['dns_share_pct']:.0f}%), "
        f"TCP={cs['tcp_ms']:.0f} ms, TLS={cs['tls_ms']:.0f} ms, App/TTFB={cs['ttfb_app_ms']:.0f} ms"
    )
    pto = m4["quic_pto_example"]
    print(f"QUIC PTO (srtt={pto['smoothed_rtt_ms']:.0f}ms, rttvar={pto['rttvar_ms']:.0f}ms, mad={pto['max_ack_delay_ms']:.0f}ms) = {pto['pto_ms']:.0f} ms")


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-04 quantitative models.")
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
