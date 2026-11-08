# Legacy orbital port technical debt

Crosschecked 2026-11-08. Diffs are complete proposals against current source and have not been applied. Numerical parity remains a local software check, not physical orbit validation.

## 1. Use the existing bounded executor for invalid-input checks

Location: `verify_parity.py:429-448` and caller `verify_parity.py:517`.

The referee already owns three worker threads, but invalid-input checks run all three languages and fourteen payloads serially. Parallelize across languages while preserving each language's payload order and deterministic report ordering. The optional default keeps direct callers compatible.

```diff
diff --git a/verify_parity.py b/verify_parity.py
--- a/verify_parity.py
+++ b/verify_parity.py
@@ -426,9 +426,10 @@
     return physical
 
 
-def _verify_invalid_inputs(binaries: Mapping[str, Path]) -> list[InvalidInputEntry]:
-    rejected: list[InvalidInputEntry] = []
-    for lang, binary in binaries.items():
+def _verify_invalid_inputs(
+    binaries: Mapping[str, Path], executor: ThreadPoolExecutor | None = None
+) -> list[InvalidInputEntry]:
+    def check_language(lang: str, binary: Path) -> InvalidInputEntry:
         for payload in INVALID_PAYLOADS:
             try:
                 result = subprocess.run(
@@ -444,8 +445,12 @@
                 raise RuntimeError(f"Invalid-input check timed out for {lang}") from exc
             if result.returncode == 0:
                 raise AssertionError(f"Accepted invalid input: {lang}: {payload}")
-        rejected.append({"language": lang, "rejected_cases": len(INVALID_PAYLOADS)})
-    return rejected
+        return {"language": lang, "rejected_cases": len(INVALID_PAYLOADS)}
+
+    if executor is None:
+        return [check_language(lang, binary) for lang, binary in binaries.items()]
+    futures = [executor.submit(check_language, lang, binary) for lang, binary in binaries.items()]
+    return [future.result() for future in futures]
 
 
 def _verify_supplied_bug_gate(
@@ -514,7 +519,7 @@
         baseline = rows[5]["states"]
         _verify_baseline_determinism(binaries, baseline)
         physical = _evaluate_physics_gates(binaries, baseline, case_list)
-        rejected = _verify_invalid_inputs(binaries)
+        rejected = _verify_invalid_inputs(binaries, executor)
         supplied_bug = _verify_supplied_bug_gate(binaries, fixture_source)
         trajectory = _sample_trajectory(binaries, executor)
 
```

Validation: Compare rejected counts and exception behavior against the serial implementation. Assert at most three compiler/solver checks run concurrently and every spawned subprocess retains its 15-second timeout. Run the full native parity suite.

## 2. Reuse identical scenario checkpoints during trajectory sampling

Location: `verify_parity.py:491-502` and `verify_parity.py:513-519`.

Trajectory sampling repeats default-input states already present in the scenario results. The earlier proposal added a cache argument but never supplied it. This proposal includes both lookup and caller wiring. It caches only scenarios whose initial state, gm and dt match the trajectory defaults, preserving the independent baseline determinism and supplied-defect gates.

```diff
diff --git a/verify_parity.py b/verify_parity.py
--- a/verify_parity.py
+++ b/verify_parity.py
@@ -491,11 +491,14 @@
 def _sample_trajectory(
     binaries: Mapping[str, Path],
     executor: ThreadPoolExecutor,
+    cached_checkpoints: Mapping[int, dict[str, StateVector]] | None = None,
 ) -> list[TrajectoryPoint]:
     trajectory: list[TrajectoryPoint] = []
     for step in range(0, 10001, 100):
         case = Scenario("trajectory", steps=step)
-        states = _execute_parallel(binaries, case, executor)
+        states = (cached_checkpoints or {}).get(step)
+        if states is None:
+            states = _execute_parallel(binaries, case, executor)
         for lang in ("rust", "cpp"):
             compare(states["fortran"], states[lang])
         trajectory.append({"step": step, "time_s": step * case.dt, "states": states})
@@ -516,7 +519,14 @@
         physical = _evaluate_physics_gates(binaries, baseline, case_list)
         rejected = _verify_invalid_inputs(binaries)
         supplied_bug = _verify_supplied_bug_gate(binaries, fixture_source)
-        trajectory = _sample_trajectory(binaries, executor)
+        default_case = Scenario("trajectory")
+        checkpoint_cache = {
+            case.steps: row["states"]
+            for case, row in zip(case_list, rows)
+            if case.dt == default_case.dt and case.gm == default_case.gm
+            and case.state == default_case.state
+        }
+        trajectory = _sample_trajectory(binaries, executor, checkpoint_cache)
 
     return {
         "schema_version": 1,
```

Validation: Compare the entire trajectory report with the uncached implementation. Use a fake execute function to count avoided calls and verify a different initial state, gm or dt is never reused. Native numerical gate results must remain identical.
