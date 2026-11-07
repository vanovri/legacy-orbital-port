"""Compile real solvers and check differential, analytic, and rejection gates.

Python 3.10+, standard library only. No network access or mocked executables.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, TypeGuard

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
TOLERANCE = 1e-12
GM = 3.986004418e14
RADIUS = 6.778137e6
LANGUAGES = ("fortran", "rust", "cpp")
PROFILES = ("optimized", "checked")

StateVector = tuple[float, float, float, float]

COMPILER_SETTINGS: dict[str, tuple[str, str, str]] = {
    "fortran": ("FC", "gfortran", "legacy_orbital.f"),
    "rust": ("RUSTC", "rustc", "orbital_solver.rs"),
    "cpp": ("CXX", "g++", "orbital_solver.cpp"),
}

INVALID_PAYLOADS: tuple[str, ...] = (
    "-1 1 1 1 0 0 1",
    "1000001 1 1 1 0 0 1",
    "1 0 1 1 0 0 1",
    "1 61 1 1 0 0 1",
    "1 1 -1 1 0 0 1",
    "1 1 1 0 0 0 1",
    "1 1 NaN 1 0 0 1",
    "1 1 1 Infinity 0 0 1",
    "1 1 1",
    "garbage",
    "1 1 1 1 0 0 1 extra",
    "1 1 1 1e300 1e300 0 0",
    "1 1 1 1 0 0 1\n1 1 1 1 0 0 1",
    "1 1 0 0.5 0 -1 0",
)


class CompilerInfo(TypedDict):
    version: str
    flags: tuple[str, ...]
    source_sha256: str
    diagnostics: str


class ScenarioRow(TypedDict):
    scenario: dict[str, Any]
    states: dict[str, StateVector]
    scaled_error: dict[str, float]


class PhysicsMetrics(TypedDict):
    energy_relative_drift: float
    angular_momentum_relative_drift: float
    circular_scaled_error: float
    convergence_errors_dt_40_20_10: list[float]
    convergence_ratios: list[float]
    analytic_free_drift: str


class InvalidInputEntry(TypedDict):
    language: str
    rejected_cases: int


class SuppliedBugReport(TypedDict):
    rejected: bool
    buggy_1000_steps: StateVector
    corrected_1000_steps: StateVector
    diagnostics: str


class TrajectoryPoint(TypedDict):
    step: int
    time_s: float
    states: dict[str, StateVector]


class ToleranceSpec(TypedDict):
    threshold: float
    comparison: str
    metric: str


class VerificationReport(TypedDict):
    schema_version: int
    status: str
    profile: str
    generated_utc: str
    platform: str
    python: str
    referee_sha256: str
    fixture_sha256: str
    tolerance: ToleranceSpec
    compilers: dict[str, CompilerInfo]
    scenario_count: int
    scenarios: list[ScenarioRow]
    physics: dict[str, PhysicsMetrics]
    invalid_inputs: list[InvalidInputEntry]
    supplied_bug: SuppliedBugReport
    trajectory: list[TrajectoryPoint]


def _is_real_number(value: object) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_state_vector(values: Sequence[float]) -> StateVector:
    if isinstance(values, (str, bytes)) or len(values) != 4:
        raise ValueError("Both states must contain exactly 4 components")
    if not all(_is_real_number(v) for v in values):
        raise ValueError("Cannot process non-finite or non-numeric state components")
    return (float(values[0]), float(values[1]), float(values[2]), float(values[3]))


@dataclass(frozen=True)
class Scenario:
    name: str
    steps: int = 10000
    dt: float = 1.0
    gm: float = GM
    state: StateVector = (RADIUS, 0.0, 0.0, 7668.6)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Scenario name must be a non-empty string")
        if isinstance(self.steps, bool) or not isinstance(self.steps, int) or self.steps < 0:
            raise ValueError("Scenario steps must be a non-negative integer")
        if not _is_real_number(self.dt) or float(self.dt) <= 0.0:
            raise ValueError("Scenario dt must be a positive finite number")
        if not _is_real_number(self.gm) or float(self.gm) < 0.0:
            raise ValueError("Scenario gm must be a non-negative finite number")
        normalized_state = _validate_state_vector(self.state)
        object.__setattr__(self, "dt", float(self.dt))
        object.__setattr__(self, "gm", float(self.gm))
        object.__setattr__(self, "state", normalized_state)

    def stdin(self) -> str:
        fields = " ".join(f"{v:.17e}" for v in (self.dt, self.gm, *self.state))
        return f"{self.steps} {fields}\n"


def run(
    command: Sequence[str],
    *,
    stdin: str = "",
    timeout: int = 60,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError("timeout must be a positive integer")
    cmd_list = [str(part) for part in command]
    if not cmd_list:
        raise ValueError("command must not be empty")
    cmd_display = " ".join(cmd_list)
    try:
        result = subprocess.run(
            cmd_list,
            input=stdin,
            text=True,
            capture_output=True,
            cwd=cwd or ROOT,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.error("Command timed out after %ss: %s", timeout, cmd_display)
        raise
    except subprocess.CalledProcessError as exc:
        logger.error("Command failed (%s): %s", exc.returncode, cmd_display)
        raise RuntimeError(
            f"Command failed ({exc.returncode}): {cmd_display}\n{exc.stderr or ''}\n{exc.stdout or ''}"
        ) from exc
    except OSError as exc:
        logger.error("OS error executing command %s: %s", cmd_display, exc)
        raise RuntimeError(f"Command execution error: {cmd_display}: {exc}") from exc

    if result.returncode != 0:
        logger.error("Command exited with code %s: %s", result.returncode, cmd_display)
        raise RuntimeError(
            f"Command failed ({result.returncode}): {cmd_display}\n{result.stderr}\n{result.stdout}"
        )
    return result


def parse_vec(output: str) -> StateVector:
    if not isinstance(output, str):
        raise TypeError("Expected string output from solver")
    tokens = output.split()
    if len(tokens) != 4:
        raise ValueError(f"Expected exactly 4 result fields, received {len(tokens)}")
    values = tuple(float(token.replace("D", "E").replace("d", "e")) for token in tokens)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Non-finite solver output")
    return (values[0], values[1], values[2], values[3])


def compare(reference: Sequence[float], candidate: Sequence[float]) -> float:
    ref_vec = _validate_state_vector(reference)
    cand_vec = _validate_state_vector(candidate)
    error = max(abs(a - b) / max(1.0, abs(a)) for a, b in zip(ref_vec, cand_vec))
    if error >= TOLERANCE:
        raise AssertionError(f"Scaled component error {error:.6e} >= {TOLERANCE:.1e}")
    return error


def compiler_flags(language: str, profile: str) -> tuple[str, ...]:
    if profile not in PROFILES:
        raise ValueError(f"Unsupported profile: {profile!r}")
    optimized = profile == "optimized"
    base: tuple[str, ...]
    extra: tuple[str, ...]
    if language == "fortran":
        base = (
            "-std=legacy",
            "-ffp-contract=off",
            "-fno-fast-math",
            "-fno-align-commons",
            "-Wall",
            "-Wextra",
            "-Werror=conversion",
            "-Werror=line-truncation",
        )
        extra = ("-O2",) if optimized else ("-O0", "-g", "-fcheck=all", "-ffpe-trap=invalid,zero,overflow")
        return (*base, *extra)
    if language == "cpp":
        base = ("-std=c++20", "-ffp-contract=off", "-fno-fast-math", "-Wall", "-Wextra", "-Werror")
        extra = ("-O2",) if optimized else ("-O0", "-g", "-fsanitize=undefined,bounds", "-fno-sanitize-recover=all")
        return (*base, *extra)
    if language == "rust":
        base = ("--edition=2021", "-D", "warnings", "-C", f"opt-level={2 if optimized else 0}")
        extra = () if optimized else ("-C", "debug-assertions=yes", "-C", "overflow-checks=yes")
        return (*base, *extra)
    raise ValueError(f"Unsupported solver language: {language!r}")


def compile_solvers(build_dir: Path, profile: str) -> tuple[dict[str, Path], dict[str, CompilerInfo]]:
    if profile not in PROFILES:
        raise ValueError(f"Unsupported profile: {profile!r}")
    build_dir.mkdir(parents=True, exist_ok=True)
    binaries: dict[str, Path] = {}
    metadata: dict[str, CompilerInfo] = {}
    suffix = ".exe" if os.name == "nt" else ""
    for language, (variable, default, source) in COMPILER_SETTINGS.items():
        compiler = shutil.which(os.environ.get(variable, default))
        if compiler is None:
            raise RuntimeError(f"Missing {default}. Install it or set {variable} to its executable path.")
        binary = (build_dir / f"orbital_{language}{suffix}").resolve()
        flags = compiler_flags(language, profile)
        source_path = ROOT / source
        result = run([compiler, *flags, str(source_path), "-o", str(binary)])
        version_line = run([compiler, "--version"]).stdout.splitlines()[0]
        binaries[language] = binary
        metadata[language] = {
            "version": version_line,
            "flags": flags,
            "source_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
            "diagnostics": result.stderr.strip().replace(str(ROOT) + os.sep, ""),
        }
    return binaries, metadata


def execute(binary: Path, scenario: Scenario) -> StateVector:
    return parse_vec(run([str(binary)], stdin=scenario.stdin(), timeout=15).stdout)


def scenarios() -> list[Scenario]:
    cases = [Scenario(f"checkpoint_{n}", steps=n) for n in (0, 1, 10, 100, 1000, 10000)]
    speed = math.sqrt(GM / RADIUS)
    cases += [
        Scenario("circular", state=(RADIUS, 0.0, 0.0, speed)),
        Scenario("retrograde", state=(RADIUS, 0.0, 0.0, -speed)),
        Scenario("eccentric", state=(RADIUS, 0.0, 0.0, 0.85 * speed)),
        Scenario("free_drift", steps=500, gm=0.0, state=(RADIUS, 1000.0, 50.0, -20.0)),
        Scenario("dimensionless", gm=1.0, dt=0.001, state=(1.0, 0.0, 0.0, 1.0)),
    ]
    generator = random.Random(20261019)
    for index in range(16):
        radius = generator.uniform(6.8e6, 4.2e7)
        angle = generator.uniform(-math.pi, math.pi)
        orbital_speed = math.sqrt(GM / radius) * generator.uniform(0.85, 1.1)
        cases.append(
            Scenario(
                f"seeded_{index:02}",
                steps=generator.choice((100, 1000, 10000)),
                dt=generator.choice((0.25, 0.5, 1.0, 2.0)),
                state=(
                    radius * math.cos(angle),
                    radius * math.sin(angle),
                    -orbital_speed * math.sin(angle),
                    orbital_speed * math.cos(angle),
                ),
            )
        )
    return cases


def invariants(state: Sequence[float], gm: float) -> tuple[float, float]:
    x, y, vx, vy = _validate_state_vector(state)
    if not _is_real_number(gm) or float(gm) < 0.0:
        raise ValueError("gm must be a non-negative finite number")
    r2 = x * x + y * y
    if not math.isfinite(r2) or r2 <= 0.0:
        raise ValueError("State radius must be positive and finite")
    radius = math.sqrt(r2)
    return ((vx * vx + vy * vy) / 2.0 - float(gm) / radius, x * vy - y * vx)


def circular_error(state: Sequence[float], scenario: Scenario) -> float:
    actual = _validate_state_vector(state)
    radius = scenario.state[0]
    if radius <= 0.0 or scenario.state[1] != 0.0 or scenario.gm <= 0.0:
        raise ValueError("circular_error requires positive +x radius and positive gm")
    speed = math.sqrt(scenario.gm / radius)
    theta = speed / radius * scenario.steps * scenario.dt
    exact = (
        radius * math.cos(theta),
        radius * math.sin(theta),
        -speed * math.sin(theta),
        speed * math.cos(theta),
    )
    return max(abs(a - b) / scale for a, b, scale in zip(actual, exact, (radius, radius, speed, speed)))


def _execute_parallel(
    binaries: Mapping[str, Path],
    scenario: Scenario,
    executor: ThreadPoolExecutor,
) -> dict[str, StateVector]:
    futures = {lang: executor.submit(execute, binary, scenario) for lang, binary in binaries.items()}
    return {lang: future.result() for lang, future in futures.items()}


def _evaluate_scenarios(
    binaries: Mapping[str, Path],
    case_list: Sequence[Scenario],
    executor: ThreadPoolExecutor,
) -> list[ScenarioRow]:
    rows: list[ScenarioRow] = []
    for scenario in case_list:
        states = _execute_parallel(binaries, scenario, executor)
        errors = {lang: compare(states["fortran"], states[lang]) for lang in ("rust", "cpp")}
        rows.append({"scenario": asdict(scenario), "states": states, "scaled_error": errors})
    return rows


def _verify_baseline_determinism(
    binaries: Mapping[str, Path],
    baseline: Mapping[str, StateVector],
) -> None:
    for lang, binary in binaries.items():
        compare(baseline[lang], parse_vec(run([str(binary)]).stdout))
        if execute(binary, Scenario("repeat")) != baseline[lang]:
            raise AssertionError(f"Non-deterministic baseline: {lang}")


def _evaluate_physics_gates(
    binaries: Mapping[str, Path],
    baseline: Mapping[str, StateVector],
    case_list: Sequence[Scenario],
) -> dict[str, PhysicsMetrics]:
    physical: dict[str, PhysicsMetrics] = {}
    energy0, momentum0 = invariants(Scenario("baseline").state, GM)
    circular = case_list[6]
    free = case_list[9]
    expected_free: StateVector = (
        free.state[0] + free.steps * free.dt * free.state[2],
        free.state[1] + free.steps * free.dt * free.state[3],
        free.state[2],
        free.state[3],
    )
    for lang, binary in binaries.items():
        energy1, momentum1 = invariants(baseline[lang], GM)
        energy_drift = abs((energy1 - energy0) / energy0)
        momentum_drift = abs((momentum1 - momentum0) / momentum0)
        if max(energy_drift, momentum_drift) >= 1e-8:
            raise AssertionError(
                f"Invariant drift: {lang}: energy={energy_drift}, momentum={momentum_drift}"
            )
        exact_error = circular_error(execute(binary, circular), circular)
        if exact_error >= 1e-8:
            raise AssertionError(f"Circular analytic oracle failed: {lang}: {exact_error}")
        errors = []
        for dt in (40.0, 20.0, 10.0):
            conv_case = replace(circular, steps=int(4000 / dt), dt=dt)
            errors.append(circular_error(execute(binary, conv_case), conv_case))
        ratios = [errors[0] / errors[1], errors[1] / errors[2]]
        if not all(8 < ratio < 32 for ratio in ratios):
            raise AssertionError(f"RK4 convergence failed: {lang}: {ratios}")
        compare(expected_free, execute(binary, free))
        physical[lang] = {
            "energy_relative_drift": energy_drift,
            "angular_momentum_relative_drift": momentum_drift,
            "circular_scaled_error": exact_error,
            "convergence_errors_dt_40_20_10": errors,
            "convergence_ratios": ratios,
            "analytic_free_drift": "pass",
        }
    return physical


def _verify_invalid_inputs(binaries: Mapping[str, Path]) -> list[InvalidInputEntry]:
    rejected: list[InvalidInputEntry] = []
    for lang, binary in binaries.items():
        for payload in INVALID_PAYLOADS:
            try:
                result = subprocess.run(
                    [str(binary)],
                    input=payload + "\n",
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                logger.error("Invalid-input check timed out for %s on payload %r", lang, payload)
                raise RuntimeError(f"Invalid-input check timed out for {lang}") from exc
            if result.returncode == 0:
                raise AssertionError(f"Accepted invalid input: {lang}: {payload}")
        rejected.append({"language": lang, "rejected_cases": len(INVALID_PAYLOADS)})
    return rejected


def _verify_supplied_bug_gate(
    binaries: Mapping[str, Path],
    fixture_source: Path,
) -> SuppliedBugReport:
    compiler = shutil.which(os.environ.get("FC", "gfortran"))
    if compiler is None:
        raise RuntimeError("Missing gfortran. Install it or set FC to its executable path.")
    suffix = ".exe" if os.name == "nt" else ""
    parent_dir = next(iter(binaries.values())).parent
    parent_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="supplied-bug-", dir=parent_dir) as tmp_dir:
        bug_binary = Path(tmp_dir) / f"supplied_bug{suffix}"
        compile_res = run(
            [
                compiler,
                "-std=legacy",
                "-O2",
                "-fno-align-commons",
                "-Wconversion",
                str(fixture_source),
                "-o",
                str(bug_binary),
            ]
        )
        buggy = parse_vec(run([str(bug_binary)]).stdout)
    corrected = execute(binaries["fortran"], Scenario("bug_reproduction", steps=1000))
    try:
        compare(corrected, buggy)
    except AssertionError:
        bug_rejected = True
    else:
        raise AssertionError("Supplied integer-stage defect escaped the parity gate")
    return {
        "rejected": bug_rejected,
        "buggy_1000_steps": buggy,
        "corrected_1000_steps": corrected,
        "diagnostics": compile_res.stderr.strip().replace(str(ROOT) + os.sep, ""),
    }


def _sample_trajectory(
    binaries: Mapping[str, Path],
    executor: ThreadPoolExecutor,
) -> list[TrajectoryPoint]:
    trajectory: list[TrajectoryPoint] = []
    for step in range(0, 10001, 100):
        case = Scenario("trajectory", steps=step)
        states = _execute_parallel(binaries, case, executor)
        for lang in ("rust", "cpp"):
            compare(states["fortran"], states[lang])
        trajectory.append({"step": step, "time_s": step * case.dt, "states": states})
    return trajectory


def verify(
    binaries: Mapping[str, Path],
    metadata: Mapping[str, CompilerInfo],
    profile: str,
) -> VerificationReport:
    case_list = scenarios()
    fixture_source = ROOT / "tests" / "fixtures" / "supplied_implicit_integer.f"
    with ThreadPoolExecutor(max_workers=3) as executor:
        rows = _evaluate_scenarios(binaries, case_list, executor)
        baseline = rows[5]["states"]
        _verify_baseline_determinism(binaries, baseline)
        physical = _evaluate_physics_gates(binaries, baseline, case_list)
        rejected = _verify_invalid_inputs(binaries)
        supplied_bug = _verify_supplied_bug_gate(binaries, fixture_source)
        trajectory = _sample_trajectory(binaries, executor)

    return {
        "schema_version": 1,
        "status": "pass",
        "profile": profile,
        "generated_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "referee_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "fixture_sha256": hashlib.sha256(fixture_source.read_bytes()).hexdigest(),
        "tolerance": {
            "threshold": TOLERANCE,
            "comparison": "strictly less than",
            "metric": "max_i(abs(reference_i-candidate_i)/max(1,abs(reference_i)))",
        },
        "compilers": dict(metadata),
        "scenario_count": len(rows),
        "scenarios": rows,
        "physics": physical,
        "invalid_inputs": rejected,
        "supplied_bug": supplied_bug,
        "trajectory": trajectory,
    }


def _write_json_atomic(
    destination: Path,
    payload: Mapping[str, Any],
    *,
    indent: int | None = None,
    allow_nan: bool = True,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=indent, allow_nan=allow_nan) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        text=True,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        os.replace(tmp_path, destination)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _stage_binaries(binaries: Mapping[str, Path], target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    for binary in binaries.values():
        destination = target_dir / binary.name
        if binary.resolve() == destination.resolve():
            continue
        try:
            shutil.copy2(binary, destination)
        except OSError as exc:
            logger.debug("Skipping staging binary %s to %s: %s", binary, destination, exc)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="optimized")
    parser.add_argument("--report", type=Path, default=ROOT / "reports" / "local-verification.json")
    args = parser.parse_args(argv)
    # Replace previous success before starting, so a failed run cannot leave a stale PASS.
    _write_json_atomic(args.report, {"status": "running", "profile": args.profile})
    build_root = ROOT / "build"
    build_root.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=f"{args.profile}-run-", dir=build_root) as isolated_dir:
            binaries, metadata = compile_solvers(Path(isolated_dir), args.profile)
            _stage_binaries(binaries, build_root / args.profile)
            report = verify(binaries, metadata, args.profile)
    except subprocess.TimeoutExpired as error:
        logger.error("Verification timed out: %s", error)
        _write_json_atomic(
            args.report,
            {"status": "failed", "profile": args.profile, "error_type": "TimeoutExpired", "error": str(error)},
            indent=2,
        )
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    except (AssertionError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        logger.error("Verification failed (%s): %s", type(error).__name__, error)
        _write_json_atomic(
            args.report,
            {"status": "failed", "profile": args.profile, "error_type": type(error).__name__, "error": str(error)},
            indent=2,
        )
        print(f"FAIL: {error}", file=sys.stderr)
        return 1

    _write_json_atomic(args.report, report, indent=2, allow_nan=False)
    maximum = max(max(row["scaled_error"].values()) for row in report["scenarios"])
    print(
        f"PASS [{args.profile}]: {report['scenario_count']} scenarios + 101 trajectory checkpoints; "
        f"max error {maximum:.3e} < {TOLERANCE:.1e}"
    )
    print(
        "Analytic circular/free-drift oracles, RK4 convergence, invariants, "
        "invalid-input and supplied-bug gates passed."
    )
    print(f"Report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
