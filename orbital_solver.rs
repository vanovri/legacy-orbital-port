#![forbid(unsafe_code)]

use std::error::Error;
use std::fmt;
use std::io::{self, Read};

pub const DEFAULT_GM: f64 = 3.986004418e14;
pub const DEFAULT_DT: f64 = 1.0;
pub const DEFAULT_STEPS: usize = 10_000;
pub const DEFAULT_X: f64 = 6.778137e6;
pub const DEFAULT_Y: f64 = 0.0;
pub const DEFAULT_VX: f64 = 0.0;
pub const DEFAULT_VY: f64 = 7.6686e3;

pub const MAX_GM: f64 = 1e20;
pub const MAX_DT: f64 = 60.0;
pub const MAX_STEPS: usize = 1_000_000;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SolverError {
    Io(String),
    MultipleInputLines,
    WrongFieldCount(usize),
    InvalidSteps(String),
    InvalidNumber(String),
    InvalidParameters(&'static str),
    SingularRadius,
    NonFiniteResult,
}

impl fmt::Display for SolverError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(msg) => write!(f, "I/O error: {msg}"),
            Self::MultipleInputLines => write!(f, "expected one input line"),
            Self::WrongFieldCount(count) => {
                write!(f, "expected: steps dt gm x y vx vy (got {count} fields)")
            }
            Self::InvalidSteps(token) => write!(f, "invalid steps: {token}"),
            Self::InvalidNumber(token) => write!(f, "invalid number: {token}"),
            Self::InvalidParameters(reason) => write!(f, "invalid simulation parameters: {reason}"),
            Self::SingularRadius => write!(f, "singular or unrepresentable radius"),
            Self::NonFiniteResult => write!(f, "non-finite result"),
        }
    }
}

impl Error for SolverError {}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct SimConfig {
    pub gm: f64,
    pub dt: f64,
    pub nsteps: usize,
}

impl Default for SimConfig {
    fn default() -> Self {
        Self {
            gm: DEFAULT_GM,
            dt: DEFAULT_DT,
            nsteps: DEFAULT_STEPS,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct OrbitalState {
    pub x: f64,
    pub y: f64,
    pub vx: f64,
    pub vy: f64,
}

impl Default for OrbitalState {
    fn default() -> Self {
        Self {
            x: DEFAULT_X,
            y: DEFAULT_Y,
            vx: DEFAULT_VX,
            vy: DEFAULT_VY,
        }
    }
}

impl OrbitalState {
    pub fn radius_squared(&self) -> f64 {
        self.x * self.x + self.y * self.y
    }

    pub fn is_finite(&self) -> bool {
        [self.x, self.y, self.vx, self.vy]
            .iter()
            .all(|value| value.is_finite())
    }

    fn accel(px: f64, py: f64, gm: f64) -> Result<(f64, f64), SolverError> {
        let r2 = px * px + py * py;
        let r3 = r2 * r2.sqrt();
        if !r3.is_finite() || r3 <= 0.0 {
            return Err(SolverError::SingularRadius);
        }
        Ok((-gm * px / r3, -gm * py / r3))
    }

    pub fn rk4_step(&mut self, cfg: &SimConfig) -> Result<(), SolverError> {
        let dt = cfg.dt;
        let (k1vx, k1vy) = Self::accel(self.x, self.y, cfg.gm)?;
        let (k1x, k1y) = (self.vx, self.vy);
        let (k2vx, k2vy) =
            Self::accel(self.x + 0.5 * dt * k1x, self.y + 0.5 * dt * k1y, cfg.gm)?;
        let (k2x, k2y) = (self.vx + 0.5 * dt * k1vx, self.vy + 0.5 * dt * k1vy);
        let (k3vx, k3vy) =
            Self::accel(self.x + 0.5 * dt * k2x, self.y + 0.5 * dt * k2y, cfg.gm)?;
        let (k3x, k3y) = (self.vx + 0.5 * dt * k2vx, self.vy + 0.5 * dt * k2vy);
        let (k4vx, k4vy) = Self::accel(self.x + dt * k3x, self.y + dt * k3y, cfg.gm)?;
        let (k4x, k4y) = (self.vx + dt * k3vx, self.vy + dt * k3vy);
        let scale = dt / 6.0;
        self.x += scale * (k1x + 2.0 * k2x + 2.0 * k3x + k4x);
        self.y += scale * (k1y + 2.0 * k2y + 2.0 * k3y + k4y);
        self.vx += scale * (k1vx + 2.0 * k2vx + 2.0 * k3vx + k4vx);
        self.vy += scale * (k1vy + 2.0 * k2vy + 2.0 * k3vy + k4vy);
        Ok(())
    }
}

pub fn parse_fortran_f64(token: &str) -> Result<f64, SolverError> {
    let parsed = if token.contains(['D', 'd']) {
        token.replace(['D', 'd'], "E").parse::<f64>()
    } else {
        token.parse::<f64>()
    };
    parsed.map_err(|_| SolverError::InvalidNumber(token.to_string()))
}

pub fn validate_inputs(cfg: &SimConfig, state: &OrbitalState) -> Result<(), SolverError> {
    if !cfg.dt.is_finite() || !cfg.gm.is_finite() || !state.is_finite() {
        return Err(SolverError::InvalidParameters("non-finite parameter"));
    }
    if !(0.0..=MAX_GM).contains(&cfg.gm) {
        return Err(SolverError::InvalidParameters("gm out of bounds"));
    }
    if cfg.dt <= 0.0 || cfg.dt > MAX_DT {
        return Err(SolverError::InvalidParameters("dt out of bounds"));
    }
    if cfg.nsteps > MAX_STEPS {
        return Err(SolverError::InvalidParameters("nsteps out of bounds"));
    }
    if state.radius_squared() <= 0.0 {
        return Err(SolverError::InvalidParameters("non-positive initial radius"));
    }
    Ok(())
}

pub fn parse_input(input: &str) -> Result<(SimConfig, OrbitalState), SolverError> {
    if input.lines().skip(1).any(|line| !line.trim().is_empty()) {
        return Err(SolverError::MultipleInputLines);
    }
    let mut cfg = SimConfig::default();
    let mut state = OrbitalState::default();
    if !input.trim().is_empty() {
        let fields: Vec<&str> = input.split_whitespace().collect();
        if fields.len() != 7 {
            return Err(SolverError::WrongFieldCount(fields.len()));
        }
        cfg.nsteps = fields[0]
            .parse::<usize>()
            .map_err(|_| SolverError::InvalidSteps(fields[0].to_string()))?;
        let mut values = [0.0_f64; 6];
        for (slot, token) in values.iter_mut().zip(&fields[1..]) {
            *slot = parse_fortran_f64(token)?;
        }
        cfg.dt = values[0];
        cfg.gm = values[1];
        state = OrbitalState {
            x: values[2],
            y: values[3],
            vx: values[4],
            vy: values[5],
        };
    }
    validate_inputs(&cfg, &state)?;
    Ok((cfg, state))
}

pub fn propagate(cfg: &SimConfig, initial: OrbitalState) -> Result<OrbitalState, SolverError> {
    validate_inputs(cfg, &initial)?;
    let mut state = initial;
    for _ in 0..cfg.nsteps {
        state.rk4_step(cfg)?;
    }
    if !state.is_finite() {
        return Err(SolverError::NonFiniteResult);
    }
    Ok(state)
}

pub fn format_state(state: &OrbitalState) -> String {
    format!(
        "{:.17E} {:.17E} {:.17E} {:.17E}",
        state.x, state.y, state.vx, state.vy
    )
}

pub fn execute_reader<R: Read>(mut reader: R) -> Result<String, SolverError> {
    let mut input = String::new();
    reader
        .read_to_string(&mut input)
        .map_err(|err| SolverError::Io(err.to_string()))?;
    let (cfg, initial) = parse_input(&input)?;
    let final_state = propagate(&cfg, initial)?;
    Ok(format_state(&final_state))
}

fn run() -> Result<(), SolverError> {
    let output = execute_reader(io::stdin().lock())?;
    println!("{output}");
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(2);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::f64::consts::PI;
    use std::io::Cursor;

    fn invariants(state: &OrbitalState, gm: f64) -> (f64, f64) {
        let speed_sq = state.vx * state.vx + state.vy * state.vy;
        let radius = state.radius_squared().sqrt();
        let energy = 0.5 * speed_sq - gm / radius;
        let angular_momentum = state.x * state.vy - state.y * state.vx;
        (energy, angular_momentum)
    }

    fn circular_scaled_error(state: &OrbitalState, radius: f64, gm: f64, time_s: f64) -> f64 {
        let speed = (gm / radius).sqrt();
        let theta = (speed / radius) * time_s;
        let exact = [
            radius * theta.cos(),
            radius * theta.sin(),
            -speed * theta.sin(),
            speed * theta.cos(),
        ];
        let actual = [state.x, state.y, state.vx, state.vy];
        let scales = [radius, radius, speed, speed];
        actual
            .iter()
            .zip(exact.iter())
            .zip(scales.iter())
            .map(|((a, b), scale)| (a - b).abs() / scale)
            .fold(0.0_f64, f64::max)
    }

    #[test]
    fn test_default_input_parses_to_standard_leo_parameters() {
        let (cfg, state) = parse_input("").expect("empty input should use defaults");
        assert_eq!(cfg, SimConfig::default());
        assert_eq!(state, OrbitalState::default());

        let (cfg_ws, state_ws) = parse_input("   \n  ").expect("whitespace input uses defaults");
        assert_eq!(cfg_ws, SimConfig::default());
        assert_eq!(state_ws, OrbitalState::default());
    }

    #[test]
    fn test_custom_input_and_fortran_exponent_parsing() {
        let line = "250 0.5D0 3.986004418d14 7.0D6 -1.0d3 10.5e0 7500.0E0\n";
        let (cfg, state) = parse_input(line).expect("valid Fortran-formatted line");
        assert_eq!(cfg.nsteps, 250);
        assert_eq!(cfg.dt, 0.5);
        assert_eq!(cfg.gm, 3.986004418e14);
        assert_eq!(
            state,
            OrbitalState {
                x: 7.0e6,
                y: -1.0e3,
                vx: 10.5,
                vy: 7500.0,
            }
        );
    }

    #[test]
    fn test_zero_step_propagation_is_exact_identity() {
        let cfg = SimConfig {
            gm: DEFAULT_GM,
            dt: 1.0,
            nsteps: 0,
        };
        let initial = OrbitalState {
            x: 7_123_456.0,
            y: -234_567.0,
            vx: 123.45,
            vy: 7_456.78,
        };
        let out = propagate(&cfg, initial).expect("0 steps should succeed");
        assert_eq!(out, initial);
    }

    #[test]
    fn test_free_drift_matches_linear_motion_exactly() {
        let cfg = SimConfig {
            gm: 0.0,
            dt: 0.25,
            nsteps: 400,
        };
        let initial = OrbitalState {
            x: 7_000_000.0,
            y: -5_000.0,
            vx: 12.5,
            vy: -3.75,
        };
        let out = propagate(&cfg, initial).expect("free drift should succeed");
        let elapsed = (cfg.nsteps as f64) * cfg.dt;
        assert!((out.x - (initial.x + elapsed * initial.vx)).abs() < 1e-9);
        assert!((out.y - (initial.y + elapsed * initial.vy)).abs() < 1e-9);
        assert_eq!(out.vx, initial.vx);
        assert_eq!(out.vy, initial.vy);
    }

    #[test]
    fn test_circular_orbit_accuracy_and_invariant_conservation() {
        let radius = DEFAULT_X;
        let speed = (DEFAULT_GM / radius).sqrt();
        let initial = OrbitalState {
            x: radius,
            y: 0.0,
            vx: 0.0,
            vy: speed,
        };
        let cfg = SimConfig {
            gm: DEFAULT_GM,
            dt: 1.0,
            nsteps: 2_000,
        };
        let final_state = propagate(&cfg, initial).expect("circular orbit propagation");
        let err = circular_scaled_error(&final_state, radius, DEFAULT_GM, 2_000.0);
        assert!(err < 1e-9, "unexpected circular error: {err:e}");

        let (e0, h0) = invariants(&initial, DEFAULT_GM);
        let (e1, h1) = invariants(&final_state, DEFAULT_GM);
        let rel_e = ((e1 - e0) / e0).abs();
        let rel_h = ((h1 - h0) / h0).abs();
        assert!(rel_e < 1e-10, "energy drift too large: {rel_e:e}");
        assert!(rel_h < 1e-10, "angular momentum drift too large: {rel_h:e}");
    }

    #[test]
    fn test_rk4_fourth_order_convergence_on_circular_orbit() {
        let radius = DEFAULT_X;
        let speed = (DEFAULT_GM / radius).sqrt();
        let initial = OrbitalState {
            x: radius,
            y: 0.0,
            vx: 0.0,
            vy: speed,
        };
        let mut errors = Vec::new();
        for dt in [40.0_f64, 20.0_f64, 10.0_f64] {
            let nsteps = (4000.0 / dt) as usize;
            let cfg = SimConfig {
                gm: DEFAULT_GM,
                dt,
                nsteps,
            };
            let state = propagate(&cfg, initial).expect("convergence run");
            errors.push(circular_scaled_error(&state, radius, DEFAULT_GM, 4000.0));
        }
        let ratio_1 = errors[0] / errors[1];
        let ratio_2 = errors[1] / errors[2];
        assert!(
            (8.0..32.0).contains(&ratio_1) && (8.0..32.0).contains(&ratio_2),
            "expected ~16x RK4 error reduction, got ratios {ratio_1:.2}, {ratio_2:.2}"
        );
    }

    #[test]
    fn test_off_axis_eccentric_and_retrograde_orbits_conserve_invariants() {
        let angle = PI / 3.0;
        let radius = 9.5e6;
        let speed = (DEFAULT_GM / radius).sqrt() * 0.9;
        let initial = OrbitalState {
            x: radius * angle.cos(),
            y: radius * angle.sin(),
            vx: speed * angle.sin(),
            vy: -speed * angle.cos(),
        };
        let cfg = SimConfig {
            gm: DEFAULT_GM,
            dt: 1.0,
            nsteps: 1_000,
        };
        let final_state = propagate(&cfg, initial).expect("retrograde eccentric orbit");
        let (e0, h0) = invariants(&initial, DEFAULT_GM);
        let (e1, h1) = invariants(&final_state, DEFAULT_GM);
        assert!(((e1 - e0) / e0).abs() < 1e-9);
        assert!(((h1 - h0) / h0).abs() < 1e-9);
    }

    #[test]
    fn test_rejects_malformed_lines_and_tokens() {
        assert_eq!(
            parse_input("1 1 1 1 0 0 1\n1 1 1 1 0 0 1"),
            Err(SolverError::MultipleInputLines)
        );
        assert_eq!(
            parse_input("1 2 3"),
            Err(SolverError::WrongFieldCount(3))
        );
        assert_eq!(
            parse_input("1 1 1 1 0 0 1 extra"),
            Err(SolverError::WrongFieldCount(8))
        );
        assert_eq!(
            parse_input("-1 1 1 1 0 0 1"),
            Err(SolverError::InvalidSteps("-1".into()))
        );
        assert_eq!(
            parse_input("abc 1 1 1 0 0 1"),
            Err(SolverError::InvalidSteps("abc".into()))
        );
        assert_eq!(
            parse_input("1 1 bad_float 1 0 0 1"),
            Err(SolverError::InvalidNumber("bad_float".into()))
        );
    }

    #[test]
    fn test_rejects_out_of_bounds_and_non_finite_parameters() {
        let invalid_cases = [
            "1000001 1 1 1 0 0 1",
            "1 0 1 1 0 0 1",
            "1 -0.5 1 1 0 0 1",
            "1 61 1 1 0 0 1",
            "1 1 -1 1 0 0 1",
            "1 1 1.1e20 1 0 0 1",
            "1 1 1 0 0 0 1",
            "1 1 NaN 1 0 0 1",
            "1 1 1 Infinity 0 0 1",
            "1 1 1 -inf 0 0 1",
            "1 NaN 1 1 0 0 1",
        ];
        for payload in invalid_cases {
            assert!(
                matches!(parse_input(payload), Err(SolverError::InvalidParameters(_))),
                "payload should fail parameter validation: {payload}"
            );
        }
    }

    #[test]
    fn test_rejects_mid_step_singularity_and_radius_overflow() {
        let (cfg_singular, state_singular) =
            parse_input("1 1 0 0.5 0 -1 0").expect("initial state is valid before step");
        assert_eq!(
            propagate(&cfg_singular, state_singular),
            Err(SolverError::SingularRadius)
        );

        let (cfg_overflow, state_overflow) =
            parse_input("1 1 1 1e300 1e300 0 0").expect("parses finite components");
        assert_eq!(
            propagate(&cfg_overflow, state_overflow),
            Err(SolverError::SingularRadius)
        );
    }

    #[test]
    fn test_execute_reader_and_error_formatting() {
        let cursor = Cursor::new("0 1 0 7000000 12 2 -3\n");
        let output = execute_reader(cursor).expect("valid zero-step stream");
        assert_eq!(
            output,
            "7.00000000000000000E6 1.20000000000000000E1 2.00000000000000000E0 -3.00000000000000000E0"
        );

        let errors = [
            SolverError::Io("broken pipe".into()),
            SolverError::MultipleInputLines,
            SolverError::WrongFieldCount(2),
            SolverError::InvalidSteps("-5".into()),
            SolverError::InvalidNumber("nan_str".into()),
            SolverError::InvalidParameters("dt out of bounds"),
            SolverError::SingularRadius,
            SolverError::NonFiniteResult,
        ];
        for err in errors {
            assert!(!err.to_string().is_empty());
            assert!(err.source().is_none());
        }
    }
}
