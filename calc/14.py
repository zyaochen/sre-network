#!/usr/bin/env python3
"""Reproducible arithmetic for NET-14: Container Networking — Netns, veth/netkit, IPVLAN & CNI Data Planes.

Models included (pure Python standard library):
  1. cni_encap_mtu_model()              -- Inner MTU, TCP MSS, wire payload efficiency, and ICMP ping -M do -s
                                           payload for VXLAN/GENEVE (50 B), Calico IPIP (20 B), and BGP/ENI (0 B).
  2. bgp_mesh_and_macvlan_scale_model() -- Calico full-mesh iBGP session wall S = N*(N-1)/2 (100 -> 4,950;
                                           500 -> 124,750) vs dual RR (2N), static /24 vs dynamic /26 IPAM,
                                           and MACVLAN (8,040 MACs/rack) vs IPVLAN (40 MACs/rack).
  3. vpc_subnet_and_eni_density_model() -- Cloud VPC CIDR usable IPs (/24, /20, /16, /28), AWS m5.large
                                           (27 secondary IPs vs 432 with /28 prefix delegation), WARM_ENI
                                           waste (2,900 IPs on 100 m5.4xlarge), and IPv6 /80 prefix space.
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: CNI Cross-Node Encapsulation MTU, MSS & Ping Probe Size
# ---------------------------------------------------------------------------

def cni_encap_mtu_model():
    """Compare VXLAN/GENEVE (50 B), IPIP (20 B), and BGP/VPC ENI (0 B) on 1500 B underlay."""
    wire_mtu = 1500
    l2_framing = 38
    cases = [
        ("VXLAN / GENEVE (50 B)", 50),
        ("Calico IPIP (20 B)", 20),
        ("BGP Direct / VPC ENI (0 B)", 0),
    ]
    rows = []
    for label, encap in cases:
        inner = wire_mtu - encap
        mss = inner - 40
        ping_s = inner - 28  # 20 B IP + 8 B ICMP
        eff = mss / (wire_mtu + l2_framing) * 100.0
        rows.append({
            "label": label,
            "encap_bytes": encap,
            "inner_mtu": inner,
            "tcp_mss": mss,
            "ping_df_payload": ping_s,
            "wire_efficiency_pct": round(eff, 2),
        })
    return {"wire_mtu": wire_mtu, "rows": rows}


# ---------------------------------------------------------------------------
# Model 2: BGP Full-Mesh Session Wall, IPAM Block Sizing & MAC Table Pressure
# ---------------------------------------------------------------------------

def bgp_mesh_and_macvlan_scale_model():
    """Compute iBGP full-mesh sessions vs RR, /24 vs /26 node blocks, and MACVLAN pressure."""
    mesh_rows = []
    for n in [100, 500, 2000]:
        full_mesh = n * (n - 1) // 2
        dual_rr = 2 * n
        mesh_rows.append({"nodes": n, "full_mesh_sessions": full_mesh, "dual_rr_sessions": dual_rr})

    nodes_2k = 2000
    static_slash24_ips = nodes_2k * 256  # 512,000
    dynamic_slash26_ips = nodes_2k * 64  # 128,000

    pods_per_host = 200
    hosts_per_rack = 40
    macvlan_macs_per_rack = hosts_per_rack * (pods_per_host + 1)  # 8,040
    ipvlan_macs_per_rack = hosts_per_rack  # 40

    return {
        "bgp_mesh_rows": mesh_rows,
        "nodes_2000_static_slash24_ips": static_slash24_ips,
        "nodes_2000_dynamic_slash26_ips": dynamic_slash26_ips,
        "macvlan_macs_per_rack_40x200": macvlan_macs_per_rack,
        "ipvlan_macs_per_rack_40x200": ipvlan_macs_per_rack,
    }


# ---------------------------------------------------------------------------
# Model 3: VPC CIDR Capacity, AWS ENI Density, Prefix Delegation & IPv6 /80
# ---------------------------------------------------------------------------

def vpc_subnet_and_eni_density_model():
    """Compute VPC usable IP counts, m5 ENI limits, /28 prefix delegation, and IPv6 /80."""
    cidrs = []
    for pfx, res_gcp, res_aws in [(24, 4, 5), (20, 4, 5), (16, 4, 5), (28, 0, 0)]:
        total = 1 << (32 - pfx)
        cidrs.append({
            "prefix": f"/{pfx}",
            "total_ips": total,
            "usable_4res": total - res_gcp,
            "usable_5res_aws": total - res_aws,
        })

    # AWS m5 ENI limits: secondary slots = (ips_per_eni - 1)
    instances = [
        ("m5.large", 3, 10),
        ("m5.xlarge", 4, 15),
        ("m5.4xlarge", 8, 30),
    ]
    eni_rows = []
    for name, enis, ips_per_eni in instances:
        sec_per_eni = ips_per_eni - 1
        sec_total = enis * sec_per_eni
        prefix_1_per_eni = enis * 16
        prefix_full = sec_total * 16
        eni_rows.append({
            "instance": name,
            "enis": enis,
            "secondary_per_eni": sec_per_eni,
            "secondary_ips": sec_total,
            "max_pods_incl_2_hostnet": sec_total + 2,
            "prefix_1_per_eni_ips": prefix_1_per_eni,
            "prefix_full_theoretical_ips": prefix_full,
        })

    warm_eni_waste_100_m5_4xl = 100 * 29  # 2,900 IPs locked idle
    ipv6_slash80_ips = 1 << (128 - 80)  # 2^48

    return {
        "cidrs": cidrs,
        "eni_rows": eni_rows,
        "warm_eni_target1_waste_100_m5_4xl": warm_eni_waste_100_m5_4xl,
        "prefix_api_call_reduction_x": 16,
        "ipv6_slash80_addresses": ipv6_slash80_ips,
    }


def run_all():
    return {
        "model1_cni_encap_mtu": cni_encap_mtu_model(),
        "model2_bgp_mesh_macvlan": bgp_mesh_and_macvlan_scale_model(),
        "model3_vpc_eni_density": vpc_subnet_and_eni_density_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_cni_encap_mtu"]["rows"]
    expected = [(1450, 1410, 1422, 91.68), (1480, 1440, 1452, 93.63), (1500, 1460, 1472, 94.93)]
    for row, exp in zip(m1, expected):
        assert (row["inner_mtu"], row["tcp_mss"], row["ping_df_payload"], row["wire_efficiency_pct"]) == exp, row

    m2 = data["model2_bgp_mesh_macvlan"]
    by_n = {r["nodes"]: r["full_mesh_sessions"] for r in m2["bgp_mesh_rows"]}
    assert by_n[100] == 4950 and by_n[500] == 124750
    assert m2["nodes_2000_static_slash24_ips"] == 512000
    assert m2["macvlan_macs_per_rack_40x200"] == 8040 and m2["ipvlan_macs_per_rack_40x200"] == 40

    m3 = data["model3_vpc_eni_density"]
    cidrs = {r["prefix"]: r for r in m3["cidrs"]}
    assert cidrs["/24"]["usable_4res"] == 252 and cidrs["/24"]["usable_5res_aws"] == 251
    assert cidrs["/20"]["usable_4res"] == 4092
    assert cidrs["/16"]["usable_4res"] == 65532 and cidrs["/16"]["usable_5res_aws"] == 65531
    assert cidrs["/28"]["usable_4res"] == 16
    enis = {r["instance"]: r for r in m3["eni_rows"]}
    assert enis["m5.large"]["secondary_ips"] == 27 and enis["m5.large"]["max_pods_incl_2_hostnet"] == 29
    assert enis["m5.large"]["prefix_1_per_eni_ips"] == 48 and enis["m5.large"]["prefix_full_theoretical_ips"] == 432
    assert enis["m5.xlarge"]["secondary_ips"] == 56
    assert enis["m5.4xlarge"]["secondary_ips"] == 232
    assert m3["warm_eni_target1_waste_100_m5_4xl"] == 2900
    assert m3["ipv6_slash80_addresses"] == 281_474_976_710_656
    print("SELFTEST PASS: all 3 NET-14 models verified.")


def print_text_report(data):
    print("=== MODEL 1: CNI CROSS-NODE ENCAPSULATION MTU ===")
    for r in data["model1_cni_encap_mtu"]["rows"]:
        print(
            f"  {r['label']:28s}: inner={r['inner_mtu']:4d} B, MSS={r['tcp_mss']:4d} B, "
            f"ping -s {r['ping_df_payload']}, eff={r['wire_efficiency_pct']:5.2f}%"
        )

    m2 = data["model2_bgp_mesh_macvlan"]
    print("\n=== MODEL 2: BGP FULL-MESH WALL & MACVLAN PRESSURE ===")
    for r in m2["bgp_mesh_rows"]:
        print(f"  N={r['nodes']:4d} nodes: full-mesh={r['full_mesh_sessions']:>9,d} sessions vs dual-RR={r['dual_rr_sessions']:,d}")
    print(
        f"2,000 nodes: static /24={m2['nodes_2000_static_slash24_ips']:,} IPs vs /26={m2['nodes_2000_dynamic_slash26_ips']:,} | "
        f"40-host rack MACs: MACVLAN={m2['macvlan_macs_per_rack_40x200']:,} vs IPVLAN={m2['ipvlan_macs_per_rack_40x200']}"
    )

    m3 = data["model3_vpc_eni_density"]
    print("\n=== MODEL 3: VPC SUBNETS, AWS ENI & /28 PREFIX DELEGATION ===")
    for r in m3["eni_rows"]:
        print(
            f"  {r['instance']:11s}: {r['enis']}x{r['secondary_per_eni']:2d}={r['secondary_ips']:3d} sec IPs "
            f"(maxPods={r['max_pods_incl_2_hostnet']:3d}) | /28 1/ENI={r['prefix_1_per_eni_ips']:3d}, full={r['prefix_full_theoretical_ips']:,d}"
        )
    print(
        f"WARM_ENI_TARGET=1 idle waste (100 m5.4xl) = {m3['warm_eni_target1_waste_100_m5_4xl']:,} IPs | "
        f"IPv6 /80 = {m3['ipv6_slash80_addresses']:.2e} IPs"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-14 quantitative models.")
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
