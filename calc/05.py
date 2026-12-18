#!/usr/bin/env python3
"""Reproducible arithmetic for NET-05: Linux Kernel Networking Stack.

Models included (pure Python standard library):
  1. tso_gro_packet_rate_model()    -- Stack-traversal PPS on 10G / 25G / 100G links without offload
                                       vs 44xMSS (64,240 B) TSO/GSO/GRO super-skbs (-97.7% PPS).
  2. ring_and_truesize_model()      -- 4096-slot rx_ring buffer time (4.9 ms @ 10G), 16-queue DDIO
                                       L3 working set (128-256 MiB), and 64 B skb->truesize blow-up.
  3. conntrack_littles_law_model()  -- 50k flows/s x 120 s = 6M entries (1,831.1 MiB slab), 5.24 s
                                       default table exhaustion, bucket-ratio <= 4 rule, and NOTRACK.
  4. accept_queue_overflow_model()  -- min(backlog, somaxconn) overflow during JVM GC pauses (200 ms
                                       @ 1000/s -> 72 drops; 220 ms @ 800/s -> 48 drops).
  5. ephemeral_port_pool_model()    -- Default 32768..60999 (28,232 ports -> 470 QPS over 60 s TW)
                                       vs expanded 10240..65535 (55,296 ports).
"""

import argparse
import json
import sys


# ---------------------------------------------------------------------------
# Model 1: TSO / GSO / GRO Stack-Traversal Packet Rate Reduction
# ---------------------------------------------------------------------------

def tso_gro_packet_rate_model():
    """Compare raw 1500 B MTU PPS vs 44xMSS super-skb traversal across 10/25/100G."""
    wire_frame_bits = 1538 * 8  # 12,304 bits
    mss_b = 1460
    coalesce_factor = 44
    super_payload_b = coalesce_factor * mss_b  # 64,240 B
    reduction_pct = (1.0 - 1.0 / coalesce_factor) * 100.0  # 97.727% -> 97.7%

    rows = []
    for gbps in [10, 25, 100]:
        raw_kpps = (gbps * 1e9 / wire_frame_bits) / 1e3
        offload_kpps = raw_kpps / coalesce_factor
        ns_per_pkt_raw = 1e6 / raw_kpps
        rows.append({
            "bw_gbps": gbps,
            "raw_kpps": round(raw_kpps, 1),
            "offload_kpps": round(offload_kpps, 1),
            "raw_ns_per_pkt": round(ns_per_pkt_raw, 1),
        })
    return {
        "wire_frame_bits": wire_frame_bits,
        "coalesce_factor": coalesce_factor,
        "super_payload_b": super_payload_b,
        "pps_reduction_pct": round(reduction_pct, 1),
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Model 2: Ring Buffer Depth, DDIO Working Set & skb->truesize Amplification
# ---------------------------------------------------------------------------

def ring_and_truesize_model():
    """Compute 4096-slot rx_ring delay/L3 footprint and 64 B truesize efficiency."""
    slots = 4096
    frame_b = 1500
    buf_ms_10g = (slots * frame_b * 8.0) / 10e9 * 1000.0  # 4.9152 ms
    queues = 16
    l3_min_mib = (queues * slots * 2048) / (1024**2)  # 128 MiB
    l3_max_mib = (queues * slots * 4096) / (1024**2)  # 256 MiB

    rmem_mib = 6.0
    small_payload_b = 64
    eff_2k = small_payload_b / 2048.0
    eff_4k = small_payload_b / 4096.0
    actual_kib_2k = rmem_mib * 1024.0 * eff_2k  # 192 KiB
    actual_kib_4k = rmem_mib * 1024.0 * eff_4k  # 96 KiB

    return {
        "ring_slots": slots,
        "buf_ms_at_10g": round(buf_ms_10g, 1),
        "queues": queues,
        "ddio_working_set_mib": [int(l3_min_mib), int(l3_max_mib)],
        "truesize_64b_in_2k_pct": round(eff_2k * 100.0, 2),
        "truesize_64b_in_4k_pct": round(eff_4k * 100.0, 2),
        "rmem_6mib_actual_payload_kib_2k": round(actual_kib_2k, 1),
        "rmem_6mib_actual_payload_kib_4k": round(actual_kib_4k, 1),
    }


# ---------------------------------------------------------------------------
# Model 3: nf_conntrack Little's Law, Exhaustion Time & Hash Bucket Ratio
# ---------------------------------------------------------------------------

def conntrack_littles_law_model():
    """Evaluate 50k flows/s x 120 s steady state, 262,144 default limit, and bucket ratio."""
    new_fps = 50_000
    timeout_s = 120
    bytes_per_entry = 320

    steady_entries = new_fps * timeout_s  # 6,000,000
    steady_slab_b = steady_entries * bytes_per_entry  # 1,920,000,000 B
    steady_slab_mib = steady_slab_b / (1024.0**2)  # 1,831.05 MiB

    default_max = 262_144
    default_slab_mib = (default_max * bytes_per_entry) / (1024.0**2)  # 80.0 MiB
    time_to_full_s = default_max / new_fps  # 5.24288 s

    scaled_max = 1 << 23  # 8,388,608
    scaled_buckets = 1 << 21  # 2,097,152
    scaled_ratio = scaled_max / scaled_buckets  # 4.0
    # Each connection inserts 2 tuples (orig + reply) into hash table
    unscaled_nodes_per_bucket_262k = (scaled_max * 2) / default_max  # 64
    unscaled_nodes_per_bucket_65k = (scaled_max * 2) / 65_536  # 256

    return {
        "new_flows_per_s": new_fps,
        "timeout_s": timeout_s,
        "bytes_per_entry": bytes_per_entry,
        "steady_entries": steady_entries,
        "steady_slab_mib": round(steady_slab_mib, 1),
        "default_max": default_max,
        "default_slab_mib": round(default_slab_mib, 1),
        "default_time_to_full_s": round(time_to_full_s, 2),
        "scaled_max": scaled_max,
        "scaled_buckets": scaled_buckets,
        "scaled_bucket_ratio": scaled_ratio,
        "unscaled_nodes_per_bucket_262k": int(unscaled_nodes_per_bucket_262k),
        "unscaled_nodes_per_bucket_65k": int(unscaled_nodes_per_bucket_65k),
        "notrack_entries": 0,
        "notrack_slab_mib": 0.0,
    }


# ---------------------------------------------------------------------------
# Model 4: Accept Queue Overflow During Application GC Stalls
# ---------------------------------------------------------------------------

def accept_queue_overflow_model():
    """Model min(backlog, somaxconn) queue overflow under GC pause bursts."""
    cases = [
        ("§4.1 example (1000 conn/s, 200 ms GC, backlog=128)", 128, 4096, 1000, 0.200),
        ("§5.3 Case 2 (800 conn/s, 220 ms GC, backlog=128)", 128, 4096, 800, 0.220),
        ("Fixed Case 2 (800 conn/s, 220 ms GC, backlog=4096)", 4096, 4096, 800, 0.220),
    ]
    rows = []
    for label, backlog, somaxconn, rate_s, pause_s in cases:
        eff_q = min(backlog, somaxconn)
        arrivals = round(rate_s * pause_s)
        drops = max(0, arrivals - eff_q)
        rows.append({
            "label": label,
            "effective_queue": eff_q,
            "arrivals_during_pause": arrivals,
            "dropped_acks": drops,
        })
    return {"cases": rows}


# ---------------------------------------------------------------------------
# Model 5: Ephemeral Port Pool Exhaustion Under Short Connections
# ---------------------------------------------------------------------------

def ephemeral_port_pool_model():
    """Compute single-backend short-connection QPS ceiling over 60 s TIME_WAIT."""
    tw_s = 60.0
    def_ports = 60999 - 32768 + 1  # 28,232
    exp_ports = 65535 - 10240 + 1  # 55,296
    return {
        "time_wait_s": tw_s,
        "default_range": "32768-60999",
        "default_ports": def_ports,
        "default_max_qps": round(def_ports / tw_s, 1),
        "expanded_range": "10240-65535",
        "expanded_ports": exp_ports,
        "expanded_max_qps": round(exp_ports / tw_s, 1),
    }


def run_all():
    return {
        "model1_tso_gro_pps": tso_gro_packet_rate_model(),
        "model2_ring_truesize": ring_and_truesize_model(),
        "model3_conntrack": conntrack_littles_law_model(),
        "model4_accept_queue": accept_queue_overflow_model(),
        "model5_ephemeral_ports": ephemeral_port_pool_model(),
    }


def selftest():
    data = run_all()
    m1 = data["model1_tso_gro_pps"]
    assert m1["super_payload_b"] == 64240
    assert m1["pps_reduction_pct"] == 97.7
    by_bw = {r["bw_gbps"]: r for r in m1["rows"]}
    assert by_bw[10]["raw_kpps"] == 812.7 and by_bw[10]["offload_kpps"] == 18.5
    assert by_bw[25]["raw_kpps"] == 2031.9 and by_bw[25]["offload_kpps"] == 46.2
    assert by_bw[100]["raw_kpps"] == 8127.4 and by_bw[100]["offload_kpps"] == 184.7

    m2 = data["model2_ring_truesize"]
    assert m2["buf_ms_at_10g"] == 4.9
    assert m2["ddio_working_set_mib"] == [128, 256]
    assert m2["rmem_6mib_actual_payload_kib_2k"] == 192.0
    assert m2["rmem_6mib_actual_payload_kib_4k"] == 96.0

    m3 = data["model3_conntrack"]
    assert m3["steady_entries"] == 6_000_000
    assert m3["steady_slab_mib"] == 1831.1
    assert m3["default_slab_mib"] == 80.0
    assert m3["default_time_to_full_s"] == 5.24
    assert m3["scaled_bucket_ratio"] == 4.0
    assert m3["unscaled_nodes_per_bucket_262k"] == 64
    assert m3["unscaled_nodes_per_bucket_65k"] == 256

    m4 = data["model4_accept_queue"]["cases"]
    assert m4[0]["arrivals_during_pause"] == 200 and m4[0]["dropped_acks"] == 72
    assert m4[1]["arrivals_during_pause"] == 176 and m4[1]["dropped_acks"] == 48
    assert m4[2]["dropped_acks"] == 0

    m5 = data["model5_ephemeral_ports"]
    assert m5["default_ports"] == 28232
    assert abs(m5["default_max_qps"] - 470.5) < 0.2
    assert m5["expanded_ports"] == 55296
    print("SELFTEST PASS: all 5 NET-05 models verified.")


def print_text_report(data):
    m1 = data["model1_tso_gro_pps"]
    print(f"=== MODEL 1: TSO/GSO/GRO PACKET RATE (-{m1['pps_reduction_pct']:.1f}%) ===")
    for r in m1["rows"]:
        print(
            f"  {r['bw_gbps']:3d} Gbps | raw={r['raw_kpps']:6.1f} kpps ({r['raw_ns_per_pkt']:5.1f} ns/pkt) "
            f"-> 44xMSS={r['offload_kpps']:5.1f} kpps"
        )

    m2 = data["model2_ring_truesize"]
    print("\n=== MODEL 2: RING BUFFER & truesize AMPLIFICATION ===")
    print(
        f"4096-slot rx_ring @ 10G: {m2['buf_ms_at_10g']:.1f} ms | 16-queue DDIO working set: "
        f"{m2['ddio_working_set_mib'][0]}-{m2['ddio_working_set_mib'][1]} MiB"
    )
    print(
        f"64 B payload in 6 MiB rmem: 2K page -> {m2['rmem_6mib_actual_payload_kib_2k']:.0f} KiB "
        f"({m2['truesize_64b_in_2k_pct']:.2f}%), 4K page -> {m2['rmem_6mib_actual_payload_kib_4k']:.0f} KiB"
    )

    m3 = data["model3_conntrack"]
    print("\n=== MODEL 3: nf_conntrack LITTLE'S LAW ===")
    print(
        f"{m3['new_flows_per_s']:,}/s x {m3['timeout_s']} s = {m3['steady_entries']:,} entries "
        f"({m3['steady_slab_mib']:.1f} MiB) | default {m3['default_max']:,} fills in {m3['default_time_to_full_s']:.2f} s"
    )
    print(
        f"Scaled max={m3['scaled_max']:,}, buckets={m3['scaled_buckets']:,} (ratio={m3['scaled_bucket_ratio']:.1f}) "
        f"| unscaled 262k/65k buckets -> {m3['unscaled_nodes_per_bucket_262k']}/{m3['unscaled_nodes_per_bucket_65k']} nodes/bucket"
    )

    print("\n=== MODEL 4: ACCEPT QUEUE OVERFLOW DURING GC ===")
    for c in data["model4_accept_queue"]["cases"]:
        print(f"  {c['label']}: eff_q={c['effective_queue']}, arrivals={c['arrivals_during_pause']}, drops={c['dropped_acks']}")

    m5 = data["model5_ephemeral_ports"]
    print("\n=== MODEL 5: EPHEMERAL PORT EXHAUSTION ===")
    print(
        f"Default ({m5['default_range']}): {m5['default_ports']:,} ports -> {m5['default_max_qps']:.1f} QPS | "
        f"Expanded ({m5['expanded_range']}): {m5['expanded_ports']:,} ports -> {m5['expanded_max_qps']:.1f} QPS"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="NET-05 quantitative models.")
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
