#!/usr/bin/env python3
"""Reproducible arithmetic for NET-18: AI Collective Communication — Primitives, Sync Barrier & Scale-Up/Scale-Out.

Models included (pure Python standard library):
  1. ecmp_collision_and_barrier_model()     -- 8 elephant flows across m=8/16/32 uplinks (99.76% / 87.92% /
                                               61.43% collision) and 16,384-GPU synchronous barrier penalty
                                               (+60 ms single-link tail -> 180 ms to 240 ms = 25% fleet loss).
  2. ring_vs_double_tree_allreduce_model()  -- Ring AllReduce volume 2*(N-1)/N*D (8-GPU 1 GiB @ 400 GB/s =
                                               1.750 GiB, 4.77 ms; 1024-GPU @ 50 GB/s = 53.14 ms) and 64 MiB
                                               bucket O(N) Ring (43.63 ms @ 4096) vs O(log N) Tree (2.80 ms, 15.6x).
  3. moe_alltoall_and_plane_cliff_model()   -- EP=64 MoE All-to-All (441.00 MiB/GPU FP8, 9.25 ms @ 400G;
                                               661.50 MiB BF16 combine; 18.5 ms at 2x skew), 18x Scale-Up/Out
                                               bandwidth cliff, and PCIe ACS 46.8 -> 18.0 GB/s drop (-61.5%).
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: Elephant-Flow ECMP Collision & Synchronous Barrier Straggler Tax
# ---------------------------------------------------------------------------

def _ecmp_collision_pct(paths, flows):
    no_coll = 1.0
    for i in range(flows):
        no_coll *= (paths - i) / paths
    return (1.0 - no_coll) * 100.0


def ecmp_collision_and_barrier_model():
    """Quantify 8-flow ECMP collision and 16,384-GPU barrier straggler loss."""
    ecmp_rows = []
    for m in [8, 16, 32]:
        ecmp_rows.append({"uplinks_m": m, "flows_k": 8, "collision_pct": round(_ecmp_collision_pct(m, 8), 2)})

    t_comp_ms = 160.0
    t_comm_ms = 20.0
    t_ideal_ms = t_comp_ms + t_comm_ms  # 180 ms
    straggler_extra_ms = 60.0
    t_step_ms = t_ideal_ms + straggler_extra_ms  # 240 ms
    eff_compute_pct = (t_ideal_ms / t_step_ms) * 100.0  # 75.0%
    idle_loss_pct = 100.0 - eff_compute_pct  # 25.0%

    return {
        "ecmp_rows": ecmp_rows,
        "barrier": {
            "gpus": 16_384,
            "t_comp_ms": t_comp_ms,
            "t_comm_ideal_ms": t_comm_ms,
            "t_ideal_step_ms": t_ideal_ms,
            "straggler_tail_ms": straggler_extra_ms,
            "t_actual_step_ms": t_step_ms,
            "effective_compute_pct": round(eff_compute_pct, 1),
            "fleet_idle_loss_pct": round(idle_loss_pct, 1),
        },
    }


# ---------------------------------------------------------------------------
# Model 2: Ring AllReduce vs Double Binary Tree Scaling (Hockney alpha-beta)
# ---------------------------------------------------------------------------

def ring_vs_double_tree_allreduce_model():
    """Reproduce NET-18 §2.2-2.3 Ring & Double Binary Tree AllReduce timings."""
    def ring_calc(size_gib, n_gpus, busbw_gbs, step_us):
        factor = 2.0 * (n_gpus - 1) / n_gpus
        vol_gib = size_gib * factor
        vol_bytes = vol_gib * (1024.0**3)
        bw_ms = (vol_bytes / (busbw_gbs * 1e9)) * 1000.0
        steps = 2 * (n_gpus - 1)
        lat_ms = (steps * step_us) / 1000.0
        return {
            "n_gpus": n_gpus,
            "steps": steps,
            "vol_gib": round(vol_gib, 3),
            "bw_ms": round(bw_ms, 2),
            "lat_ms": round(lat_ms, 2),
            "total_ms": round(bw_ms + lat_ms, 2),
            "busbw_to_algbw_factor": round(factor, 4),
        }

    h100_8gpu_1gib = ring_calc(1.0, 8, 400.0, 5.0)
    rdma_1024gpu_1gib = ring_calc(1.0, 1024, 50.0, 5.0)

    # 64 MiB bucket @ 50 GB/s, 5 us step latency: Ring vs Double Binary Tree
    bucket_gib = 64.0 / 1024.0
    bucket_bytes = 64 * (1024**2)
    tree_bw_ms = ((2.0 * bucket_bytes) / (50.0 * 1e9)) * 1000.0  # 2.684 ms
    scaling_rows = []
    for n in [8, 64, 256, 1024, 4096]:
        r = ring_calc(bucket_gib, n, 50.0, 5.0)
        tree_steps = int(2 * math.log2(n))
        tree_lat_ms = (tree_steps * 5.0) / 1000.0
        tree_total_ms = tree_bw_ms + tree_lat_ms
        scaling_rows.append({
            "n_gpus": n,
            "ring_steps": r["steps"],
            "ring_lat_ms": r["lat_ms"],
            "ring_total_ms": r["total_ms"],
            "tree_steps": tree_steps,
            "tree_lat_ms": round(tree_lat_ms, 2),
            "tree_total_ms": round(tree_total_ms, 2),
            "tree_speedup_x": round(r["total_ms"] / tree_total_ms, 1),
        })

    return {
        "h100_8gpu_1gib": h100_8gpu_1gib,
        "rdma_1024gpu_1gib": rdma_1024gpu_1gib,
        "bucket_64mib_scaling": scaling_rows,
    }


# ---------------------------------------------------------------------------
# Model 3: MoE EP=64 All-to-All, Scale-Up/Out Bandwidth Cliff & PCIe ACS Drop
# ---------------------------------------------------------------------------

def moe_alltoall_and_plane_cliff_model():
    """Quantify DeepSeek-V3-style MoE All-to-All, NVLink/NIC cliff, and PCIe ACS loss."""
    tokens = 4096
    hidden_b = 7168  # FP8
    top_k = 8
    ep = 64
    nic_gbps = 400.0

    # arith.py alltoall: 2 * tokens * top_k * hidden_b * (ep - 1) / ep
    bytes_fp8 = 2.0 * tokens * top_k * hidden_b * (ep - 1) / ep
    mib_fp8 = bytes_fp8 / (1024.0**2)  # 441.00 MiB
    wire_ms_fp8 = (bytes_fp8 * 8.0) / (nic_gbps * 1e9) * 1000.0  # 9.25 ms

    # FP8 dispatch + BF16 combine = 1.5x bytes
    mib_bf16_combine = mib_fp8 * 1.5  # 661.50 MiB
    wire_ms_2x_skew = wire_ms_fp8 * 2.0  # 18.50 ms

    # Scale-Up vs Scale-Out unidirectional bandwidth cliff
    b200_nvlink5_gbs = 900.0
    h100_nvlink4_gbs = 450.0
    nic_400g_gbs = 50.0
    nic_800g_gbs = 100.0

    # PCIe ACS drop case
    healthy_busbw_gbs = 46.8
    acs_degraded_busbw_gbs = 18.0
    acs_drop_pct = (1.0 - acs_degraded_busbw_gbs / healthy_busbw_gbs) * 100.0

    return {
        "moe_fp8_mib_per_gpu": round(mib_fp8, 2),
        "moe_fp8_wire_400g_ms": round(wire_ms_fp8, 2),
        "moe_bf16_combine_mib_per_gpu": round(mib_bf16_combine, 2),
        "moe_2x_skew_wire_ms": round(wire_ms_2x_skew, 2),
        "b200_vs_400g_cliff_x": round(b200_nvlink5_gbs / nic_400g_gbs, 1),
        "b200_vs_800g_cliff_x": round(b200_nvlink5_gbs / nic_800g_gbs, 1),
        "h100_vs_400g_cliff_x": round(h100_nvlink4_gbs / nic_400g_gbs, 1),
        "pcie_acs_drop_pct": round(acs_drop_pct, 1),
    }


def run_all():
    return {
        "model1_ecmp_and_barrier": ecmp_collision_and_barrier_model(),
        "model2_ring_vs_tree": ring_vs_double_tree_allreduce_model(),
        "model3_moe_and_cliff": moe_alltoall_and_plane_cliff_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_ecmp_and_barrier"]
    ecmp = {r["uplinks_m"]: r["collision_pct"] for r in m1["ecmp_rows"]}
    assert ecmp == {8: 99.76, 16: 87.92, 32: 61.43}, ecmp
    b = m1["barrier"]
    assert (b["t_ideal_step_ms"], b["t_actual_step_ms"], b["effective_compute_pct"], b["fleet_idle_loss_pct"]) == (180.0, 240.0, 75.0, 25.0)

    m2 = data["model2_ring_vs_tree"]
    h8 = m2["h100_8gpu_1gib"]
    assert (h8["steps"], h8["vol_gib"], h8["total_ms"]) == (14, 1.75, 4.77)
    r1k = m2["rdma_1024gpu_1gib"]
    assert (r1k["vol_gib"], r1k["total_ms"]) == (1.998, 53.14)
    sc = {r["n_gpus"]: r for r in m2["bucket_64mib_scaling"]}
    assert (sc[8]["ring_total_ms"], sc[8]["tree_total_ms"]) == (2.42, 2.71)
    assert (sc[64]["ring_total_ms"], sc[64]["tree_total_ms"]) == (3.27, 2.74)
    assert (sc[256]["ring_total_ms"], sc[256]["tree_total_ms"]) == (5.22, 2.76)
    assert (sc[1024]["ring_total_ms"], sc[1024]["tree_total_ms"]) == (12.91, 2.78)
    assert (sc[4096]["ring_steps"], sc[4096]["ring_lat_ms"], sc[4096]["ring_total_ms"]) == (8190, 40.95, 43.63)
    assert (sc[4096]["tree_steps"], sc[4096]["tree_total_ms"], sc[4096]["tree_speedup_x"]) == (24, 2.8, 15.6)

    m3 = data["model3_moe_and_cliff"]
    assert m3["moe_fp8_mib_per_gpu"] == 441.0
    assert m3["moe_fp8_wire_400g_ms"] == 9.25
    assert m3["moe_bf16_combine_mib_per_gpu"] == 661.5
    assert m3["b200_vs_400g_cliff_x"] == 18.0 and m3["b200_vs_800g_cliff_x"] == 9.0
    assert m3["pcie_acs_drop_pct"] > 60.0
    print("SELFTEST PASS: all 3 NET-18 models verified.")


def print_text_report(data):
    m1 = data["model1_ecmp_and_barrier"]
    print("=== MODEL 1: ECMP COLLISION & 16,384-GPU SYNC BARRIER ===")
    print("8 elephant flows ECMP: " + ", ".join(f"m={r['uplinks_m']}->{r['collision_pct']:.2f}%" for r in m1["ecmp_rows"]))
    b = m1["barrier"]
    print(f"Barrier (+{b['straggler_tail_ms']:.0f} ms tail): {b['t_ideal_step_ms']:.0f} -> {b['t_actual_step_ms']:.0f} ms ({b['effective_compute_pct']:.0f}% eff, -{b['fleet_idle_loss_pct']:.0f}% idle)")

    m2 = data["model2_ring_vs_tree"]
    h8 = m2["h100_8gpu_1gib"]
    print("\n=== MODEL 2: RING vs DOUBLE BINARY TREE ALLREDUCE ===")
    print(f"8xH100 1 GiB @ 400 GB/s: vol={h8['vol_gib']:.3f} GiB, {h8['steps']} steps, total={h8['total_ms']:.2f} ms")
    for r in m2["bucket_64mib_scaling"]:
        print(
            f"  N={r['n_gpus']:4d} (64 MiB @ 50 GB/s): Ring={r['ring_total_ms']:5.2f} ms ({r['ring_steps']:4d} steps) "
            f"vs Tree={r['tree_total_ms']:4.2f} ms ({r['tree_steps']:2d} steps, {r['tree_speedup_x']:4.1f}x)"
        )

    m3 = data["model3_moe_and_cliff"]
    print("\n=== MODEL 3: MoE ALL-TO-ALL, BANDWIDTH CLIFF & PCIe ACS ===")
    print(
        f"EP=64 MoE: FP8={m3['moe_fp8_mib_per_gpu']:.2f} MiB/GPU ({m3['moe_fp8_wire_400g_ms']:.2f} ms @ 400G), "
        f"BF16 combine={m3['moe_bf16_combine_mib_per_gpu']:.2f} MiB | "
        f"B200/400G cliff={m3['b200_vs_400g_cliff_x']:.0f}x | ACS drop=-{m3['pcie_acs_drop_pct']:.1f}%"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-18 quantitative models.")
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
