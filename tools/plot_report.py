"""Optional publication figure. Requires Matplotlib; never invents measurements."""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.patches import Circle
from matplotlib.ticker import NullFormatter

logger = logging.getLogger(__name__)

PLOT_SERIES: tuple[tuple[str, str, str, str], ...] = (
    ("fortran", "#253d58", "-", "Fortran"),
    ("rust", "#ca713b", "--", "Rust"),
    ("cpp", "#287d67", ":", "C++20"),
)


def load_verified_report(report_path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Failed to read verification report %s: %s", report_path, exc)
        raise ValueError(f"Invalid verification report file: {report_path}") from exc

    if not isinstance(raw, dict) or raw.get("status") != "pass":
        raise ValueError("A successful measured verification report is required")

    for required in ("scenarios", "trajectory", "physics", "supplied_bug"):
        if required not in raw or not raw[required]:
            raise ValueError(f"Verification report missing required section: {required}")
    return raw


def format_summary_lines(report: Mapping[str, Any]) -> list[str]:
    scenarios = report["scenarios"]
    trajectory = report["trajectory"]
    physical = report["physics"]["fortran"]
    bug = report["supplied_bug"]
    max_error = max(max(row["scaled_error"].values()) for row in scenarios)
    buggy_xy = bug["buggy_1000_steps"][:2]
    corrected_xy = bug["corrected_1000_steps"][:2]
    position_error = math.hypot(buggy_xy[0] - corrected_xy[0], buggy_xy[1] - corrected_xy[1]) / 1000.0
    ratios = physical["convergence_ratios"]
    return [
        f"{report['scenario_count']} scenarios + {len(trajectory)} trajectory checkpoints",
        f"Measured port discrepancy: {max_error:.2e} (gate: < 1e-12)",
        "Threshold uses max(1, abs(reference)) scaling.",
        f"Circular-orbit error at dt=1 s: {physical['circular_scaled_error']:.2e}",
        f"Convergence ratios: {ratios[0]:.2f}, {ratios[1]:.2f}",
        f"Supplied integer-stage bug: {position_error:.1f} km discrepancy at 1,000 s",
        "Original faulty result rejected by the referee.",
        "Synthetic educational model. No flight validation.",
    ]


def _plot_trajectories(ax: Axes, trajectory: Sequence[Mapping[str, Any]]) -> None:
    for language, color, style, label in PLOT_SERIES:
        xy = [row["states"][language][:2] for row in trajectory]
        ax.plot(
            [p[0] / 1e6 for p in xy],
            [p[1] / 1e6 for p in xy],
            style,
            color=color,
            linewidth=2,
            label=label,
        )
    ax.add_patch(Circle((0, 0), 6.371, facecolor="#dde5e9", edgecolor="#b0bfc7"))
    ax.text(0, 0, "Earth radius\nfor scale only", ha="center", va="center", color="#516171")
    ax.scatter([6.778137], [0], s=25, color="#1d2228", zorder=5)
    ax.set(
        aspect="equal",
        xlabel="x (1,000 km)",
        ylabel="y (1,000 km)",
        title="10,000 steps, three measured trajectories",
    )
    ax.legend(loc="lower left", frameon=False)
    ax.grid(alpha=0.12)


def _plot_convergence(ax: Axes, physical: Mapping[str, Any]) -> None:
    ax.loglog(
        [40, 20, 10],
        physical["convergence_errors_dt_40_20_10"],
        "o-",
        color="#253d58",
        linewidth=2,
    )
    ax.set(
        xlabel="Timestep (seconds)",
        ylabel="Scaled error vs analytic orbit",
        title="Independent circular-orbit check",
    )
    ax.set_xticks([10, 20, 40], labels=["10", "20", "40"])
    ax.xaxis.set_minor_formatter(NullFormatter())
    ax.grid(alpha=0.15)


def render_report_figure(report: Mapping[str, Any], output: Path) -> tuple[Path, Path]:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "svg.fonttype": "none",
        }
    )
    fig = plt.figure(figsize=(13.5, 7), facecolor="#f5f5f2", layout="constrained")
    try:
        grid = fig.add_gridspec(2, 2, width_ratios=(1.15, 1))
        orbit = fig.add_subplot(grid[:, 0], facecolor="#f5f5f2")
        _plot_trajectories(orbit, report["trajectory"])

        convergence = fig.add_subplot(grid[0, 1], facecolor="#f5f5f2")
        _plot_convergence(convergence, report["physics"]["fortran"])

        notes = fig.add_subplot(grid[1, 1], facecolor="#f5f5f2")
        notes.axis("off")
        lines = format_summary_lines(report)
        notes.text(0.0, 0.98, "\n\n".join(lines), va="top", fontsize=10, color="#25313e")
        fig.suptitle(
            "LEGACY ORBITAL PORT  /  FORTRAN · RUST · C++20",
            fontsize=18,
            fontweight="bold",
            color="#25313e",
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output, dpi=160, facecolor=fig.get_facecolor())
        svg = output.with_suffix(".svg")
        fig.savefig(svg, facecolor=fig.get_facecolor(), metadata={"Date": None})
    finally:
        plt.close(fig)

    normalized_svg = "\n".join(line.rstrip() for line in svg.read_text(encoding="utf-8").splitlines()) + "\n"
    svg.write_text(normalized_svg, encoding="utf-8")
    return output, svg


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, default=Path("docs/verification.png"))
    args = parser.parse_args(argv)
    report = load_verified_report(args.report)
    render_report_figure(report, args.output)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
