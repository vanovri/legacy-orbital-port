# Architecture — `legacy-orbital-port`

Crosschecked 2026-11-08 against the current working tree.

## 1. System Context & Data Flow (`graph TD`)
```mermaid
graph TD
    F77["legacy_orbital.f<br/>Fortran 77 RK4 Propagator"] -->|gfortran| FBIN["orbital_fortran.exe"]
    CPP["orbital_solver.cpp<br/>C++20 RK4 Solver"] -->|g++ -std=c++20| CBIN["orbital_cpp.exe"]
    RS["orbital_solver.rs<br/>Rust 2021 RK4 Solver"] -->|rustc| RBIN["orbital_rust.exe"]
    BUG["tests/fixtures/supplied_implicit_integer.f<br/>Implicit-Integer Defect Fixture"] -->|gfortran| BBIN["supplied_bug.exe"]
    VP["verify_parity.py<br/>Differential & Physics Referee"] --> FBIN
    VP --> CBIN
    VP --> RBIN
    VP --> BBIN
    VP --> REP["reports/local-verification.json"]
```

## 2. Execution Sequence (`sequenceDiagram`)
```mermaid
sequenceDiagram
    participant V as verify_parity.py
    participant C as Compilers (gfortran / rustc / g++)
    participant S as Solver Binaries (ThreadPoolExecutor)
    participant P as Physics & Defect Gates
    V->>C: Compile Fortran, Rust, and C++ solvers (optimized/checked)
    C-->>V: Native executables + SHA-256 provenance
    V->>S: Execute 27 scenarios in parallel via stdin/stdout
    S-->>V: 4-component state vectors (x, y, vx, vy)
    V->>P: Enforce scaled error < 1e-12, energy/momentum drift < 1e-8, RK4 order, 14 invalid inputs, & supplied bug rejection
    P-->>V: Atomic JSON verification report (reports/local-verification.json)
```

## 3. Module Breakdown & State Management
- `legacy_orbital.f`: Fixed-form Fortran 77 planar two-body RK4 propagator.
- `orbital_solver.cpp` & `orbital_solver.rs`: Modern C++20 and Rust 2021 ports matching the Fortran evaluation order and input validation gates.
- `verify_parity.py`: Standard-library referee compiling all three solvers, running 27 scenarios + 101 trajectory checkpoints + 14 invalid payloads + supplied implicit-integer defect gate, and atomically writing `reports/local-verification.json`.

## 4. Verification
```powershell
C:\Python314\python.exe -m pytest -q
```
