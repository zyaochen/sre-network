"""Tests for arith.py against the worked examples in the book: python3 -m unittest discover -s tools"""

import contextlib
import io
import unittest

import arith


class ArithTest(unittest.TestCase):
    def test_bdp_fiber_mtu_serial(self):
        # 10 Gbps * 50 ms = 62,500,000 B (~59.60 MiB)
        self.assertAlmostEqual(arith.bdp_bytes(10, 50), 62_500_000)
        # 1000 km single-mode fiber: ~4.90 ms one-way, ~9.79 ms RTT
        ow, rtt = arith.fiber_delay_ms(1000)
        self.assertAlmostEqual(ow, 4.897, places=3)
        self.assertAlmostEqual(rtt, 9.793, places=3)
        # 1500B wire MTU - 50B VXLAN encap -> 1450B inner MTU, 1410B MSS
        inner, mss, eff = arith.mtu_efficiency(1500, 50)
        self.assertEqual(inner, 1450)
        self.assertEqual(mss, 1410)
        self.assertAlmostEqual(eff, 1410 / 1538, places=4)
        # 1500B on 10 Gbps = 12000 bits / 10 bits/ns = 1.2 us
        self.assertAlmostEqual(arith.serialization_us(1500, 10), 1.2)

    def test_tcp_mathis_and_initcwnd(self):
        # MSS=1460B, RTT=50ms, p=0.1% (0.001): 11680 / (0.05 * sqrt(0.001)) = 7.387 Mbps
        self.assertAlmostEqual(arith.mathis_mbps(1460, 50, 0.1), 7.387, places=3)
        self.assertEqual(arith.initcwnd_bytes(10, 1460), 14600)

    def test_queueing_and_buffers(self):
        self.assertAlmostEqual(arith.mm1_sojourn(10, 90), 100)
        with self.assertRaises(ValueError):
            arith.mm1_sojourn(10, 100)
        # 16 * 25 Gbps = 400 Gbps into 100 Gbps egress -> 300 Gbps excess for 50 us = 1,875,000 B
        self.assertAlmostEqual(arith.microburst_bytes(16, 25, 100, 50), 1_875_000)
        full, small = arith.appenzeller_buffer_bytes(10, 50, 10_000)
        self.assertAlmostEqual(full, 62_500_000)
        self.assertAlmostEqual(small, 625_000)

    def test_clos_and_ecmp(self):
        t2, t3 = arith.clos_ports(64)
        self.assertEqual(t2, 2048)
        self.assertEqual(t3, 65536)
        # Birthday paradox: 8 elephant flows over 16 ECMP paths -> 87.92% collision!
        self.assertAlmostEqual(arith.ecmp_collision_prob(16, 8), 0.8792, places=4)
        self.assertEqual(arith.ecmp_collision_prob(16, 17), 1.0)

    def test_failover_and_cloud_native(self):
        self.assertAlmostEqual(arith.headroom(3), 2 / 3)
        self.assertEqual(arith.dns_failover_s(30, 3, 60), 150)
        self.assertEqual(arith.bfd_detect_ms(50, 3), 150)
        self.assertEqual(arith.cidr_hosts(24, 4), (256, 252))
        self.assertEqual(arith.cidr_hosts(24, 2), (256, 254))
        ent, mem = arith.conntrack_usage(50_000, 120, 320)
        self.assertEqual(ent, 6_000_000)
        self.assertEqual(mem, 1_920_000_000)

    def test_ai_infra_arithmetic(self):
        # 400 Gbps, 100m fiber (~979.3 ns RTT) + 1200 ns MAC/PHY = 2179.3 ns -> 108,967 B + 8448 B
        hb = arith.pfc_headroom_bytes(400, 100, 1200, 4224)
        self.assertAlmostEqual(hb, 117_415, delta=5)
        # 1 GiB across 8 GPUs at 400 GB/s busbw: factor = 14/8 = 1.75 GiB = 1,879,048,192 B
        moved, ms = arith.ring_allreduce_ms(1, 8, 400, 5)
        self.assertAlmostEqual(moved / (1024**3), 1.75, places=4)
        self.assertAlmostEqual(ms, 4.768, places=2)
        # MoE EP=64: 4096 * 8 * 7168 * (63/64) * 2 = 462,422,016 B (~441.0 MiB), @ 400 Gbps = 9.25 ms
        b, us = arith.moe_alltoall_us(4096, 7168, 8, 64, 400)
        self.assertAlmostEqual(b / (1024**2), 441.0, places=2)
        self.assertAlmostEqual(us / 1000, 9.248, places=3)
        # KV cache: 2 * 80 * 8 * 128 * 2 * 4096 = 1,342,177,280 B (1280 MiB), @ 400 Gbps = 26.84 ms
        kv_b, kv_ms = arith.kv_transfer_ms(80, 8, 128, 2, 4096, 400)
        self.assertEqual(kv_b, 1_342_177_280)
        self.assertAlmostEqual(kv_ms, 26.844, places=3)

    def test_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arith.main(["ecmp", "16", "8"]), 0)
            self.assertEqual(arith.main(["nope"]), 2)
            self.assertEqual(arith.main(["mm1", "10", "100"]), 2)
        self.assertIn("87.92%", out.getvalue())

    def test_ipv6_ndp_and_nat64(self):
        inc, ns = arith.ndp_incomplete_entries(350, 3, 1.0)
        self.assertEqual(inc, 1_050)
        self.assertEqual(ns, 1_050)
        ports, min_ip, safe_ip = arith.nat64_ports(120_000, 2_500, 240.0, 70.0)
        self.assertEqual(ports, 720_000)
        self.assertEqual(min_ip, 12)
        self.assertEqual(safe_ip, 16)
        ports_opt, _, safe_opt = arith.nat64_ports(120_000, 500, 60.0, 70.0)
        self.assertEqual(ports_opt, 150_000)
        self.assertEqual(safe_opt, 4)

    def test_run_chapter_calc(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arith.main(["run", "23"]), 0)
            self.assertEqual(arith.main(["run", "24"]), 0)
        self.assertIn("1 chapter calc script", out.getvalue())


if __name__ == "__main__":
    unittest.main()
