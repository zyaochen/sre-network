#!/usr/bin/env python3
"""Reproducible arithmetic for NET-19: RDMA & Lossless Ethernet — InfiniBand, RoCEv2, PFC Headroom & DCQCN.

Models included (pure Python standard library):
  1. gobackn_vs_sr_loss_model()      -- 400 Gbps / 4096 B Go-Back-N efficiency (W=250 pure NAK vs W_eff=5,345
                                        with 10% 4.19 ms tail timeout): 0.01% loss -> 65.2%, 0.1% loss -> 15.7%,
                                        1.0% loss -> 1.8%, compared against ideal selective repeat (1 - p).
  2. pfc_xoff_headroom_model()       -- Exact IEEE 802.1Qbb XOFF headroom across 100G/400G/800G and 100/500 m
                                        fiber (400G/100 m = 117,415 B / 114.7 KiB; 800G/500 m = 618,120 B /
                                        603.6 KiB, consuming 39.56 MB = 24.0% of a 64-port 165 MB ASIC SRAM).
  3. dcqcn_waterline_and_tos_model() -- Monotonic waterline check K_min < K_max < PFC_XOFF < Port_Max,
                                        10-25 us ECN RTT in-flight bytes (500 KB - 1.25 MB @ 400G), DSCP 26 +
                                        ECT(0) -> ToS 106 (0x6a), and DCQCN marking / rate cut formulas.
"""

import argparse
import json
import sys

C_VACUUM_KM_S = 299_792.458
FIBER_N = 1.468


# ---------------------------------------------------------------------------
# Model 1: Go-Back-N vs Selective Repeat Throughput Under Micro-Loss (400G)
# ---------------------------------------------------------------------------

def gobackn_vs_sr_loss_model():
    """Quantify 400 Gbps Go-Back-N collapse with NAK window and 10% tail timeout."""
    bw_bps = 400e9
    payload_b = 4096
    pkt_time_ns = (payload_b * 8.0 / bw_bps) * 1e9  # 81.92 ns

    w_nak = 250  # ~20.48 us pipeline flush
    t_to10_ms = 4.096e-3 * (1 << 10)  # 4.1943 ms
    w_timeout = round((t_to10_ms * 1e-3) / (pkt_time_ns * 1e-9))  # 51,200 slots
    w_eff_mixed = 0.9 * w_nak + 0.1 * w_timeout  # 5,345 slots

    t_to14_ms = 4.096e-3 * (1 << 14)  # 67.11 ms (perftest default)
    t_to20_s = 4.096e-6 * (1 << 20)  # 4.295 s (NCCL default)

    rows = []
    for loss_pct in [0.0, 0.01, 0.1, 0.5, 1.0]:
        p = loss_pct / 100.0
        eta_sr = (1.0 - p) * 100.0
        eta_nak = ((1.0 - p) / (1.0 + w_nak * p)) * 100.0
        eta_mixed = ((1.0 - p) / (1.0 + w_eff_mixed * p)) * 100.0
        rows.append({
            "loss_pct": loss_pct,
            "sr_pct": round(eta_sr, 2),
            "gbn_nak_only_pct": round(eta_nak, 1),
            "gbn_10pct_tail_pct": round(eta_mixed, 1),
        })

    return {
        "pkt_time_ns_4096b_400g": round(pkt_time_ns, 2),
        "w_nak_pkts": w_nak,
        "w_timeout10_pkts": w_timeout,
        "w_eff_mixed_pkts": int(w_eff_mixed),
        "hw_timeout_10_ms": round(t_to10_ms, 2),
        "hw_timeout_14_ms": round(t_to14_ms, 2),
        "hw_timeout_20_s": round(t_to20_s, 2),
        "loss_curve": rows,
    }


# ---------------------------------------------------------------------------
# Model 2: IEEE 802.1Qbb PFC XOFF Headroom & 64-Port ASIC SRAM Footprint
# ---------------------------------------------------------------------------

def pfc_xoff_headroom_model():
    """Reproduce all 5 arith.py pfc profiles and 64-port Tomahawk 5 SRAM impact."""
    v_m_per_s = (C_VACUUM_KM_S / FIBER_N) * 1000.0
    t_dev_ns = 1200.0
    mtu_b = 4224

    cases = [
        ("100G / 100 m", 100.0, 100.0),
        ("400G / 100 m", 400.0, 100.0),
        ("400G / 500 m", 400.0, 500.0),
        ("800G / 100 m", 800.0, 100.0),
        ("800G / 500 m", 800.0, 500.0),
    ]
    rows = []
    for label, gbps, cable_m in cases:
        rtt_s = 2.0 * cable_m / v_m_per_s
        fiber_b = (gbps * 1e9 / 8.0) * rtt_s
        dev_b = (gbps * 1e9 / 8.0) * (t_dev_ns * 1e-9)
        mtu_pad_b = 2 * mtu_b
        total_b = round(fiber_b + dev_b + mtu_pad_b)
        rows.append({
            "label": label,
            "fiber_bytes": round(fiber_b),
            "dev_bytes": round(dev_b),
            "mtu_pad_bytes": mtu_pad_b,
            "total_bytes": total_b,
            "total_kib": round(total_b / 1024.0, 1),
        })

    # 64-port 800G Tomahawk 5 (165 MB SRAM) with 500 m fiber, 1 lossless prio
    th5_64p_bytes = 64 * rows[4]["total_bytes"]
    th5_64p_mb = th5_64p_bytes / 1e6  # 39.56 MB
    th5_64p_mib = th5_64p_bytes / (1024.0**2)  # 37.73 MiB
    th5_share_pct = (th5_64p_mb / 165.0) * 100.0  # 24.0%

    return {
        "rows": rows,
        "th5_64port_800g_500m_mb": round(th5_64p_mb, 2),
        "th5_64port_800g_500m_mib": round(th5_64p_mib, 2),
        "th5_165mb_sram_share_pct": round(th5_share_pct, 1),
    }


# ---------------------------------------------------------------------------
# Model 3: DCQCN Monotonic Waterlines, ECN RTT Buildup & DSCP/ToS Encoding
# ---------------------------------------------------------------------------

def dcqcn_waterline_and_tos_model():
    """Verify K_min < K_max < PFC_XOFF < Port_Max and DSCP/ECN ToS byte values."""
    k_min_kib = 200.0
    k_max_kib = 800.0
    pfc_xoff_kib = 2048.0  # 2.0 MiB typical
    headroom_kib = 114.7
    port_max_kib = pfc_xoff_kib + headroom_kib

    # In-flight bytes during 10 us - 25 us ECN-to-CNP RTT at 400 Gbps
    inflight_10us_kb = (400e9 / 8.0 * 10e-6) / 1e3  # 500 KB
    inflight_10us_kib = (400e9 / 8.0 * 10e-6) / 1024.0  # 488.3 KiB
    inflight_25us_mb = (400e9 / 8.0 * 25e-6) / 1e6  # 1.25 MB
    inflight_25us_mib = (400e9 / 8.0 * 25e-6) / (1024.0**2)  # 1.19 MiB

    # DSCP 26 (AF31) + ECT(0) (0b10) -> ToS 106 (0x6a); CNP DSCP 48 -> ToS 192 (0xc0)
    roce_tos = (26 << 2) | 0b10
    cnp_tos = 48 << 2

    # DCQCN linear marking probability at Q = 500 KiB with P_max = 10%
    p_mark_mid = 0.10 * (500.0 - k_min_kib) / (k_max_kib - k_min_kib)

    return {
        "waterlines_kib": {
            "k_min": k_min_kib,
            "k_max": k_max_kib,
            "pfc_xoff": pfc_xoff_kib,
            "port_max": round(port_max_kib, 1),
            "monotonic_ok": k_min_kib < k_max_kib < pfc_xoff_kib < port_max_kib,
        },
        "ecn_rtt_10us_400g_kib": round(inflight_10us_kib, 1),
        "ecn_rtt_10us_400g_kb": round(inflight_10us_kb, 1),
        "ecn_rtt_25us_400g_mib": round(inflight_25us_mib, 2),
        "ecn_rtt_25us_400g_mb": round(inflight_25us_mb, 2),
        "roce_dscp26_ect0_tos_dec": roce_tos,
        "roce_dscp26_ect0_tos_hex": f"0x{roce_tos:02x}",
        "cnp_dscp48_tos_dec": cnp_tos,
        "cnp_dscp48_tos_hex": f"0x{cnp_tos:02x}",
        "dcqcn_mid_queue_mark_pct": round(p_mark_mid * 100.0, 1),
        "dcqcn_cnp_rate_limit_us": 50,
        "dcqcn_rate_timer_us": 55,
    }


def run_all():
    return {
        "model1_gobackn_loss": gobackn_vs_sr_loss_model(),
        "model2_pfc_headroom": pfc_xoff_headroom_model(),
        "model3_dcqcn_waterlines": dcqcn_waterline_and_tos_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_gobackn_loss"]
    assert m1["pkt_time_ns_4096b_400g"] == 81.92
    assert m1["w_timeout10_pkts"] == 51200 and m1["w_eff_mixed_pkts"] == 5345
    assert m1["hw_timeout_10_ms"] == 4.19 and m1["hw_timeout_14_ms"] == 67.11 and m1["hw_timeout_20_s"] == 4.29
    lc = {r["loss_pct"]: r for r in m1["loss_curve"]}
    assert (lc[0.01]["gbn_nak_only_pct"], lc[0.01]["gbn_10pct_tail_pct"]) == (97.6, 65.2)
    assert (lc[0.1]["gbn_nak_only_pct"], lc[0.1]["gbn_10pct_tail_pct"]) == (79.9, 15.7)
    assert (lc[0.5]["gbn_nak_only_pct"], lc[0.5]["gbn_10pct_tail_pct"]) == (44.2, 3.6)
    assert (lc[1.0]["gbn_nak_only_pct"], lc[1.0]["gbn_10pct_tail_pct"]) == (28.3, 1.8)

    m2 = data["model2_pfc_headroom"]
    expected_pfc = [
        (35690, 34.9),
        (117415, 114.7),
        (313284, 305.9),
        (226382, 221.1),
        (618120, 603.6),
    ]
    for row, exp in zip(m2["rows"], expected_pfc):
        assert (row["total_bytes"], row["total_kib"]) == exp, row
    assert m2["rows"][1]["fiber_bytes"] == 48967 and m2["rows"][1]["dev_bytes"] == 60000 and m2["rows"][1]["mtu_pad_bytes"] == 8448
    assert m2["th5_64port_800g_500m_mb"] == 39.56 and m2["th5_64port_800g_500m_mib"] == 37.73 and m2["th5_165mb_sram_share_pct"] == 24.0

    m3 = data["model3_dcqcn_waterlines"]
    assert m3["waterlines_kib"]["monotonic_ok"] is True
    assert m3["ecn_rtt_10us_400g_kib"] == 488.3 and m3["ecn_rtt_25us_400g_mib"] == 1.19
    assert (m3["roce_dscp26_ect0_tos_dec"], m3["roce_dscp26_ect0_tos_hex"]) == (106, "0x6a")
    assert (m3["cnp_dscp48_tos_dec"], m3["cnp_dscp48_tos_hex"]) == (192, "0xc0")
    print("SELFTEST PASS: all 3 NET-19 models verified.")


def print_text_report(data):
    m1 = data["model1_gobackn_loss"]
    print("=== MODEL 1: 400G GO-BACK-N vs SELECTIVE REPEAT ===")
    print(f"4096 B @ 400G = {m1['pkt_time_ns_4096b_400g']:.2f} ns/pkt | W_nak={m1['w_nak_pkts']}, W_to10={m1['w_timeout10_pkts']:,}, W_eff={m1['w_eff_mixed_pkts']:,}")
    for r in m1["loss_curve"]:
        print(f"  loss={r['loss_pct']:4.2f}% | SR={r['sr_pct']:6.2f}% | GBN-NAK={r['gbn_nak_only_pct']:5.1f}% | GBN+10%tail={r['gbn_10pct_tail_pct']:5.1f}%")

    m2 = data["model2_pfc_headroom"]
    print("\n=== MODEL 2: IEEE 802.1Qbb PFC XOFF HEADROOM ===")
    for r in m2["rows"]:
        print(f"  {r['label']:14s}: {r['total_bytes']:>7,d} B ({r['total_kib']:5.1f} KiB) [fiber={r['fiber_bytes']:,} + dev={r['dev_bytes']:,} + 2*MTU={r['mtu_pad_bytes']:,}]")
    print(f"64-port 800G / 500 m = {m2['th5_64port_800g_500m_mb']:.2f} MB ({m2['th5_64port_800g_500m_mib']:.2f} MiB) = {m2['th5_165mb_sram_share_pct']:.1f}% of 165 MB SRAM")

    m3 = data["model3_dcqcn_waterlines"]
    print("\n=== MODEL 3: DCQCN WATERLINES & DSCP/ToS ===")
    w = m3["waterlines_kib"]
    print(f"Waterlines (KiB): K_min={w['k_min']:.0f} < K_max={w['k_max']:.0f} < XOFF={w['pfc_xoff']:.0f} < Max={w['port_max']:.1f} (ok={w['monotonic_ok']})")
    print(f"10-25 us ECN RTT @ 400G: {m3['ecn_rtt_10us_400g_kib']:.1f} KiB .. {m3['ecn_rtt_25us_400g_mib']:.2f} MiB | RoCE ToS={m3['roce_dscp26_ect0_tos_dec']} ({m3['roce_dscp26_ect0_tos_hex']}), CNP={m3['cnp_dscp48_tos_hex']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-19 quantitative models.")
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
