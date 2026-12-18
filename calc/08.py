#!/usr/bin/env python3
"""Reproducible arithmetic for NET-08: Network Virtualization & Offload — VXLAN, GENEVE, EVPN & DPU.

Models included (pure Python standard library):
  1. isolation_and_entropy_model()   -- 12-bit VLAN (4,094) vs 24-bit VNI (16,777,216), GENEVE TLV
                                        max budget (252 B), and RFC 7348 outer UDP sport entropy (16,384).
  2. overlay_mtu_efficiency_model()  -- Inner MTU, TCP MSS, and wire efficiency for 0 B, 50 B (IPv4
                                        VXLAN/GENEVE), 70 B (IPv6 VXLAN / GENEVE+20B TLV), and 9000 B.
  3. tunnel_tso_throughput_model()   -- 25 Gbps VXLAN single-flow ceiling with hw TSO/GRO on 1500 B
                                        (22.92 Gbps) and 9000 B (24.65 Gbps) vs soft GSO fallback (46 segs).
  4. bpf_offset_and_dad_model()      -- Exact VXLAN BPF header byte offsets (VNI @ udp[12], inner IPv4
                                        dst @ udp[46:4]) and RFC 7432 Duplicate MAC threshold (5 / 180 s).
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: VLAN vs VNI Domain Space, GENEVE TLV Cap & Outer UDP Entropy
# ---------------------------------------------------------------------------

def isolation_and_entropy_model():
    """Compare 802.1Q VLAN vs VXLAN/GENEVE VNI and outer UDP source port space."""
    usable_vlans = (1 << 12) - 2  # 4,094
    vni_domains = 1 << 24  # 16,777,216
    expansion_x = vni_domains / usable_vlans

    geneve_max_tlv_bytes = 63 * 4  # 6-bit Opt Len * 4 B = 252 B
    vxlan_sport_range = 65535 - 49152 + 1  # 16,384

    return {
        "usable_vlans": usable_vlans,
        "vni_domains": vni_domains,
        "vni_vs_vlan_expansion_x": round(expansion_x, 1),
        "geneve_max_tlv_bytes": geneve_max_tlv_bytes,
        "vxlan_outer_sport_count": vxlan_sport_range,
    }


# ---------------------------------------------------------------------------
# Model 2: VXLAN / GENEVE Encapsulation MTU & Wire Payload Efficiency
# ---------------------------------------------------------------------------

def overlay_mtu_efficiency_model():
    """Reproduce all 4 arith.py mtu profiles from NET-08 §2.1."""
    tcp_ip_hdr = 40
    l2_framing = 38
    cases = [
        ("1500 B native IPv4 (0 B encap)", 1500, 0),
        ("1500 B IPv4 VXLAN / bare GENEVE (50 B)", 1500, 50),
        ("1500 B IPv6 VXLAN / GENEVE+20B TLV (70 B)", 1500, 70),
        ("9000 B jumbo IPv4 VXLAN (50 B)", 9000, 50),
    ]
    rows = []
    for label, wire_mtu, encap_b in cases:
        inner_mtu = wire_mtu - encap_b
        mss = inner_mtu - tcp_ip_hdr
        eff = mss / (wire_mtu + l2_framing)
        rows.append({
            "label": label,
            "wire_mtu": wire_mtu,
            "encap_bytes": encap_b,
            "inner_mtu": inner_mtu,
            "tcp_mss": mss,
            "wire_efficiency_pct": round(eff * 100.0, 2),
        })
    return {"cases": rows}


# ---------------------------------------------------------------------------
# Model 3: 25 Gbps Tunnel Hardware TSO/GRO vs Software GSO Fallback
# ---------------------------------------------------------------------------

def tunnel_tso_throughput_model():
    """Compute 25 Gbps VXLAN theoretical ceilings with hw TSO/GRO and soft-GSO seg count."""
    line_gbps = 25.0
    max_ipv4_gso_b = 65_535
    vxlan_mss_1500 = 1410
    soft_gso_segs_per_64k = max_ipv4_gso_b // vxlan_mss_1500  # 46

    eff_1500_vxlan = 1410.0 / (1500.0 + 38.0)  # 0.916775...
    eff_9000_vxlan = 8910.0 / (9000.0 + 38.0)  # 0.985838...
    hw_1500_gbps = line_gbps * eff_1500_vxlan  # 22.92 Gbps
    hw_9000_gbps = line_gbps * eff_9000_vxlan  # 24.65 Gbps

    return {
        "line_gbps": line_gbps,
        "soft_gso_segs_per_64k": soft_gso_segs_per_64k,
        "illustrative_no_offload_gbps": 4.5,
        "illustrative_csum_only_gbps": 9.2,
        "hw_tso_1500b_ceiling_gbps": round(hw_1500_gbps, 2),
        "hw_tso_9000b_ceiling_gbps": round(hw_9000_gbps, 2),
    }


# ---------------------------------------------------------------------------
# Model 4: VXLAN BPF Byte Offsets & RFC 7432 Duplicate MAC Freeze
# ---------------------------------------------------------------------------

def bpf_offset_and_dad_model():
    """Verify exact VXLAN BPF filter byte offsets and EVPN DAD threshold."""
    udp_hdr = 8
    vxlan_hdr = 8
    inner_l2_hdr = 14
    vni_offset = udp_hdr + 4  # udp[12..14]
    inner_ipv4_offset = udp_hdr + vxlan_hdr + inner_l2_hdr  # udp[30]
    inner_ipv4_dst_offset = inner_ipv4_offset + 16  # udp[46:4]

    return {
        "vni_udp_offset": vni_offset,
        "inner_ipv4_udp_offset": inner_ipv4_offset,
        "inner_ipv4_dst_udp_offset": inner_ipv4_dst_offset,
        "evpn_dad_max_moves": 5,
        "evpn_dad_window_s": 180,
    }


def run_all():
    return {
        "model1_isolation_entropy": isolation_and_entropy_model(),
        "model2_overlay_mtu": overlay_mtu_efficiency_model(),
        "model3_tunnel_tso": tunnel_tso_throughput_model(),
        "model4_bpf_and_dad": bpf_offset_and_dad_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_isolation_entropy"]
    assert m1["usable_vlans"] == 4094
    assert m1["vni_domains"] == 16_777_216
    assert m1["geneve_max_tlv_bytes"] == 252
    assert m1["vxlan_outer_sport_count"] == 16384

    m2 = data["model2_overlay_mtu"]["cases"]
    expected = [(1500, 1460, 94.93), (1450, 1410, 91.68), (1430, 1390, 90.38), (8950, 8910, 98.58)]
    for row, (imtu, mss, eff) in zip(m2, expected):
        assert (row["inner_mtu"], row["tcp_mss"], row["wire_efficiency_pct"]) == (imtu, mss, eff), row

    m3 = data["model3_tunnel_tso"]
    assert m3["soft_gso_segs_per_64k"] == 46
    assert m3["hw_tso_1500b_ceiling_gbps"] == 22.92
    assert m3["hw_tso_9000b_ceiling_gbps"] == 24.65

    m4 = data["model4_bpf_and_dad"]
    assert m4["vni_udp_offset"] == 12
    assert m4["inner_ipv4_udp_offset"] == 30
    assert m4["inner_ipv4_dst_udp_offset"] == 46
    assert m4["evpn_dad_max_moves"] == 5 and m4["evpn_dad_window_s"] == 180
    print("SELFTEST PASS: all 4 NET-08 models verified.")


def print_text_report(data):
    m1 = data["model1_isolation_entropy"]
    print("=== MODEL 1: ISOLATION DOMAINS & OUTER ENTROPY ===")
    print(
        f"VLAN={m1['usable_vlans']:,} vs VNI={m1['vni_domains']:,} ({m1['vni_vs_vlan_expansion_x']:.1f}x) | "
        f"GENEVE max TLV={m1['geneve_max_tlv_bytes']} B | VXLAN outer sport pool={m1['vxlan_outer_sport_count']:,}"
    )

    print("\n=== MODEL 2: VXLAN / GENEVE MTU & WIRE EFFICIENCY ===")
    for r in data["model2_overlay_mtu"]["cases"]:
        print(f"  {r['label']:42s}: inner={r['inner_mtu']:4d} B, MSS={r['tcp_mss']:4d} B, eff={r['wire_efficiency_pct']:5.2f}%")

    m3 = data["model3_tunnel_tso"]
    print("\n=== MODEL 3: 25 Gbps TUNNEL HARDWARE TSO vs SOFTWARE GSO ===")
    print(
        f"Soft GSO splits 64 KiB into {m3['soft_gso_segs_per_64k']} segs (~{m3['illustrative_no_offload_gbps']:.1f} Gbps) | "
        f"HW TSO 1500 B={m3['hw_tso_1500b_ceiling_gbps']:.2f} Gbps, 9000 B={m3['hw_tso_9000b_ceiling_gbps']:.2f} Gbps"
    )

    m4 = data["model4_bpf_and_dad"]
    print("\n=== MODEL 4: VXLAN BPF OFFSETS & EVPN DAD ===")
    print(
        f"VNI=udp[{m4['vni_udp_offset']}], inner IPv4=udp[{m4['inner_ipv4_udp_offset']}], "
        f"inner dst IP=udp[{m4['inner_ipv4_dst_udp_offset']}:4] | DAD={m4['evpn_dad_max_moves']} moves / {m4['evpn_dad_window_s']} s"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-08 quantitative models.")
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
