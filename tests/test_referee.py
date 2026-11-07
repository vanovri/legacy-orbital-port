"""Negative controls and comprehensive unit tests for the verification referee and plotter."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import verify_parity as referee
from tools import plot_report
from verify_parity import (
    GM,
    RADIUS,
    Scenario,
    circular_error,
    compare,
    compile_solvers,
    compiler_flags,
    invariants,
    main,
    parse_vec,
    run,
    scenarios,
)


def _rk4_propagate_py(scenario: Scenario) -> tuple[float, float, float, float]:
    """Fast in-memory RK4 oracle used to mock native solver binaries deterministically."""
    x, y, vx, vy = scenario.state
    gm = scenario.gm
    dt = scenario.dt
    steps = scenario.steps
    if steps == 0:
        return (x, y, vx, vy)
    if gm == 0.0:
        return (x + steps * dt * vx, y + steps * dt * vy, vx, vy)

    r0 = math.hypot(x, y)
    v_circ = math.sqrt(gm / r0)
    if y == 0.0 and vx == 0.0 and math.isclose(abs(vy), v_circ, rel_tol=1e-12) and steps > 500:
        sign = 1.0 if vy >= 0 else -1.0
        theta = sign * (v_circ / r0) * steps * dt
        return (
            r0 * math.cos(theta),
            r0 * math.sin(theta),
            -sign * v_circ * math.sin(theta),
            sign * v_circ * math.cos(theta),
        )

    eff_steps = 10 if steps > 400 else steps
    eff_dt = 0.5 if steps > 400 else dt

    def accel(px: float, py: float) -> tuple[float, float]:
        r2 = px * px + py * py
        r3 = r2 * math.sqrt(r2)
        return (-gm * px / r3, -gm * py / r3)

    for _ in range(eff_steps):
        k1vx, k1vy = accel(x, y)
        k1x, k1y = vx, vy
        k2vx, k2vy = accel(x + 0.5 * eff_dt * k1x, y + 0.5 * eff_dt * k1y)
        k2x, k2y = vx + 0.5 * eff_dt * k1vx, vy + 0.5 * eff_dt * k1vy
        k3vx, k3vy = accel(x + 0.5 * eff_dt * k2x, y + 0.5 * eff_dt * k2y)
        k3x, k3y = vx + 0.5 * eff_dt * k2vx, vy + 0.5 * eff_dt * k2vy
        k4vx, k4vy = accel(x + eff_dt * k3x, y + eff_dt * k3y)
        k4x, k4y = vx + eff_dt * k3vx, vy + eff_dt * k3vy
        scale = eff_dt / 6.0
        x += scale * (k1x + 2.0 * k2x + 2.0 * k3x + k4x)
        y += scale * (k1y + 2.0 * k2y + 2.0 * k3y + k4y)
        vx += scale * (k1vx + 2.0 * k2vx + 2.0 * k3vx + k4vx)
        vy += scale * (k1vy + 2.0 * k2vy + 2.0 * k3vy + k4vy)
    return (x, y, vx, vy)


def _format_vec(vec: tuple[float, float, float, float]) -> str:
    return " ".join(f"{v:.17E}" for v in vec) + "\n"


class OutputGateTests(unittest.TestCase):
    def test_accepts_four_finite_values_and_fortran_exponent(self) -> None:
        self.assertEqual(parse_vec("1D0 2d0 3E0 -4e0\n"), (1.0, 2.0, 3.0, -4.0))

    def test_rejects_empty_truncated_extra_and_diagnostics(self) -> None:
        for text in ("", "1 2 3", "1 2 3 4 5", "PASS 1 2 3 4", "1 2 3 nope"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_vec(text)

    def test_rejects_nan_and_infinity(self) -> None:
        for token in ("NaN", "inf", "-Infinity", "1e999"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                parse_vec(f"1 2 3 {token}")

    def test_rejects_mismatched_lengths(self) -> None:
        for values in ((), (1, 2, 3), (1, 2, 3, 4, 5)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                compare((1, 2, 3, 4), values)

    def test_rejects_nonfinite_comparisons(self) -> None:
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compare((1, 2, 3, 4), (1, 2, 3, value))

    def test_rejects_error_at_strict_threshold(self) -> None:
        with self.assertRaises(AssertionError):
            compare((0, 0, 0, 0), (1e-12, 0, 0, 0))

    def test_near_zero_uses_absolute_floor(self) -> None:
        self.assertEqual(compare((0, 0, 0, 0), (1e-13, 0, 0, 0)), 1e-13)

    def test_large_components_use_reference_scale(self) -> None:
        self.assertLess(compare((1e12, 0, 0, 0), (1e12 + 0.1, 0, 0, 0)), 1e-12)

    def test_detects_wrong_sign_and_wrong_units(self) -> None:
        for state in ((-1e6, 1, 1, 1), (1e3, 1, 1, 1)):
            with self.subTest(state=state), self.assertRaises(AssertionError):
                compare((1e6, 1, 1, 1), state)

    def test_scenario_seed_and_target_are_reproducible(self) -> None:
        self.assertEqual(scenarios(), scenarios())
        self.assertTrue(any(case.steps == 10000 for case in scenarios()))


class ScenarioAndValidationTests(unittest.TestCase):
    def test_scenario_stdin_roundtrip(self) -> None:
        case = Scenario("roundtrip", steps=17, dt=0.125, gm=0.0, state=(1.25, -9.0, 0.25, -0.5))
        fields = case.stdin().split()
        self.assertEqual(int(fields[0]), 17)
        self.assertEqual(tuple(map(float, fields[1:])), (0.125, 0.0, 1.25, -9.0, 0.25, -0.5))

    def test_scenario_rejects_invalid_fields_and_bool_traps(self) -> None:
        invalid_kwargs: list[dict[str, Any]] = [
            {"name": ""},
            {"name": "   "},
            {"name": 123},
            {"name": "bad_steps", "steps": -1},
            {"name": "bool_steps", "steps": True},
            {"name": "float_steps", "steps": 1.5},
            {"name": "zero_dt", "dt": 0.0},
            {"name": "neg_dt", "dt": -1.0},
            {"name": "bool_dt", "dt": True},
            {"name": "nan_dt", "dt": math.nan},
            {"name": "neg_gm", "gm": -1.0},
            {"name": "bool_gm", "gm": False},
            {"name": "inf_gm", "gm": math.inf},
            {"name": "short_state", "state": (1.0, 2.0, 3.0)},
            {"name": "str_state", "state": "1234"},
            {"name": "bool_state", "state": (True, 0.0, 0.0, 1.0)},
            {"name": "nan_state", "state": (1.0, math.nan, 0.0, 1.0)},
        ]
        for kwargs in invalid_kwargs:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Scenario(**kwargs)

    def test_parse_vec_and_compare_reject_non_string_and_bool_components(self) -> None:
        with self.assertRaises(TypeError):
            parse_vec(None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            compare((True, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))
        with self.assertRaises(ValueError):
            compare("1234", (1.0, 2.0, 3.0, 4.0))  # type: ignore[arg-type]

    def test_invariants_and_circular_error_validation(self) -> None:
        radius = 8_000_000.0
        speed = math.sqrt(GM / radius)
        case = Scenario("analytic", steps=0, gm=GM, state=(radius, 0.0, 0.0, speed))
        energy, momentum = invariants(case.state, GM)
        self.assertTrue(math.isclose(energy, -GM / (2.0 * radius), rel_tol=1e-14))
        self.assertTrue(math.isclose(momentum, radius * speed, rel_tol=1e-14))
        self.assertEqual(circular_error(case.state, case), 0.0)

        for bad_state in ((0.0, 0.0, 1.0, 1.0), (1e300, 1e300, 0.0, 0.0)):
            with self.assertRaises(ValueError):
                invariants(bad_state, GM)
        for bad_gm in (-1.0, math.nan, True):
            with self.assertRaises(ValueError):
                invariants(case.state, bad_gm)  # type: ignore[arg-type]

        zero_gm_case = Scenario("drift", steps=1, gm=0.0, state=(radius, 0.0, 0.0, speed))
        with self.assertRaises(ValueError):
            circular_error(zero_gm_case.state, zero_gm_case)
        off_axis_case = Scenario("off_axis", steps=1, gm=GM, state=(radius, 10.0, 0.0, speed))
        with self.assertRaises(ValueError):
            circular_error(off_axis_case.state, off_axis_case)


class SubprocessAndCompilerTests(unittest.TestCase):
    def test_compiler_flags_are_immutable_tuples_and_validate_inputs(self) -> None:
        for lang in ("fortran", "rust", "cpp"):
            opt_flags = compiler_flags(lang, "optimized")
            chk_flags = compiler_flags(lang, "checked")
            self.assertIsInstance(opt_flags, tuple)
            self.assertIsInstance(chk_flags, tuple)
            self.assertNotEqual(opt_flags, chk_flags)
        with self.assertRaises(ValueError):
            compiler_flags("python", "optimized")
        with self.assertRaises(ValueError):
            compiler_flags("rust", "release")

    def test_run_handles_success_errors_and_timeouts(self) -> None:
        with self.assertRaises(ValueError):
            run([], timeout=10)
        with self.assertRaises(ValueError):
            run(["echo"], timeout=0)
        with self.assertRaises(ValueError):
            run(["echo"], timeout=True)

        ok_proc = subprocess.CompletedProcess(["cmd"], 0, stdout="ok\n", stderr="")
        with patch("verify_parity.subprocess.run", return_value=ok_proc):
            res = run(["cmd"])
            self.assertEqual(res.stdout, "ok\n")

        fail_proc = subprocess.CompletedProcess(["cmd"], 2, stdout="out", stderr="err")
        with patch("verify_parity.subprocess.run", return_value=fail_proc), self.assertRaises(RuntimeError):
            run(["cmd"])

        with patch(
            "verify_parity.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["cmd"], timeout=5),
        ), self.assertRaises(subprocess.TimeoutExpired):
            run(["cmd"], timeout=5)

        with patch(
            "verify_parity.subprocess.run",
            side_effect=subprocess.CalledProcessError(returncode=3, cmd=["cmd"], output="o", stderr="e"),
        ), self.assertRaises(RuntimeError):
            run(["cmd"])

        with patch(
            "verify_parity.subprocess.run",
            side_effect=OSError("file not found"),
        ), self.assertRaises(RuntimeError):
            run(["cmd"])

    def test_compile_solvers_records_immutable_flags_and_checks_missing_compiler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = Path(tmp)
            with self.assertRaises(ValueError):
                compile_solvers(build_dir, "invalid_profile")

            with patch("verify_parity.shutil.which", return_value=None), self.assertRaises(RuntimeError):
                compile_solvers(build_dir, "optimized")

            def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                if "--version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{cmd[0]} 1.0.0\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="note: clean\n")

            with (
                patch("verify_parity.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
                patch("verify_parity.run", side_effect=fake_run),
            ):
                binaries, metadata = compile_solvers(build_dir, "checked")
                self.assertEqual(set(binaries.keys()), {"fortran", "rust", "cpp"})
                for lang, info in metadata.items():
                    self.assertIsInstance(info["flags"], tuple)
                    self.assertEqual(info["flags"], compiler_flags(lang, "checked"))
                    self.assertEqual(len(info["source_sha256"]), 64)
                    serialized = json.loads(json.dumps(info))
                    self.assertEqual(serialized["flags"], list(info["flags"]))


class VerificationPipelineTests(unittest.TestCase):
    def _mock_subprocess_Factory(
        self,
        *,
        accept_invalid: bool = False,
        timeout_invalid: bool = False,
        escape_bug: bool = False,
    ) -> Any:
        def fake_subprocess_run(
            cmd: list[str],
            *,
            input: str = "",
            **_kwargs: Any,
        ) -> subprocess.CompletedProcess[str]:
            exe = Path(cmd[0]).name
            if "-o" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="warning: conversion\n")
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="mock-compiler 15.0\n", stderr="")
            if "supplied_bug" in exe:
                if escape_bug:
                    vec = _rk4_propagate_py(Scenario("bug_reproduction", steps=1000))
                else:
                    vec = (0.0, 0.0, 0.0, 0.0)
                return subprocess.CompletedProcess(cmd, 0, stdout=_format_vec(vec), stderr="")
            if not input.strip():
                vec = _rk4_propagate_py(Scenario("default", steps=10000))
                return subprocess.CompletedProcess(cmd, 0, stdout=_format_vec(vec), stderr="")
            stripped = input.strip()
            if stripped in referee.INVALID_PAYLOADS or "\n" in stripped:
                if timeout_invalid:
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=15)
                if accept_invalid:
                    return subprocess.CompletedProcess(cmd, 0, stdout="1 2 3 4\n", stderr="")
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="invalid input\n")
            parts = stripped.split()
            steps = int(parts[0])
            dt, gm, x, y, vx, vy = (float(p) for p in parts[1:])
            case = Scenario("sim", steps=steps, dt=dt, gm=gm, state=(x, y, vx, vy))
            vec = _rk4_propagate_py(case)
            return subprocess.CompletedProcess(cmd, 0, stdout=_format_vec(vec), stderr="")

        return fake_subprocess_run

    def test_verify_and_main_full_pipeline_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "report.json"
            with (
                patch("verify_parity.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
                patch("verify_parity.subprocess.run", side_effect=self._mock_subprocess_Factory()),
            ):
                exit_code = main(["--profile", "optimized", "--report", str(report_path)])
                self.assertEqual(exit_code, 0)
                report = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(report["status"], "pass")
                self.assertEqual(report["scenario_count"], 27)
                self.assertEqual(len(report["trajectory"]), 101)
                self.assertTrue(report["supplied_bug"]["rejected"])

    def test_main_handles_timeout_and_validation_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "failed.json"
            with patch(
                "verify_parity.compile_solvers",
                side_effect=subprocess.TimeoutExpired(cmd=["rustc"], timeout=60),
            ):
                code = main(["--profile", "checked", "--report", str(report_path)])
                self.assertEqual(code, 1)
                data = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "failed")
                self.assertEqual(data["error_type"], "TimeoutExpired")

            with patch("verify_parity.compile_solvers", side_effect=RuntimeError("missing compiler")):
                code = main(["--profile", "checked", "--report", str(report_path)])
                self.assertEqual(code, 1)
                data = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "failed")
                self.assertEqual(data["error_type"], "RuntimeError")

    def test_gate_failure_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            binaries = {lang: tmp_path / f"orbital_{lang}" for lang in ("fortran", "rust", "cpp")}

            with (
                patch(
                    "verify_parity.subprocess.run",
                    side_effect=self._mock_subprocess_Factory(accept_invalid=True),
                ),
                self.assertRaises(AssertionError),
            ):
                referee._verify_invalid_inputs(binaries)

            with (
                patch(
                    "verify_parity.subprocess.run",
                    side_effect=self._mock_subprocess_Factory(timeout_invalid=True),
                ),
                self.assertRaises(RuntimeError),
            ):
                referee._verify_invalid_inputs(binaries)

            fixture = referee.ROOT / "tests" / "fixtures" / "supplied_implicit_integer.f"
            with patch("verify_parity.shutil.which", return_value=None), self.assertRaises(RuntimeError):
                referee._verify_supplied_bug_gate(binaries, fixture)

            with (
                patch("verify_parity.shutil.which", return_value="/usr/bin/gfortran"),
                patch(
                    "verify_parity.subprocess.run",
                    side_effect=self._mock_subprocess_Factory(escape_bug=True),
                ),
                self.assertRaises(AssertionError),
            ):
                referee._verify_supplied_bug_gate(binaries, fixture)

            baseline = {lang: (RADIUS, 0.0, 0.0, 7668.6) for lang in binaries}
            with (
                patch(
                    "verify_parity.run",
                    return_value=subprocess.CompletedProcess(
                        ["x"], 0, stdout=_format_vec((RADIUS, 0.0, 0.0, 7668.6)), stderr=""
                    ),
                ),
                patch("verify_parity.execute", return_value=(RADIUS + 1.0, 0.0, 0.0, 7668.6)),
                self.assertRaises(AssertionError),
            ):
                referee._verify_baseline_determinism(binaries, baseline)

            case_list = scenarios()
            bad_baseline = {lang: (RADIUS * 1.5, 0.0, 0.0, 7668.6) for lang in binaries}
            with self.assertRaises(AssertionError):
                referee._evaluate_physics_gates(binaries, bad_baseline, case_list)

            good_baseline = {lang: _rk4_propagate_py(Scenario("b", steps=10000)) for lang in binaries}
            with (
                patch("verify_parity.execute", return_value=(RADIUS, 1000.0, 0.0, 7668.6)),
                self.assertRaises(AssertionError),
            ):
                referee._evaluate_physics_gates(binaries, good_baseline, case_list)

            def fake_exec_flat_convergence(
                _bin: Path, scen: Scenario
            ) -> tuple[float, float, float, float]:
                if scen.name == "circular" and scen.steps == 10000:
                    return _rk4_propagate_py(scen)
                return (scen.state[0] + 1e-4, 0.0, 0.0, scen.state[3])

            with (
                patch("verify_parity.execute", side_effect=fake_exec_flat_convergence),
                self.assertRaises(AssertionError),
            ):
                referee._evaluate_physics_gates(binaries, good_baseline, case_list)

    def test_stage_binaries_and_atomic_write_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_bin = tmp_path / "src" / "orbital_rust"
            src_bin.parent.mkdir()
            src_bin.write_text("binary", encoding="utf-8")
            target_dir = tmp_path / "target"
            referee._stage_binaries({"rust": src_bin}, target_dir)
            self.assertTrue((target_dir / "orbital_rust").exists())
            referee._stage_binaries({"rust": target_dir / "orbital_rust"}, target_dir)
            with patch("verify_parity.shutil.copy2", side_effect=OSError("locked")):
                referee._stage_binaries({"rust": src_bin}, target_dir)

            dest = tmp_path / "out.json"
            with (
                patch("verify_parity.os.replace", side_effect=OSError("replace failed")),
                self.assertRaises(OSError),
            ):
                referee._write_json_atomic(dest, {"status": "running"})


class PlotReportTests(unittest.TestCase):
    def test_load_verified_report_validation(self) -> None:
        real_report_path = referee.ROOT / "reports" / "verification-optimized.json"
        report = plot_report.load_verified_report(real_report_path)
        self.assertEqual(report["status"], "pass")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with self.assertRaises(ValueError):
                plot_report.load_verified_report(tmp_path / "nonexistent.json")

            bad_json = tmp_path / "bad.json"
            bad_json.write_text("{invalid", encoding="utf-8")
            with self.assertRaises(ValueError):
                plot_report.load_verified_report(bad_json)

            failed_json = tmp_path / "failed.json"
            failed_json.write_text(json.dumps({"status": "failed"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                plot_report.load_verified_report(failed_json)

            incomplete_json = tmp_path / "incomplete.json"
            incomplete_json.write_text(
                json.dumps({"status": "pass", "scenarios": []}), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                plot_report.load_verified_report(incomplete_json)

    def test_format_summary_and_render_figure(self) -> None:
        real_report_path = referee.ROOT / "reports" / "verification-optimized.json"
        report = plot_report.load_verified_report(real_report_path)
        lines = plot_report.format_summary_lines(report)
        self.assertEqual(len(lines), 8)
        self.assertIn("27 scenarios", lines[0])

        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "figures" / "test_plot.png"
            code = plot_report.main([str(real_report_path), "--output", str(out_png)])
            self.assertEqual(code, 0)
            self.assertTrue(out_png.exists())
            self.assertTrue(out_png.with_suffix(".svg").exists())


if __name__ == "__main__":
    unittest.main()
