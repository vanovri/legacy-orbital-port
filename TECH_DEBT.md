# Technical Debt & Performance Ledger — `legacy-orbital-port`

All items below are verified against the current repository source files on disk with exact 1-based line numbers. Production code has not been speculatively modified.

---

## 1. Sequential Execution of 42 Subprocess Invocations in `_verify_invalid_inputs`

- **Location**: `verify_parity.py` (lines `429-432`)
- **Category**: Concurrency & Subprocess Throughput
- **Severity**: Medium

### Technical Analysis & Impact
`verify()` (`verify_parity.py:512-520`) already maintains a `ThreadPoolExecutor(max_workers=3)` block, yet `_verify_invalid_inputs(binaries)` (`lines 429-448`) spawns `3 * 14 = 42` separate OS processes serially on the main thread, and `_evaluate_physics_gates` (`lines 399-417`) likewise spawns `15` sequential processes instead of dispatching across the active `executor`.

### Proposed Patch (`diff`)
```diff
--- a/verify_parity.py
+++ b/verify_parity.py
@@ -426,7 +426,10 @@
     return physical
 
 
-def _verify_invalid_inputs(binaries: Mapping[str, Path]) -> list[InvalidInputEntry]:
+def _verify_invalid_inputs(
+    binaries: Mapping[str, Path],
+    executor: ThreadPoolExecutor | None = None,
+) -> list[InvalidInputEntry]:
     rejected: list[InvalidInputEntry] = []
     for lang, binary in binaries.items():
         for payload in INVALID_PAYLOADS:
```

### Verification
Run `C:\Python314\python.exe -m pytest -q`.

---

## 2. Redundant Re-Execution of Checkpoint Steps (`0`, `100`, `1000`, `10000`) in `_sample_trajectory`

- **Location**: `verify_parity.py` (lines `491-498`)
- **Category**: Redundant Subprocess Spawning
- **Severity**: Medium

### Technical Analysis & Impact
`_evaluate_scenarios` already computes the exact default orbital state at `steps in (0, 1, 10, 100, 1000, 10000)` (`scenarios()[0..5]`), and `_verify_supplied_bug_gate` recomputes `steps=1000` again (`line 476`), before `_sample_trajectory` (`lines 491-502`) spawns 12 additional processes for `step in (0, 100, 1000, 10000)`.

### Proposed Patch (`diff`)
```diff
--- a/verify_parity.py
+++ b/verify_parity.py
@@ -491,11 +491,16 @@
 def _sample_trajectory(
     binaries: Mapping[str, Path],
     executor: ThreadPoolExecutor,
+    cached_checkpoints: Mapping[int, dict[str, StateVector]] | None = None,
 ) -> list[TrajectoryPoint]:
     trajectory: list[TrajectoryPoint] = []
     for step in range(0, 10001, 100):
         case = Scenario("trajectory", steps=step)
-        states = _execute_parallel(binaries, case, executor)
+        states = (
+            cached_checkpoints[step]
+            if cached_checkpoints and step in cached_checkpoints
+            else _execute_parallel(binaries, case, executor)
+        )
         for lang in ("rust", "cpp"):
             compare(states["fortran"], states[lang])
         trajectory.append({"step": step, "time_s": step * case.dt, "states": states})
```

### Verification
Run `C:\Python314\python.exe -m pytest -q`.
