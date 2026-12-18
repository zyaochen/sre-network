#!/usr/bin/env python3
"""Reproducible arithmetic for NET-10: DCI & Backbone — DWDM, MPLS TE, SDN (B4/SWAN), SRv6 & QoS.

Models included (pure Python standard library):
  1. fiber_dwdm_and_dom_model()       -- G.652 fiber propagation delay (1,000 / 1,350 / 9,000 km),
                                         DWDM 96x400G (38.4 Tbps) vs C-band 64x400G (25.6 Tbps), and
                                         DOM optical power dBm = 10*log10(mW) margin check.
  2. wan_bdp_and_swan_model()         -- Deep-buffer DCI BDP (100G/50ms = 596.05 MiB, 100G/150ms =
                                         1,788.14 MiB, 400G/50ms = 2,384.19 MiB) and SWAN 10% scratch
                                         capacity transition steps K = ceil(1/s) - 1 = 9.
  3. srv6_and_crypto_mtu_model()      -- SRv6 6-hop header (144 B full / 128 B Red vs 40/64 B uSID)
                                         and inner MTU/MSS/efficiency across MACsec, IPsec & SRv6.
  4. gray_failure_mathis_and_dscp()   -- Post-FEC residual loss Mathis upper bound (10 ms & 50 ms RTT,
                                         0.01% -> 23.36 Mbps) and DiffServ ToS = DSCP * 4 mapping.
"""

import argparse
import json
import math
import sys

C_VACUUM_KM_S = 299_792.458
FIBER_N = 1.468


# ---------------------------------------------------------------------------
# Model 1: Fiber Propagation, DWDM Grid Capacity & DOM Optical Power
# ---------------------------------------------------------------------------

def fiber_dwdm_and_dom_model():
    """Compute fiber RTT, DWDM spectral capacity, and optical DOM dBm conversion."""
    v = C_VACUUM_KM_S / FIBER_N
    distances = [
        ("1,000 km pure fiber", 1000.0),
        ("1,350 km land cable (1.35x)", 1350.0),
        ("9,000 km trans-Pacific", 9000.0),
    ]
    fiber_rows = []
    for label, km in distances:
        ow = (km / v) * 1000.0
        fiber_rows.append({
            "label": label,
            "km": km,
            "one_way_ms": round(ow, 2),
            "rtt_ms": round(2.0 * ow, 2),
        })

    # DWDM 75 GHz grid @ 400 Gbps/ch
    c_band_ch = int(4800 / 75)  # 64 channels
    c_band_tbps = c_band_ch * 0.4  # 25.6 Tbps
    super_cl_ch = 96
    super_cl_tbps = super_cl_ch * 0.4  # 38.4 Tbps
    super_cl_thz = (super_cl_ch * 75) / 1000.0  # 7.2 THz

    # DOM optical power from NET-10 §1.4
    rx_dbm = 10.0 * math.log10(0.0525)  # -12.80 dBm
    warn_dbm = 10.0 * math.log10(0.0501)  # -13.00 dBm
    alarm_dbm = 10.0 * math.log10(0.0398)  # -14.00 dBm

    return {
        "fiber_rows": fiber_rows,
        "dwdm": {
            "c_band_channels_75ghz": c_band_ch,
            "c_band_tbps": round(c_band_tbps, 1),
            "super_cl_channels_75ghz": super_cl_ch,
            "super_cl_tbps": round(super_cl_tbps, 1),
            "super_cl_spectrum_thz": round(super_cl_thz, 1),
        },
        "dom": {
            "rx_dbm": round(rx_dbm, 2),
            "warn_dbm": round(warn_dbm, 2),
            "alarm_dbm": round(alarm_dbm, 2),
            "margin_to_warn_db": round(rx_dbm - warn_dbm, 2),
        },
    }


# ---------------------------------------------------------------------------
# Model 2: Deep-Buffer DCI BDP & Microsoft SWAN Congestion-Free Steps
# ---------------------------------------------------------------------------

def wan_bdp_and_swan_model():
    """Compute long-fat WAN BDPs and SWAN scratch-capacity transition steps."""
    bdp_cases = [
        ("100 Gbps x 50 ms", 100.0, 50.0),
        ("100 Gbps x 150 ms", 100.0, 150.0),
        ("400 Gbps x 50 ms", 400.0, 50.0),
    ]
    rows = []
    for label, gbps, rtt_ms in bdp_cases:
        b = gbps * 1e9 / 8.0 * (rtt_ms / 1000.0)
        rows.append({
            "label": label,
            "bdp_bytes": int(b),
            "bdp_mib": round(b / (1024.0**2), 2),
        })

    s_scratch = 0.10
    swan_max_steps = math.ceil(1.0 / s_scratch) - 1  # 9

    return {
        "bdp_rows": rows,
        "bdp_100g_50ms_sqrt100_mib": round(rows[0]["bdp_mib"] / math.sqrt(100), 2),
        "swan_scratch_pct": round(s_scratch * 100.0, 1),
        "swan_congestion_free_cap_pct": round((1.0 - s_scratch) * 100.0, 1),
        "swan_max_steps": swan_max_steps,
    }


# ---------------------------------------------------------------------------
# Model 3: SRv6 Header Compression & DCI Crypto MTU Efficiency
# ---------------------------------------------------------------------------

def srv6_and_crypto_mtu_model():
    """Compare SRv6 6-hop header size and reproduce all 5 MTU profiles in §4.4."""
    srv6_6hop = {
        "classic_full_srh_b": 40 + 8 + 6 * 16,  # 144 B
        "classic_h_encaps_red_b": 40 + 8 + 5 * 16,  # 128 B
        "usid_no_srh_b": 40,
        "usid_single_container_srh_b": 40 + 8 + 16,  # 64 B
    }

    mtu_cases = [
        ("1500 B + MACsec (32 B)", 1500, 32),
        ("1500 B + IPv4 IPsec ESP (56 B)", 1500, 56),
        ("1500 B + IPv6 IPsec ESP (72 B)", 1500, 72),
        ("1500 B + SRv6 3-SID Red (80 B)", 1500, 80),
        ("9000 B + SRv6 3-SID Red (80 B)", 9000, 80),
    ]
    rows = []
    for label, wire_mtu, encap in mtu_cases:
        inner = wire_mtu - encap
        mss = inner - 40
        eff = mss / (wire_mtu + 38.0)
        rows.append({
            "label": label,
            "inner_mtu": inner,
            "tcp_mss": mss,
            "wire_efficiency_pct": round(eff * 100.0, 2),
        })
    return {"srv6_6hop": srv6_6hop, "mtu_rows": rows}


# ---------------------------------------------------------------------------
# Model 4: Gray-Failure Post-FEC Loss Mathis Bound & DiffServ DSCP->ToS
# ---------------------------------------------------------------------------

def gray_failure_mathis_and_dscp():
    """Compute Mathis single-flow bounds at 10/50 ms RTT and DiffServ ToS bytes."""
    mss_b = 1460
    mathis_rows = []
    for lp in [0.001, 0.01, 0.05, 0.1, 0.5]:
        p = lp / 100.0
        m10 = (mss_b * 8.0) / (0.010 * math.sqrt(p)) / 1e6
        m50 = (mss_b * 8.0) / (0.050 * math.sqrt(p)) / 1e6
        mathis_rows.append({
            "loss_pct": lp,
            "rtt_10ms_mbps": round(m10, 2),
            "rtt_50ms_mbps": round(m50, 2),
        })

    dscp_rows = []
    for cls, dscp in [("EF", 46), ("AF31", 26), ("AF21", 18), ("BE", 0), ("CS1", 8)]:
        tos = dscp * 4
        dscp_rows.append({"class": cls, "dscp": dscp, "tos_dec": tos, "tos_hex": f"0x{tos:02x}"})

    return {"mathis_rows": mathis_rows, "dscp_rows": dscp_rows}


def run_all():
    return {
        "model1_fiber_dwdm_dom": fiber_dwdm_and_dom_model(),
        "model2_wan_bdp_swan": wan_bdp_and_swan_model(),
        "model3_srv6_crypto_mtu": srv6_and_crypto_mtu_model(),
        "model4_gray_failure_dscp": gray_failure_mathis_and_dscp(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_fiber_dwdm_dom"]
    fr = m1["fiber_rows"]
    assert (fr[0]["one_way_ms"], fr[0]["rtt_ms"]) == (4.9, 9.79)
    assert (fr[1]["one_way_ms"], fr[1]["rtt_ms"]) == (6.61, 13.22)
    assert (fr[2]["one_way_ms"], fr[2]["rtt_ms"]) == (44.07, 88.14)
    assert m1["dwdm"]["c_band_tbps"] == 25.6 and m1["dwdm"]["super_cl_tbps"] == 38.4
    assert m1["dom"]["rx_dbm"] == -12.8 and m1["dom"]["warn_dbm"] == -13.0 and m1["dom"]["alarm_dbm"] == -14.0

    m2 = data["model2_wan_bdp_swan"]
    bdps = [r["bdp_mib"] for r in m2["bdp_rows"]]
    assert bdps == [596.05, 1788.14, 2384.19], bdps
    assert m2["swan_max_steps"] == 9

    m3 = data["model3_srv6_crypto_mtu"]
    assert m3["srv6_6hop"]["classic_full_srh_b"] == 144
    assert m3["srv6_6hop"]["classic_h_encaps_red_b"] == 128
    assert m3["srv6_6hop"]["usid_no_srh_b"] == 40
    assert m3["srv6_6hop"]["usid_single_container_srh_b"] == 64
    expected_mtu = [(1468, 1428, 92.85), (1444, 1404, 91.29), (1428, 1388, 90.25), (1420, 1380, 89.73), (8920, 8880, 98.25)]
    for row, exp in zip(m3["mtu_rows"], expected_mtu):
        assert (row["inner_mtu"], row["tcp_mss"], row["wire_efficiency_pct"]) == exp, row

    m4 = data["model4_gray_failure_dscp"]
    mr = {r["loss_pct"]: r for r in m4["mathis_rows"]}
    assert mr[0.01]["rtt_10ms_mbps"] == 116.8 and mr[0.01]["rtt_50ms_mbps"] == 23.36
    assert mr[0.1]["rtt_10ms_mbps"] == 36.94 and mr[0.1]["rtt_50ms_mbps"] == 7.39
    assert mr[0.5]["rtt_50ms_mbps"] == 3.3
    dscp = {r["class"]: r["tos_hex"] for r in m4["dscp_rows"]}
    assert dscp["EF"] == "0xb8" and dscp["AF31"] == "0x68" and dscp["CS1"] == "0x20"
    print("SELFTEST PASS: all 4 NET-10 models verified.")


def print_text_report(data):
    m1 = data["model1_fiber_dwdm_dom"]
    print("=== MODEL 1: FIBER RTT, DWDM & DOM OPTICAL POWER ===")
    for r in m1["fiber_rows"]:
        print(f"  {r['label']:28s}: one-way={r['one_way_ms']:5.2f} ms, RTT={r['rtt_ms']:5.2f} ms")
    print(
        f"DWDM 75 GHz: C-band={m1['dwdm']['c_band_tbps']} Tbps ({m1['dwdm']['c_band_channels_75ghz']} ch), "
        f"Super C+L={m1['dwdm']['super_cl_tbps']} Tbps ({m1['dwdm']['super_cl_channels_75ghz']} ch) | "
        f"DOM Rx={m1['dom']['rx_dbm']:.2f} dBm (margin {m1['dom']['margin_to_warn_db']:.2f} dB to warn)"
    )

    m2 = data["model2_wan_bdp_swan"]
    print("\n=== MODEL 2: DEEP-BUFFER DCI BDP & SWAN ===")
    for r in m2["bdp_rows"]:
        print(f"  {r['label']:20s}: {r['bdp_bytes']:>13,d} B ({r['bdp_mib']:7.2f} MiB)")
    print(f"SWAN scratch={m2['swan_scratch_pct']:.0f}% -> max {m2['swan_max_steps']} congestion-free steps")

    m3 = data["model3_srv6_crypto_mtu"]
    print("\n=== MODEL 3: SRv6 COMPRESSION & DCI CRYPTO MTU ===")
    s6 = m3["srv6_6hop"]
    print(f"SRv6 6-hop header: full={s6['classic_full_srh_b']} B, Red={s6['classic_h_encaps_red_b']} B, uSID={s6['usid_no_srh_b']}/{s6['usid_single_container_srh_b']} B")
    for r in m3["mtu_rows"]:
        print(f"  {r['label']:32s}: inner={r['inner_mtu']:4d} B, MSS={r['tcp_mss']:4d} B, eff={r['wire_efficiency_pct']:5.2f}%")

    m4 = data["model4_gray_failure_dscp"]
    print("\n=== MODEL 4: GRAY-FAILURE MATHIS & DIFFSERV DSCP ===")
    for r in m4["mathis_rows"]:
        print(f"  loss={r['loss_pct']:5.3f}% | 10 ms: {r['rtt_10ms_mbps']:6.2f} Mbps | 50 ms: {r['rtt_50ms_mbps']:6.2f} Mbps")
    print("DSCP->ToS: " + ", ".join(f"{r['class']}({r['dscp']})={r['tos_hex']}" for r in m4["dscp_rows"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-10 quantitative models.")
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
