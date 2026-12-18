#!/usr/bin/env python3
"""Reproducible arithmetic for NET-09: Microbursts & High-Speed Data Planes (Shallow Buffer, Incast, ECN, DPDK, XDP).

Models included (pure Python standard library):
  1. dilution_and_asic_buffer_model() -- 60 s SNMP dilution of a 50 us 100G burst (1.2e6x -> 83.3 kbps),
                                         plus per-100G-port buffer & drain time across Trident 3,
                                         Tomahawk 3, Tomahawk 5, and Jericho2.
  2. dynamic_threshold_appenzeller()  -- Choudhury-Hahne MMU dynamic threshold Q_i = alpha/(1+M*alpha)
                                         (alpha=8 single-queue 88.9%; M=16 alpha=2 -> 6.06% = 1.82 MiB)
                                         and Appenzeller BDP/sqrt(N) (59.60 MiB -> 610.4 KiB).
  3. incast_burst_and_mm1_model()     -- 16x25G -> 100G 50 us Incast queue buildup (1.79 MiB), 30 MiB
                                         Bufferbloat drain on 10G (25.2 ms), and M/M/1 curve (10%..99%).
  4. dctcp_k_and_pps_wall_model()     -- DCTCP shallow marking threshold K > (C*RTT)/7 (100G/100us ->
                                         179 KB / 119 pkts), cwnd scaling, and 64 B line-rate PPS wall
                                         (14.88 / 37.20 / 148.8 Mpps) vs kernel/XDP/DPDK.
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: Monitoring Dilution & Shallow vs Deep Buffer ASIC Comparison
# ---------------------------------------------------------------------------

def dilution_and_asic_buffer_model():
    """Quantify 60 s averaging dilution of a 50 us burst and ASIC per-100G buffer."""
    burst_us = 50.0
    window_s = 60.0
    port_gbps = 100.0
    burst_bytes = port_gbps * 1e9 / 8.0 * (burst_us * 1e-6)  # 625,000 B
    dilution_x = window_s / (burst_us * 1e-6)  # 1,200,000
    avg_rate_kbps = (port_gbps * 1e6) / dilution_x  # 83.33 kbps

    # Decimal MB/GB per vendor datasheet convention in NET-09 §1.2
    asics = [
        ("Broadcom Trident 3 (BCM56870)", 3.2, 32.0),
        ("Broadcom Tomahawk 3 (BCM56980)", 12.8, 64.0),
        ("Broadcom Tomahawk 5 (BCM78900)", 51.2, 165.0),
        ("Broadcom Jericho2 (BCM88690)", 4.8, 8000.0),
    ]
    asic_rows = []
    for name, cap_tbps, buf_mb in asics:
        equiv_100g_ports = cap_tbps * 10.0
        mb_per_100g = buf_mb / equiv_100g_ports
        drain_us = (mb_per_100g * 1e6 * 8.0) / 100e9 * 1e6
        asic_rows.append({
            "name": name,
            "capacity_tbps": cap_tbps,
            "buffer_mb": buf_mb,
            "mb_per_100g": round(mb_per_100g, 2),
            "drain_us": round(drain_us, 1),
        })

    return {
        "burst_us": burst_us,
        "burst_bytes": round(burst_bytes),
        "burst_mib": round(burst_bytes / (1024.0**2), 2),
        "dilution_factor": int(dilution_x),
        "avg_rate_kbps": round(avg_rate_kbps, 1),
        "asics": asic_rows,
    }


# ---------------------------------------------------------------------------
# Model 2: MMU Dynamic Threshold (alpha) & Appenzeller Buffer Scaling
# ---------------------------------------------------------------------------

def dynamic_threshold_appenzeller():
    """Compute Choudhury-Hahne dynamic threshold shares and BDP/sqrt(N)."""
    def dt_share(alpha, m_queues):
        return alpha / (1.0 + m_queues * alpha)

    s_single_a8 = dt_share(8.0, 1)  # 8/9 = 88.9%
    s_single_a1 = dt_share(1.0, 1)  # 50.0%
    s_multi_16_a2 = dt_share(2.0, 16)  # 2/33 = 6.06%

    bdp_b = 10.0 * 1e9 / 8.0 * 0.050  # 62,500,000 B
    n_flows = 10_000
    app_b = bdp_b / math.sqrt(n_flows)  # 625,000 B = 610.4 KiB

    return {
        "single_q_alpha8_pct": round(s_single_a8 * 100.0, 1),
        "single_q_alpha8_of_32mib": round(32.0 * s_single_a8, 1),
        "single_q_alpha1_pct": round(s_single_a1 * 100.0, 1),
        "multi16_alpha2_pct": round(s_multi_16_a2 * 100.0, 2),
        "multi16_alpha2_of_30mib": round(30.0 * s_multi_16_a2, 2),
        "appenzeller_full_bdp_mib": round(bdp_b / (1024.0**2), 2),
        "appenzeller_n10k_kib": round(app_b / 1024.0, 1),
    }


# ---------------------------------------------------------------------------
# Model 3: TCP Incast Fan-In Buildup, Bufferbloat Drain & M/M/1 Curve
# ---------------------------------------------------------------------------

def incast_burst_and_mm1_model():
    """Quantify 16x25G->100G 50 us Incast buildup, 30 MiB drain, and M/M/1 sojourn."""
    fan_in = 16
    in_gbps = 25.0
    out_gbps = 100.0
    dur_us = 50.0
    net_gbps = fan_in * in_gbps - out_gbps  # 300 Gbps
    buildup_b = net_gbps * 1e9 / 8.0 * (dur_us * 1e-6)  # 1,875,000 B

    # Bufferbloat drain: 30 MiB on 10 Gbps link
    bloat_ms = (30.0 * (1024.0**2) * 8.0) / 10e9 * 1000.0  # 25.17 ms -> 25.2 ms

    service_us = 10.0
    mm1_rows = []
    for util in [10, 30, 50, 70, 80, 90, 95, 99]:
        rho = util / 100.0
        sojourn = service_us / (1.0 - rho)
        mm1_rows.append({"util_pct": util, "sojourn_us": round(sojourn, 1)})

    return {
        "incast_net_gbps": net_gbps,
        "incast_buildup_bytes": round(buildup_b),
        "incast_buildup_mib": round(buildup_b / (1024.0**2), 2),
        "bufferbloat_30mib_10g_drain_ms": round(bloat_ms, 1),
        "mm1_service_us": service_us,
        "mm1_rows": mm1_rows,
    }


# ---------------------------------------------------------------------------
# Model 4: DCTCP Marking Threshold K & 64 B Line-Rate PPS Wall
# ---------------------------------------------------------------------------

def dctcp_k_and_pps_wall_model():
    """Compute DCTCP K > (C*RTT)/7 and 64 B wire-rate PPS across 10/25/100G."""
    # 100 Gbps, RTT = 100 us -> K > (C * RTT) / 7
    k_100g_bytes = (100e9 / 8.0 * 100e-6) / 7.0  # 178,571 B (~179 KB)
    k_100g_pkts = round(k_100g_bytes / 1500.0)  # 119 pkts
    k_100g_drain_us = (k_100g_bytes * 8.0) / 100e9 * 1e6  # 14.3 us

    # 64 B frame = 84 B wire = 672 bits
    pps_rows = []
    for gbps in [10, 25, 100]:
        mpps = (gbps * 1e9 / 672.0) / 1e6
        ns_per_pkt = 1000.0 / mpps
        pps_rows.append({
            "bw_gbps": gbps,
            "line_mpps": round(mpps, 2),
            "ns_per_pkt": round(ns_per_pkt, 2),
        })

    return {
        "dctcp_k_100g_100us_kb": round(k_100g_bytes / 1000.0),
        "dctcp_k_100g_100us_pkts": k_100g_pkts,
        "dctcp_k_100g_drain_us": round(k_100g_drain_us, 1),
        "dctcp_cwnd_mult_alpha_0_1": 1.0 - 0.1 / 2.0,
        "dctcp_cwnd_mult_alpha_1_0": 1.0 - 1.0 / 2.0,
        "line_rate_64b_pps": pps_rows,
        "co_next_single_core_mpps": {
            "ipvs_l4lb": 1.2,
            "conntrack_iptables": 1.8,
            "katran_xdp_tx": 5.2,
            "native_xdp_drop": 24.0,
            "dpdk_drop": 43.5,
        },
    }


def run_all():
    return {
        "model1_dilution_asic": dilution_and_asic_buffer_model(),
        "model2_dt_appenzeller": dynamic_threshold_appenzeller(),
        "model3_incast_mm1": incast_burst_and_mm1_model(),
        "model4_dctcp_pps": dctcp_k_and_pps_wall_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_dilution_asic"]
    assert m1["burst_bytes"] == 625_000
    assert m1["burst_mib"] == 0.6
    assert m1["dilution_factor"] == 1_200_000
    assert m1["avg_rate_kbps"] == 83.3
    asics = {a["name"]: a for a in m1["asics"]}
    assert asics["Broadcom Trident 3 (BCM56870)"]["mb_per_100g"] == 1.0 and asics["Broadcom Trident 3 (BCM56870)"]["drain_us"] == 80.0
    assert asics["Broadcom Tomahawk 3 (BCM56980)"]["mb_per_100g"] == 0.5 and asics["Broadcom Tomahawk 3 (BCM56980)"]["drain_us"] == 40.0
    assert asics["Broadcom Tomahawk 5 (BCM78900)"]["mb_per_100g"] == 0.32 and asics["Broadcom Tomahawk 5 (BCM78900)"]["drain_us"] == 25.8
    assert asics["Broadcom Jericho2 (BCM88690)"]["mb_per_100g"] == 166.67

    m2 = data["model2_dt_appenzeller"]
    assert m2["single_q_alpha8_pct"] == 88.9
    assert m2["single_q_alpha8_of_32mib"] == 28.4
    assert m2["multi16_alpha2_pct"] == 6.06
    assert m2["multi16_alpha2_of_30mib"] == 1.82
    assert m2["appenzeller_full_bdp_mib"] == 59.6
    assert m2["appenzeller_n10k_kib"] == 610.4

    m3 = data["model3_incast_mm1"]
    assert m3["incast_buildup_bytes"] == 1_875_000
    assert m3["incast_buildup_mib"] == 1.79
    assert m3["bufferbloat_30mib_10g_drain_ms"] == 25.2
    mm1 = {r["util_pct"]: r["sojourn_us"] for r in m3["mm1_rows"]}
    assert mm1[80] == 50.0 and mm1[90] == 100.0 and mm1[95] == 200.0 and mm1[99] == 1000.0

    m4 = data["model4_dctcp_pps"]
    assert m4["dctcp_k_100g_100us_kb"] == 179
    assert m4["dctcp_k_100g_100us_pkts"] == 119
    assert m4["dctcp_cwnd_mult_alpha_0_1"] == 0.95
    assert m4["dctcp_cwnd_mult_alpha_1_0"] == 0.5
    pps = {r["bw_gbps"]: r["line_mpps"] for r in m4["line_rate_64b_pps"]}
    assert pps[10] == 14.88 and pps[25] == 37.2 and pps[100] == 148.81
    print("SELFTEST PASS: all 4 NET-09 models verified.")


def print_text_report(data):
    m1 = data["model1_dilution_asic"]
    print("=== MODEL 1: MONITORING DILUTION & ASIC PER-100G BUFFER ===")
    print(f"50 us 100G burst = {m1['burst_bytes']:,} B ({m1['burst_mib']:.2f} MiB) | 60 s dilution = {m1['dilution_factor']:,}x -> {m1['avg_rate_kbps']:.1f} kbps")
    for a in m1["asics"]:
        print(f"  {a['name']:32s}: {a['mb_per_100g']:6.2f} MB/100G | drain={a['drain_us']:7.1f} us")

    m2 = data["model2_dt_appenzeller"]
    print("\n=== MODEL 2: MMU DYNAMIC THRESHOLD & APPENZELLER ===")
    print(
        f"DT single-Q alpha=8: {m2['single_q_alpha8_pct']:.1f}% ({m2['single_q_alpha8_of_32mib']:.1f} MiB/32 MiB) | "
        f"M=16 alpha=2: {m2['multi16_alpha2_pct']:.2f}% ({m2['multi16_alpha2_of_30mib']:.2f} MiB/30 MiB)"
    )
    print(f"Appenzeller 10G x 50 ms: full BDP={m2['appenzeller_full_bdp_mib']:.2f} MiB, N=10k -> {m2['appenzeller_n10k_kib']:.1f} KiB")

    m3 = data["model3_incast_mm1"]
    print("\n=== MODEL 3: INCAST BUILDUP, BUFFERBLOAT & M/M/1 ===")
    print(f"16x25G->100G 50 us: {m3['incast_buildup_bytes']:,} B ({m3['incast_buildup_mib']:.2f} MiB) | 30 MiB @ 10G drain: {m3['bufferbloat_30mib_10g_drain_ms']:.1f} ms")
    print("M/M/1 (S=10 us): " + ", ".join(f"{r['util_pct']}%->{r['sojourn_us']:.1f}us" for r in m3["mm1_rows"]))

    m4 = data["model4_dctcp_pps"]
    print("\n=== MODEL 4: DCTCP THRESHOLD K & 64 B PPS WALL ===")
    print(f"DCTCP 100G/100us K > {m4['dctcp_k_100g_100us_kb']} KB ({m4['dctcp_k_100g_100us_pkts']} pkts, drain {m4['dctcp_k_100g_drain_us']:.1f} us)")
    for r in m4["line_rate_64b_pps"]:
        print(f"  {r['bw_gbps']:3d} Gbps 64 B wire rate: {r['line_mpps']:6.2f} Mpps ({r['ns_per_pkt']:5.2f} ns/pkt)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-09 quantitative models.")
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
