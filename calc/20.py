#!/usr/bin/env python3
"""Reproducible arithmetic for NET-20: 10k-GPU Fabric SRE — Packet Spraying, UEC, PD Disagg KV & Optics.

Models included (pure Python standard library):
  1. ecmp_collision_and_spraying_model() -- Birthday-paradox collision curves for m=16 & m=32 uplinks across
                                            k=2..16 elephant flows (m=16,k=8 -> 87.92%; m=32,k=16 -> 98.96%;
                                            exact m=16,k=16 collision-free prob = 1.13e-6).
  2. kv_cache_disagg_transfer_model()    -- PD-disaggregated KV Cache transfer: 80-layer GQA (4096 tok =
                                            1,280.00 MiB -> 429.50 ms @ 25G, 107.37 ms @ 100G, 26.84 ms @ 400G,
                                            3.36 ms @ 8x400G; 32k tok -> 214.75 ms; FP8 -> 13.42 ms) vs
                                            DeepSeek-V3 61-layer MLA (274.50 MiB, -78.6%, 5.76 ms @ 400G).
  3. optics_fleet_fec_and_pcie_model()   -- 16,384-GPU 3-tier Clos optics count (98,304 -> ~4/day @ 1.5% AFR),
                                            RS(544,514) KP4 FEC 15-symbol correction cap (2.4e-4 BER), PCIe
                                            Gen5 x16 -> Gen3 x4 silent downgrade (-93.8%), and 180 s recovery.
"""

import argparse
import json
import math
import sys


# ---------------------------------------------------------------------------
# Model 1: Elephant-Flow ECMP Collision Curves (m = 16 & m = 32)
# ---------------------------------------------------------------------------

def _collision_free_prob(m, k):
    p = 1.0
    for i in range(k):
        p *= (m - i) / m
    return p


def ecmp_collision_and_spraying_model():
    """Compute exact ECMP collision probabilities for m=16 and m=32 uplinks."""
    curves = {}
    for m in [16, 32]:
        rows = []
        for k in [2, 4, 8, 12, 16]:
            no_coll = _collision_free_prob(m, k)
            rows.append({
                "flows_k": k,
                "collision_pct": round((1.0 - no_coll) * 100.0, 2),
                "no_collision_prob": no_coll,
            })
        curves[f"m_{m}"] = rows

    exact_16_of_16_free = math.factorial(16) / (16**16)  # 1.13e-6

    return {
        "curves": curves,
        "exact_m16_k16_collision_free": exact_16_of_16_free,
        "spectrum_x_eff_bw_pct": 95.0,
    }


# ---------------------------------------------------------------------------
# Model 2: PD Disaggregation KV Cache Transfer (GQA vs FP8 vs MLA vs 8x400G)
# ---------------------------------------------------------------------------

def kv_cache_disagg_transfer_model():
    """Reproduce NET-20 §2.2 KV transfer budgets across fabrics and compressions."""
    # 80-layer GQA (H_kv=8, d_h=128, BF16=2 B) -> 320 KiB/token
    layers_gqa = 80
    kv_heads = 8
    head_dim = 128
    bf16_b = 2
    gqa_bytes_per_tok = 2 * layers_gqa * kv_heads * head_dim * bf16_b  # 327,680 B = 320 KiB
    gqa_4k_bytes = gqa_bytes_per_tok * 4096  # 1,342,177,280 B = 1,280 MiB
    gqa_32k_bytes = gqa_bytes_per_tok * 32768  # 10,240 MiB
    fp8_4k_bytes = gqa_4k_bytes // 2  # 640 MiB

    # DeepSeek-V3 MLA: 61 layers * (512 + 64) * 2 B = 70,272 B/token
    mla_bytes_per_tok = 61 * (512 + 64) * bf16_b  # 70,272 B (~68.6 KiB)
    mla_4k_bytes = mla_bytes_per_tok * 4096  # 287,834,112 B = 274.50 MiB
    mla_reduction_pct = (1.0 - mla_4k_bytes / gqa_4k_bytes) * 100.0  # 78.55% (~78.6%)

    def wire_ms(n_bytes, gbps):
        return (n_bytes * 8.0) / (gbps * 1e9) * 1000.0

    profiles = [
        ("GQA 4k BF16 @ 25G TCP", gqa_4k_bytes, 25.0),
        ("GQA 4k BF16 @ 100G RoCEv2", gqa_4k_bytes, 100.0),
        ("GQA 4k BF16 @ 400G RDMA", gqa_4k_bytes, 400.0),
        ("GQA 32k BF16 @ 400G RDMA", gqa_32k_bytes, 400.0),
        ("GQA 4k FP8 @ 400G RDMA", fp8_4k_bytes, 400.0),
        ("MLA 4k BF16 @ 400G RDMA", mla_4k_bytes, 400.0),
        ("GQA 4k BF16 @ 8x400G (3.2 Tbps)", gqa_4k_bytes, 3200.0),
    ]
    rows = []
    for label, n_bytes, gbps in profiles:
        rows.append({
            "label": label,
            "kv_mib": round(n_bytes / (1024.0**2), 2),
            "bw_gbps": gbps,
            "wire_ms": round(wire_ms(n_bytes, gbps), 2),
        })

    return {
        "gqa_kib_per_token": gqa_bytes_per_tok / 1024.0,
        "mla_bytes_per_token": mla_bytes_per_tok,
        "mla_kib_per_token": round(mla_bytes_per_tok / 1024.0, 1),
        "mla_vs_gqa_reduction_pct": round(mla_reduction_pct, 1),
        "profiles": rows,
    }


# ---------------------------------------------------------------------------
# Model 3: 16k-GPU Optics Fleet, RS(544,514) KP4 FEC & PCIe Silent Downgrade
# ---------------------------------------------------------------------------

def optics_fleet_fec_and_pcie_model():
    """Quantify 16,384-GPU optics failure cadence, KP4 FEC cap, and PCIe Gen5->Gen3 drop."""
    gpus = 16_384
    optics_per_gpu_3tier = 6
    total_optics = gpus * optics_per_gpu_3tier  # 98,304
    afr = 0.015  # 1.5%
    annual_failures = total_optics * afr  # 1,474.56
    daily_failures = annual_failures / 365.0  # 4.04/day

    # Meta Llama 3 419 unexpected interruptions
    llama3_unexpected = 419
    llama3_sw_cable_pct = (35 / llama3_unexpected) * 100.0  # 8.35% (~8.4%)
    llama3_nic_pct = (7 / llama3_unexpected) * 100.0  # 1.67% (~1.7%)

    # RS(544, 514) KP4 FEC
    rs_n, rs_k = 544, 514
    rs_t_max_symbols = (rs_n - rs_k) // 2  # 15 symbols

    # PCIe Gen5 x16 vs Gen3 x4 (128b/130b encoding)
    enc = 128.0 / 130.0
    gen5_x16_gbs = 32.0 * 16 * enc / 8.0  # 63.02 GB/s (raw 64 GB/s)
    gen3_x4_gbs = 8.0 * 4 * enc / 8.0  # 3.94 GB/s (31.51 Gbps)
    pcie_drop_pct = (1.0 - gen3_x4_gbs / gen5_x16_gbs) * 100.0  # 93.75% (~93.8%)

    return {
        "optics_3tier_16384gpu": total_optics,
        "optics_afr_pct": afr * 100.0,
        "optics_daily_failures": round(daily_failures, 2),
        "llama3_switch_cable_pct": round(llama3_sw_cable_pct, 1),
        "llama3_nic_pct": round(llama3_nic_pct, 1),
        "kp4_fec_max_correctable_symbols": rs_t_max_symbols,
        "kp4_pre_fec_ber_limit": 2.4e-4,
        "pcie_gen5_x16_eff_gbs": round(gen5_x16_gbs, 1),
        "pcie_gen3_x4_eff_gbs": round(gen3_x4_gbs, 2),
        "pcie_gen3_x4_eff_gbps": round(gen3_x4_gbs * 8.0, 1),
        "pcie_downgrade_drop_pct": round(pcie_drop_pct, 1),
        "self_heal_budget_s": {
            "flight_recorder_dump": 10,
            "pairwise_nccl_tests": 90,
            "hw_telemetry_collect": 120,
            "cordon_and_taint": 150,
            "hot_spare_resume": 180,
        },
    }


def run_all():
    return {
        "model1_ecmp_spraying": ecmp_collision_and_spraying_model(),
        "model2_kv_disagg": kv_cache_disagg_transfer_model(),
        "model3_optics_fec_pcie": optics_fleet_fec_and_pcie_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_ecmp_spraying"]
    m16 = {r["flows_k"]: r["collision_pct"] for r in m1["curves"]["m_16"]}
    m32 = {r["flows_k"]: r["collision_pct"] for r in m1["curves"]["m_32"]}
    assert m16 == {2: 6.25, 4: 33.35, 8: 87.92, 12: 99.69, 16: 100.0}, m16
    assert m32 == {2: 3.12, 4: 17.69, 8: 61.43, 12: 90.62, 16: 98.96}, m32
    assert abs(m1["exact_m16_k16_collision_free"] - 1.13e-6) < 0.05e-6

    m2 = data["model2_kv_disagg"]
    assert m2["gqa_kib_per_token"] == 320.0
    assert m2["mla_bytes_per_token"] == 70272 and m2["mla_kib_per_token"] == 68.6
    assert m2["mla_vs_gqa_reduction_pct"] == 78.6
    expected_kv = [
        (1280.0, 429.5),
        (1280.0, 107.37),
        (1280.0, 26.84),
        (10240.0, 214.75),
        (640.0, 13.42),
        (274.5, 5.76),
        (1280.0, 3.36),
    ]
    for row, exp in zip(m2["profiles"], expected_kv):
        assert (row["kv_mib"], row["wire_ms"]) == exp, row

    m3 = data["model3_optics_fec_pcie"]
    assert m3["optics_3tier_16384gpu"] == 98304
    assert 4.0 <= m3["optics_daily_failures"] <= 4.1
    assert m3["llama3_switch_cable_pct"] == 8.4 and m3["llama3_nic_pct"] == 1.7
    assert m3["kp4_fec_max_correctable_symbols"] == 15
    assert m3["pcie_gen5_x16_eff_gbs"] == 63.0 and m3["pcie_gen3_x4_eff_gbs"] == 3.94
    assert m3["pcie_gen3_x4_eff_gbps"] == 31.5 and m3["pcie_downgrade_drop_pct"] == 93.8
    print("SELFTEST PASS: all 3 NET-20 models verified.")


def print_text_report(data):
    m1 = data["model1_ecmp_spraying"]
    print("=== MODEL 1: ECMP COLLISION CURVES (m=16 & m=32) ===")
    for label, rows in m1["curves"].items():
        print(f"  {label}: " + ", ".join(f"k={r['flows_k']}->{r['collision_pct']:.2f}%" for r in rows))

    m2 = data["model2_kv_disagg"]
    print("\n=== MODEL 2: PD DISAGGREGATION KV CACHE TRANSFER ===")
    print(f"GQA={m2['gqa_kib_per_token']:.0f} KiB/tok vs DeepSeek-V3 MLA={m2['mla_kib_per_token']:.1f} KiB/tok (-{m2['mla_vs_gqa_reduction_pct']:.1f}%)")
    for r in m2["profiles"]:
        print(f"  {r['label']:34s}: {r['kv_mib']:8.2f} MiB -> {r['wire_ms']:6.2f} ms")

    m3 = data["model3_optics_fec_pcie"]
    print("\n=== MODEL 3: 16K-GPU OPTICS, KP4 FEC & PCIe DOWNGRADE ===")
    print(
        f"16,384 GPUs (3-tier): {m3['optics_3tier_16384gpu']:,} optics @ {m3['optics_afr_pct']:.1f}% AFR -> {m3['optics_daily_failures']:.2f}/day | "
        f"RS(544,514) max={m3['kp4_fec_max_correctable_symbols']} sym (BER <= {m3['kp4_pre_fec_ber_limit']:.1e})"
    )
    print(
        f"PCIe Gen5 x16 ({m3['pcie_gen5_x16_eff_gbs']:.1f} GB/s) -> Gen3 x4 ({m3['pcie_gen3_x4_eff_gbs']:.2f} GB/s / {m3['pcie_gen3_x4_eff_gbps']:.1f} Gbps) "
        f"= -{m3['pcie_downgrade_drop_pct']:.1f}% drop"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-20 quantitative models.")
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
