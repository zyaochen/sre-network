#!/usr/bin/env python3
"""Reproducible arithmetic for NET-01: L2 to L3 — Frames, VLAN, ARP/NDP & MTU Black Holes.

Models included (pure Python standard library):
  1. wire_pps_model()              -- IEEE 802.3 38 B fixed framing overhead, 64 B (84 B wire)
                                      14.88 Mpps ceiling vs 1500 B (1538 B wire) 0.813 Mpps on 10G.
  2. serialization_delay_model()   -- Frame serialization time across 100M / 1G / 10G / 100G links
                                      for 84 B, 1500 B, 1538 B, and 9000 B frames.
  3. tunnel_mtu_efficiency_model() -- Inner MTU, TCP MSS, wire payload efficiency, and ping -M do -s
                                      payload across Bare, GRE (24 B), VXLAN (50 B), WireGuard (60 B),
                                      and 9000 B jumbo frames.
  4. vlan_and_arp_capacity_model() -- 802.1Q 12-bit usable VLAN count (4,094) and Linux neighbor
                                      table gc_thresh3=1024 overflow vs /24 and 1,400-host /16 subnets.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: Ethernet Wire Framing Overhead & Line-Rate PPS Ceiling
# ---------------------------------------------------------------------------

def wire_pps_model():
    """Compute IEEE 802.3 wire overhead (38 B) and 10 Gbps line-rate PPS bounds."""
    preamble_b = 7
    sfd_b = 1
    l2_hdr_b = 14
    fcs_b = 4
    ifg_b = 12
    fixed_overhead_b = preamble_b + sfd_b + l2_hdr_b + fcs_b + ifg_b  # 38 B
    link_bps = 10e9  # 10 Gbps

    # Minimum 64 B L2 frame (46 B L3 payload + 14 B L2 + 4 B FCS) + 20 B (Preamble+SFD+IFG) = 84 B
    min_l2_b = 64
    min_l3_b = 46
    min_wire_b = min_l3_b + fixed_overhead_b  # 84 B
    min_wire_bits = min_wire_b * 8  # 672 bits
    pps_64 = link_bps / min_wire_bits
    l2_gbps_64 = (pps_64 * min_l2_b * 8) / 1e9
    l3_gbps_64 = (pps_64 * min_l3_b * 8) / 1e9

    # Standard 1500 B L3 frame (1518 B L2 + 20 B = 1538 B wire)
    max_l3_b = 1500
    max_wire_b = max_l3_b + fixed_overhead_b  # 1538 B
    max_wire_bits = max_wire_b * 8  # 12,304 bits
    pps_1500 = link_bps / max_wire_bits
    pps_ratio = pps_64 / pps_1500

    return {
        "fixed_overhead_b": fixed_overhead_b,
        "link_gbps": 10.0,
        "min_frame": {
            "l2_bytes": min_l2_b,
            "l3_bytes": min_l3_b,
            "wire_bytes": min_wire_b,
            "wire_bits": min_wire_bits,
            "max_pps": round(pps_64),
            "max_mpps": round(pps_64 / 1e6, 2),
            "l2_rate_gbps": round(l2_gbps_64, 2),
            "l3_rate_gbps": round(l3_gbps_64, 2),
        },
        "max_std_frame": {
            "l3_bytes": max_l3_b,
            "wire_bytes": max_wire_b,
            "wire_bits": max_wire_bits,
            "max_pps": round(pps_1500),
            "max_mpps": round(pps_1500 / 1e6, 3),
        },
        "small_to_large_pps_ratio": round(pps_ratio, 1),
    }


# ---------------------------------------------------------------------------
# Model 2: Frame Serialization Delay Across Link Speeds
# ---------------------------------------------------------------------------

def serialization_delay_model():
    """Compute serialization time T_serial (us) = (L_bytes * 8) / (R_gbps * 1000)."""
    cases = [
        ("1500 B on 10 Gbps", 1500, 10.0),
        ("1538 B wire on 10 Gbps", 1538, 10.0),
        ("84 B min wire on 10 Gbps", 84, 10.0),
        ("9000 B jumbo on 10 Gbps", 9000, 10.0),
        ("9000 B jumbo on 100 Gbps", 9000, 100.0),
        ("9000 B jumbo on 1 Gbps", 9000, 1.0),
        ("9000 B jumbo on 100 Mbps", 9000, 0.1),
    ]
    rows = []
    for label, pkt_b, bw_gbps in cases:
        us = (pkt_b * 8.0) / (bw_gbps * 1000.0)
        rows.append({
            "label": label,
            "pkt_bytes": pkt_b,
            "bw_gbps": bw_gbps,
            "serial_us": round(us, 3),
        })
    return {"cases": rows}


# ---------------------------------------------------------------------------
# Model 3: Tunnel Encapsulation MTU, MSS & Wire Payload Efficiency
# ---------------------------------------------------------------------------

def tunnel_mtu_efficiency_model():
    """Compute inner MTU, TCP MSS, wire efficiency, and ping -M do -s payload."""
    tcp_ip_hdr = 40
    l2_framing = 38
    icmp_ip_hdr = 28

    combos = [
        ("1500 B Bare IPv4", 1500, 0),
        ("1500 B + GRE (24 B)", 1500, 24),
        ("1500 B + VXLAN IPv4 (50 B)", 1500, 50),
        ("1500 B + WireGuard IPv4 (60 B)", 1500, 60),
        ("9000 B Jumbo Bare", 9000, 0),
        ("9000 B Jumbo + VXLAN IPv4 (50 B)", 9000, 50),
    ]
    rows = []
    for label, wire_mtu, encap in combos:
        inner_mtu = wire_mtu - encap
        mss = inner_mtu - tcp_ip_hdr
        eff = mss / (wire_mtu + l2_framing)
        rows.append({
            "label": label,
            "wire_mtu": wire_mtu,
            "encap_bytes": encap,
            "inner_mtu": inner_mtu,
            "tcp_mss": mss,
            "wire_efficiency_pct": round(eff * 100.0, 2),
            "ping_df_payload": inner_mtu - icmp_ip_hdr,
        })
    return {
        "tcp_ip_hdr": tcp_ip_hdr,
        "l2_framing": l2_framing,
        "combos": rows,
    }


# ---------------------------------------------------------------------------
# Model 4: 802.1Q VLAN Space & Linux Neighbor Table Capacity
# ---------------------------------------------------------------------------

def vlan_and_arp_capacity_model():
    """Compute usable 802.1Q VLANs and ARP gc_thresh3 overflow on /24 vs /16."""
    usable_vlans = (1 << 12) - 2  # exclude 0 and 4095 -> 4,094
    tagged_max_l2_b = 1518 + 4  # 1522 B

    default_thresh = {"gc_thresh1": 128, "gc_thresh2": 512, "gc_thresh3": 1024}
    recommended_thresh = {"gc_thresh1": 2048, "gc_thresh2": 4096, "gc_thresh3": 8192}

    slash24_total = 1 << 8
    slash24_rfc_usable = slash24_total - 2
    slash16_total = 1 << 16
    slash16_rfc_usable = slash16_total - 2
    incident_hosts = 1400
    overflow_excess = incident_hosts - default_thresh["gc_thresh3"]

    return {
        "usable_vlans": usable_vlans,
        "tagged_max_l2_b": tagged_max_l2_b,
        "default_gc_thresh": default_thresh,
        "recommended_gc_thresh": recommended_thresh,
        "slash24_total": slash24_total,
        "slash24_rfc_usable": slash24_rfc_usable,
        "slash16_total": slash16_total,
        "slash16_rfc_usable": slash16_rfc_usable,
        "incident_hosts": incident_hosts,
        "overflow_excess_over_1024": overflow_excess,
    }


def run_all():
    return {
        "model1_wire_pps": wire_pps_model(),
        "model2_serialization": serialization_delay_model(),
        "model3_tunnel_mtu": tunnel_mtu_efficiency_model(),
        "model4_vlan_arp_capacity": vlan_and_arp_capacity_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_wire_pps"]
    assert m1["fixed_overhead_b"] == 38
    assert m1["min_frame"]["wire_bytes"] == 84
    assert m1["min_frame"]["wire_bits"] == 672
    assert m1["min_frame"]["max_mpps"] == 14.88
    assert m1["min_frame"]["l2_rate_gbps"] == 7.62
    assert m1["min_frame"]["l3_rate_gbps"] == 5.48
    assert m1["max_std_frame"]["wire_bytes"] == 1538
    assert m1["max_std_frame"]["max_mpps"] == 0.813
    assert m1["small_to_large_pps_ratio"] == 18.3

    m2 = data["model2_serialization"]["cases"]
    by_label = {r["label"]: r["serial_us"] for r in m2}
    assert by_label["1500 B on 10 Gbps"] == 1.2
    assert by_label["1538 B wire on 10 Gbps"] == 1.23
    assert by_label["84 B min wire on 10 Gbps"] == 0.067
    assert by_label["9000 B jumbo on 10 Gbps"] == 7.2
    assert by_label["9000 B jumbo on 100 Gbps"] == 0.72
    assert by_label["9000 B jumbo on 1 Gbps"] == 72.0
    assert by_label["9000 B jumbo on 100 Mbps"] == 720.0

    m3 = data["model3_tunnel_mtu"]["combos"]
    expected_m3 = [
        (1500, 1460, 94.93, 1472),
        (1476, 1436, 93.37, 1448),
        (1450, 1410, 91.68, 1422),
        (1440, 1400, 91.03, 1412),
        (9000, 8960, 99.14, 8972),
        (8950, 8910, 98.58, 8922),
    ]
    for row, (imtu, mss, eff, ping_s) in zip(m3, expected_m3):
        assert row["inner_mtu"] == imtu, row
        assert row["tcp_mss"] == mss, row
        assert row["wire_efficiency_pct"] == eff, row
        assert row["ping_df_payload"] == ping_s, row

    m4 = data["model4_vlan_arp_capacity"]
    assert m4["usable_vlans"] == 4094
    assert m4["tagged_max_l2_b"] == 1522
    assert m4["slash24_rfc_usable"] == 254
    assert m4["slash16_rfc_usable"] == 65534
    assert m4["overflow_excess_over_1024"] == 376
    print("SELFTEST PASS: all 4 NET-01 models verified.")


def print_text_report(data):
    m1 = data["model1_wire_pps"]
    print("=== MODEL 1: ETHERNET WIRE FRAMING & 10G PPS CEILING ===")
    print(f"Fixed overhead: {m1['fixed_overhead_b']} B (7+1+14+4+12)")
    mf = m1["min_frame"]
    print(
        f"64 B min L2 ({mf['wire_bytes']} B wire / {mf['wire_bits']} bit): "
        f"{mf['max_mpps']:.2f} Mpps ({mf['max_pps']:,} pps) | "
        f"L2={mf['l2_rate_gbps']:.2f} Gbps, L3={mf['l3_rate_gbps']:.2f} Gbps"
    )
    lf = m1["max_std_frame"]
    print(
        f"1500 B L3 ({lf['wire_bytes']} B wire): {lf['max_mpps']:.3f} Mpps "
        f"| small/large PPS ratio = {m1['small_to_large_pps_ratio']:.1f}x"
    )

    print("\n=== MODEL 2: SERIALIZATION DELAY ===")
    for r in data["model2_serialization"]["cases"]:
        print(f"  {r['label']:28s}: {r['serial_us']:7.3f} us")

    print("\n=== MODEL 3: TUNNEL ENCAP MTU, MSS & WIRE EFFICIENCY ===")
    for r in data["model3_tunnel_mtu"]["combos"]:
        print(
            f"  {r['label']:32s}: inner={r['inner_mtu']:4d} B, MSS={r['tcp_mss']:4d} B, "
            f"eff={r['wire_efficiency_pct']:5.2f}%, ping -s {r['ping_df_payload']}"
        )

    m4 = data["model4_vlan_arp_capacity"]
    print("\n=== MODEL 4: 802.1Q VLAN & ARP NEIGHBOR TABLE CAPACITY ===")
    print(f"Usable 802.1Q VLANs: {m4['usable_vlans']:,} | Max tagged L2 frame: {m4['tagged_max_l2_b']} B")
    print(
        f"/24 usable={m4['slash24_rfc_usable']}, /16 usable={m4['slash16_rfc_usable']:,} | "
        f"1,400-host flat /16 exceeds default gc_thresh3=1024 by {m4['overflow_excess_over_1024']} entries"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-01 quantitative models.")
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
