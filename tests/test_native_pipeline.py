"""Automated unit and pipeline verification tests for legacy-orbital-port."""

from __future__ import annotations

import math
import unittest

import verify_parity as vp


class NativeOrbitalParityTests(unittest.TestCase):
    def test_scenario_validation_and_stdin_serialization(self) -> None:
        s = vp.Scenario("leo_check", steps=100, dt=0.5)
        line = s.stdin()
        self.assertTrue(line.startswith("100 "))
        self.assertTrue(line.endswith("\n"))
        with self.assertRaises(ValueError):
            vp.Scenario("", steps=10)
        with self.assertRaises(ValueError):
            vp.Scenario("bad_steps", steps=-1)
        with self.assertRaises(ValueError):
            vp.Scenario("bad_dt", dt=0.0)

    def test_invariants_and_circular_oracle_accuracy(self) -> None:
        speed = math.sqrt(vp.GM / vp.RADIUS)
        circ = vp.Scenario("circular", steps=0, dt=1.0, state=(vp.RADIUS, 0.0, 0.0, speed))
        self.assertAlmostEqual(vp.circular_error(circ.state, circ), 0.0, places=15)
        energy, momentum = vp.invariants(circ.state, vp.GM)
        self.assertAlmostEqual(energy, -vp.GM / (2.0 * vp.RADIUS), places=5)
        self.assertAlmostEqual(momentum, vp.RADIUS * speed, places=3)

    def test_parse_vec_fortran_d_exponent_and_compare_gate(self) -> None:
        vec = vp.parse_vec("6.77813700000000000D+06 0.0D+00 0.0d+00 7.66860000000000000D+03")
        self.assertEqual(vec, (6778137.0, 0.0, 0.0, 7668.6))
        err = vp.compare(vec, (6778137.0 + 1e-9, 0.0, 0.0, 7668.6))
        self.assertLess(err, vp.TOLERANCE)
        with self.assertRaises(AssertionError):
            vp.compare(vec, (6778138.0, 0.0, 0.0, 7668.6))


if __name__ == "__main__":
    unittest.main()
