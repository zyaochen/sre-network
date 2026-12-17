#!/usr/bin/env python3
"""Reproducible arithmetic for NET-03: TCP Transport & Congestion Control.

Models included (pure Python standard library):
  1. syn_backoff_and_initcwnd_model() -- RFC 6298 SYN exponential backoff (127 s / 131 s), thread
                                         pileup at 10 req/s (1,270 threads), and RFC 6928 initcwnd=10
                                         first-RTT budget (14,600 B).
  2. bdp_and_window_scaling_model()   -- 10 Gbps x 50 ms BDP (59.60 MiB), throughput caps across
                                         no-wscale (10.49 Mbps), 6 MiB (503.32 Mbps), 32 MiB
                                         (2684.35 Mbps), and 128 MiB (10000 Mbps) rmem, plus PAWS wrap.
  3. nagle_and_tlp_latency_model()    -- Nagle + 40 ms Delayed ACK (25 QPS cap) and tail-loss
                                         200 ms TCP_RTO_MIN vs RACK-TLP 3 ms recovery at 1 ms RTT.
  4. mathis_throughput_cap_model()    -- Mathis single-flow upper bound at MSS=1460 B for RTT=20 ms
                                         and 50 ms across 0.001%..1% random packet loss.
  5. cubic_vs_newreno_recovery_model()-- RFC 9438 CUBIC plateau time K vs NewReno linear recovery
                                         on a 10 Gbps x 50 ms LFN (W_max = 42,808 segments).
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: SYN Exponential Backoff & RFC 6928 initcwnd
# ---------------------------------------------------------------------------

def syn_backoff_and_initcwnd_model():
    """Compute cumulative SYN retry timeouts, blocked threads, and initcwnd=10 bytes."""
    def exp_backoff_s(retries, linear_timeouts=0):
        return linear_timeouts * 1 + sum(1 << i for i in range(retries + 1))

    t_retries_6 = exp_backoff_s(6)  # 1+2+4+8+16+32+64 = 127 s
    t_linux65_6 = exp_backoff_s(6, linear_timeouts=4)  # 131 s
    t_retries_3 = exp_backoff_s(3)  # 15 s
    t_retries_2 = exp_backoff_s(2)  # 7 s

    req_rate_s = 10
    blocked_threads = req_rate_s * t_retries_6  # 1,270

    initcwnd_segs = 10
    mss_b = 1460
    initcwnd_b = initcwnd_segs * mss_b  # 14,600 B

    return {
        "syn_retries_6_exp_s": t_retries_6,
        "syn_retries_6_linux65_s": t_linux65_6,
        "syn_retries_3_s": t_retries_3,
        "syn_retries_2_s": t_retries_2,
        "req_rate_per_s": req_rate_s,
        "blocked_threads_at_127s": blocked_threads,
        "initcwnd_segs": initcwnd_segs,
        "mss_b": mss_b,
        "initcwnd_bytes": initcwnd_b,
        "initcwnd_kib": round(initcwnd_b / 1024.0, 1),
    }


# ---------------------------------------------------------------------------
# Model 2: BDP, RFC 7323 Window Scaling & Linux tcp_rmem Tiers
# ---------------------------------------------------------------------------

def bdp_and_window_scaling_model():
    """Compute 10 Gbps x 50 ms BDP and single-flow caps across 4 window configs."""
    bw_gbps = 10.0
    rtt_ms = 50.0
    rtt_s = rtt_ms / 1000.0
    bdp_bytes = bw_gbps * 1e9 / 8.0 * rtt_s  # 62,500,000 B
    bdp_mib = bdp_bytes / (1024.0**2)  # 59.60 MiB
    bdp_segs_1460 = round(bdp_bytes / 1460.0)  # 42,808

    # With tcp_adv_win_scale=1, effective advertised rwnd = 50% of rmem
    tiers = [
        ("No wscale (16-bit max 65,535 B)", 65_535, 65_535),
        ("Linux default 6 MiB rmem (eff 3 MiB)", 6 * 1024**2, 3 * 1024**2),
        ("Tuned 32 MiB rmem (eff 16 MiB)", 32 * 1024**2, 16 * 1024**2),
        ("Tuned 128 MiB rmem (eff 64 MiB >= BDP)", 128 * 1024**2, 64 * 1024**2),
    ]
    rows = []
    for label, rmem_b, eff_rwnd_b in tiers:
        raw_mbps = (eff_rwnd_b * 8.0) / rtt_s / 1e6
        capped_mbps = min(bw_gbps * 1000.0, raw_mbps)
        rows.append({
            "label": label,
            "rmem_bytes": rmem_b,
            "eff_rwnd_bytes": eff_rwnd_b,
            "max_throughput_mbps": round(capped_mbps, 2),
        })

    max_rfc7323_win_b = 65_535 * (1 << 14)  # 1,073,725,440 B
    seq32_wrap_s = ((1 << 32) * 8.0) / (bw_gbps * 1e9)  # 3.436 s

    return {
        "bw_gbps": bw_gbps,
        "rtt_ms": rtt_ms,
        "bdp_bytes": int(bdp_bytes),
        "bdp_mib": round(bdp_mib, 2),
        "bdp_segs_1460": bdp_segs_1460,
        "tiers": rows,
        "max_rfc7323_window_bytes": max_rfc7323_win_b,
        "seq32_wrap_s_at_10g": round(seq32_wrap_s, 1),
    }


# ---------------------------------------------------------------------------
# Model 3: Nagle + Delayed ACK (40 ms) & Tail Loss RTO (200 ms) vs RACK-TLP
# ---------------------------------------------------------------------------

def nagle_and_tlp_latency_model():
    """Quantify 40 ms Nagle/Delayed-ACK QPS cap and 200 ms RTO vs 3 ms TLP."""
    ato_ms = 40.0
    serial_qps_cap = 1000.0 / ato_ms  # 25 QPS

    intra_dc_rtt_ms = 1.0
    tcp_rto_min_ms = 200.0
    rto_amplification = tcp_rto_min_ms / intra_dc_rtt_ms  # 200x
    tlp_pto_ms = 2.0 * intra_dc_rtt_ms  # 2 ms
    tlp_recovery_ms = tlp_pto_ms + intra_dc_rtt_ms  # 3 ms

    return {
        "delayed_ack_ato_ms": ato_ms,
        "nagle_serial_qps_cap": serial_qps_cap,
        "intra_dc_rtt_ms": intra_dc_rtt_ms,
        "tcp_rto_min_ms": tcp_rto_min_ms,
        "rto_amplification_x": rto_amplification,
        "tlp_pto_ms": tlp_pto_ms,
        "tlp_recovery_ms": tlp_recovery_ms,
    }


# ---------------------------------------------------------------------------
# Model 4: Mathis Macroscopic Single-Flow TCP Throughput Bound (C = 1)
# ---------------------------------------------------------------------------

def mathis_throughput_cap_model():
    """Compute BW_max <= (MSS * 8) / (RTT * sqrt(p)) for RTT=20 ms and 50 ms."""
    mss_b = 1460
    loss_pcts = [0.001, 0.01, 0.1, 1.0]
    rows = []
    for lp in loss_pcts:
        p = lp / 100.0
        mbps_20 = (mss_b * 8.0) / (0.020 * math.sqrt(p)) / 1e6
        mbps_50 = (mss_b * 8.0) / (0.050 * math.sqrt(p)) / 1e6
        rows.append({
            "loss_pct": lp,
            "rtt_20ms_mbps": round(mbps_20, 2),
            "rtt_50ms_mbps": round(mbps_50, 2),
        })
    return {"mss_b": mss_b, "rows": rows}


# ---------------------------------------------------------------------------
# Model 5: RFC 9438 CUBIC Recovery Time K vs NewReno Linear Climb
# ---------------------------------------------------------------------------

def cubic_vs_newreno_recovery_model():
    """Compare CUBIC K = cbrt(W_max*(1-beta)/C) against NewReno on 10G x 50 ms."""
    w_max_segs = round(62_500_000 / 1460.0)  # 42,808 segs
    rtt_s = 0.050
    cubic_c = 0.4
    cubic_beta = 0.7

    cubic_k_s = ((w_max_segs * (1.0 - cubic_beta)) / cubic_c) ** (1.0 / 3.0)
    newreno_halved_segs = w_max_segs / 2.0
    newreno_recover_s = newreno_halved_segs * rtt_s  # +1 MSS per RTT -> >1,000 s

    return {
        "w_max_segs": w_max_segs,
        "cubic_c": cubic_c,
        "cubic_beta": cubic_beta,
        "cubic_k_s": round(cubic_k_s, 2),
        "newreno_recover_s": round(newreno_recover_s, 1),
        "speedup_x": round(newreno_recover_s / cubic_k_s, 1),
    }


def run_all():
    return {
        "model1_syn_backoff_initcwnd": syn_backoff_and_initcwnd_model(),
        "model2_bdp_wscale": bdp_and_window_scaling_model(),
        "model3_nagle_tlp": nagle_and_tlp_latency_model(),
        "model4_mathis": mathis_throughput_cap_model(),
        "model5_cubic_recovery": cubic_vs_newreno_recovery_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_syn_backoff_initcwnd"]
    assert m1["syn_retries_6_exp_s"] == 127
    assert m1["syn_retries_6_linux65_s"] == 131
    assert m1["syn_retries_3_s"] == 15
    assert m1["syn_retries_2_s"] == 7
    assert m1["blocked_threads_at_127s"] == 1270
    assert m1["initcwnd_bytes"] == 14600
    assert m1["initcwnd_kib"] == 14.3

    m2 = data["model2_bdp_wscale"]
    assert m2["bdp_bytes"] == 62_500_000
    assert m2["bdp_mib"] == 59.6
    assert m2["bdp_segs_1460"] == 42808
    caps = [t["max_throughput_mbps"] for t in m2["tiers"]]
    assert caps == [10.49, 503.32, 2684.35, 10000.0], caps
    assert m2["max_rfc7323_window_bytes"] == 1_073_725_440
    assert m2["seq32_wrap_s_at_10g"] == 3.4

    m3 = data["model3_nagle_tlp"]
    assert m3["nagle_serial_qps_cap"] == 25.0
    assert m3["rto_amplification_x"] == 200.0
    assert m3["tlp_recovery_ms"] == 3.0

    m4 = {r["loss_pct"]: r for r in data["model4_mathis"]["rows"]}
    assert m4[0.001]["rtt_20ms_mbps"] == 184.68
    assert m4[0.01]["rtt_20ms_mbps"] == 58.4
    assert m4[0.1]["rtt_20ms_mbps"] == 18.47
    assert m4[1.0]["rtt_20ms_mbps"] == 5.84
    assert m4[0.001]["rtt_50ms_mbps"] == 73.87
    assert m4[0.01]["rtt_50ms_mbps"] == 23.36
    assert m4[0.1]["rtt_50ms_mbps"] == 7.39
    assert m4[1.0]["rtt_50ms_mbps"] == 2.34

    m5 = data["model5_cubic_recovery"]
    assert abs(m5["cubic_k_s"] - 31.78) < 0.05
    assert m5["newreno_recover_s"] > 1000.0
    print("SELFTEST PASS: all 5 NET-03 models verified.")


def print_text_report(data):
    m1 = data["model1_syn_backoff_initcwnd"]
    print("=== MODEL 1: SYN BACKOFF & INITCWND=10 ===")
    print(
        f"tcp_syn_retries=6: {m1['syn_retries_6_exp_s']} s (Linux 6.5+: {m1['syn_retries_6_linux65_s']} s) | "
        f"retries=3: {m1['syn_retries_3_s']} s, retries=2: {m1['syn_retries_2_s']} s | "
        f"10 req/s pileup: {m1['blocked_threads_at_127s']:,} threads"
    )
    print(f"initcwnd={m1['initcwnd_segs']} x {m1['mss_b']} B = {m1['initcwnd_bytes']:,} B ({m1['initcwnd_kib']:.1f} KiB)")

    m2 = data["model2_bdp_wscale"]
    print("\n=== MODEL 2: BDP & WINDOW SCALING (10 Gbps x 50 ms) ===")
    print(f"BDP = {m2['bdp_bytes']:,} B ({m2['bdp_mib']:.2f} MiB, {m2['bdp_segs_1460']:,} segs) | 32-bit seq wrap: {m2['seq32_wrap_s_at_10g']:.1f} s")
    for t in m2["tiers"]:
        print(f"  {t['label']:40s} -> {t['max_throughput_mbps']:8.2f} Mbps")

    m3 = data["model3_nagle_tlp"]
    print("\n=== MODEL 3: NAGLE/DELAYED-ACK & RACK-TLP ===")
    print(
        f"Nagle + ato={m3['delayed_ack_ato_ms']:.0f} ms -> {m3['nagle_serial_qps_cap']:.0f} QPS cap | "
        f"Tail loss @ 1 ms RTT: RTO={m3['tcp_rto_min_ms']:.0f} ms ({m3['rto_amplification_x']:.0f}x) vs TLP={m3['tlp_recovery_ms']:.0f} ms"
    )

    print("\n=== MODEL 4: MATHIS SINGLE-FLOW UPPER BOUND (MSS=1460 B) ===")
    for r in data["model4_mathis"]["rows"]:
        print(
            f"  loss={r['loss_pct']:6.3f}% | RTT=20 ms: {r['rtt_20ms_mbps']:6.2f} Mbps | "
            f"RTT=50 ms: {r['rtt_50ms_mbps']:6.2f} Mbps"
        )

    m5 = data["model5_cubic_recovery"]
    print("\n=== MODEL 5: CUBIC vs NEWRENO RECOVERY (W_max=42,808 segs) ===")
    print(
        f"CUBIC K = {m5['cubic_k_s']:.2f} s vs NewReno linear = {m5['newreno_recover_s']:.1f} s ({m5['speedup_x']:.1f}x faster)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-03 quantitative models.")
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
