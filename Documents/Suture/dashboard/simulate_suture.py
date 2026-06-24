"""
Generate simulated suture force profiles from recorded session data.

Usage:
  python dashboard/simulate_suture.py

Outputs CSV data and PNG plots to dashboard/data/simulations/
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

THRESHOLD_LOW = 100
THRESHOLD_HIGH = 200
PRESSURE_MAX = 375
BASELINE_DURATION_S = 5
SAMPLE_HZ = 12

DATA_DIR = Path(__file__).parent / "data" / "sutures"
OUT_DIR = Path(__file__).parent / "data" / "simulations"


@dataclass
class RecordedProfile:
    rest_mean: float
    rest_std: float
    pull_mean: float
    pull_std: float
    sample_dt: float


@dataclass
class SutureScenario:
    name: str
    slug: str
    description: str
    knot_peak: float
    final_peak: float
    final_label: str


@dataclass
class PhaseMarker:
    name: str
    time_s: float
    force: float
    color: str


@dataclass
class SimulatedSuture:
    scenario: SutureScenario
    times: np.ndarray
    pressure: np.ndarray
    phases: list[tuple[float, float, str]] = field(default_factory=list)
    markers: list[PhaseMarker] = field(default_factory=list)


def load_recorded_profiles() -> RecordedProfile:
    pressures: list[int] = []
    dts: list[float] = []
    prev_t: float | None = None

    for csv_path in sorted(DATA_DIR.glob("*.csv")):
        with csv_path.open(encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)

        header_idx = next(
            (i for i, row in enumerate(rows) if row and row[0] == "elapsed_s"),
            None,
        )
        if header_idx is None:
            continue

        for row in rows[header_idx + 1 :]:
            if len(row) < 3:
                continue
            try:
                t = float(row[0])
                p = int(float(row[2] if "pressure_live" in rows[header_idx] else row[1]))
            except ValueError:
                continue
            pressures.append(p)
            if prev_t is not None:
                dt = t - prev_t
                if 0 < dt < 2:
                    dts.append(dt)
            prev_t = t

    if not pressures:
        return RecordedProfile(
            rest_mean=8.0, rest_std=12.0, pull_mean=285.0, pull_std=45.0, sample_dt=0.08
        )

    arr = np.array(pressures, dtype=float)
    rest = arr[arr <= 40]
    pull = arr[arr >= 180]

    return RecordedProfile(
        rest_mean=float(rest.mean()) if len(rest) else 8.0,
        rest_std=float(rest.std()) if len(rest) else 12.0,
        pull_mean=float(pull.mean()) if len(pull) else 285.0,
        pull_std=float(pull.std()) if len(pull) else 45.0,
        sample_dt=float(np.median(dts)) if dts else 1.0 / SAMPLE_HZ,
    )


def _bell(times: np.ndarray, center: float, width: float, peak: float, baseline: float) -> np.ndarray:
    sigma = max(width / 2.35, 0.15)
    envelope = np.exp(-0.5 * ((times - center) / sigma) ** 2)
    return baseline + (peak - baseline) * envelope


def simulate_suture(scenario: SutureScenario, profile: RecordedProfile) -> SimulatedSuture:
    duration = 38.0
    n = int(duration * SAMPLE_HZ) + 1
    times = np.linspace(0, duration, n)
    pressure = np.zeros(n, dtype=float)

    phases = [
        (0.0, BASELINE_DURATION_S, "baseline"),
        (BASELINE_DURATION_S, 9.0, "positioning"),
        (9.0, 17.5, "surgeon_knot"),
        (17.5, 21.0, "settle"),
        (21.0, 28.0, "final_pull"),
        (28.0, duration, "release"),
    ]

    # Baseline rest (0–20)
    base_mask = times <= BASELINE_DURATION_S
    pressure[base_mask] = np.clip(
        np.random.normal(10, 3, base_mask.sum()), 0, 20
    )

    # Positioning
    pos_mask = (times > BASELINE_DURATION_S) & (times < 9.0)
    pressure[pos_mask] = np.clip(
        28 + 18 * np.sin((times[pos_mask] - 5.5) * 1.1)
        + np.random.normal(0, profile.rest_std * 0.3, pos_mask.sum()),
        0,
        65,
    )

    # Surgeon's knot — two throws + seating peak
    knot_mask = (times >= 9.0) & (times <= 17.5)
    knot_t = times[knot_mask]
    knot_signal = np.full(knot_t.shape, 28.0)
    knot_signal = np.maximum(knot_signal, _bell(knot_t, 10.8, 1.1, scenario.knot_peak * 0.55, 28))
    knot_signal = np.maximum(knot_signal, _bell(knot_t, 12.8, 1.2, scenario.knot_peak * 0.78, 28))
    knot_peak_t = 15.2
    knot_signal = np.maximum(knot_signal, _bell(knot_t, knot_peak_t, 1.5, scenario.knot_peak, 28))
    knot_signal += np.random.normal(0, profile.rest_std * 0.25, knot_t.shape)
    pressure[knot_mask] = np.clip(knot_signal, 0, PRESSURE_MAX)

    # Brief settle
    settle_mask = (times > 17.5) & (times < 21.0)
    pressure[settle_mask] = np.clip(
        32 - (times[settle_mask] - 17.5) * 6
        + np.random.normal(0, profile.rest_std * 0.2, settle_mask.sum()),
        0,
        50,
    )

    # Final pull on loose end
    final_start = 21.8
    final_peak_t = 23.6
    final_mask = (times >= 21.0) & (times <= 28.0)
    final_t = times[final_mask]
    final_signal = _bell(final_t, final_peak_t, 2.0, scenario.final_peak, 22)
    final_signal += np.random.normal(0, profile.pull_std * 0.05, final_t.shape)
    pressure[final_mask] = np.clip(final_signal, 0, PRESSURE_MAX)

    # Release
    release_mask = times >= 28.0
    pressure[release_mask] = np.clip(
        18 * np.exp(-(times[release_mask] - 28.0) / 2.2)
        + np.random.normal(0, profile.rest_std * 0.25, release_mask.sum()),
        0,
        35,
    )

    pressure = np.clip(pressure, 0, PRESSURE_MAX)

    knot_idx = int(np.argmin(np.abs(times - knot_peak_t)))
    final_idx = int(np.argmin(np.abs(times - final_peak_t)))

    final_force = float(pressure[final_idx])
    markers = [
        PhaseMarker("Suture start", 0.0, float(pressure[0]), "#6366f1"),
        PhaseMarker("Surgeon's knot", float(times[knot_idx]), float(pressure[knot_idx]), "#f59e0b"),
        PhaseMarker(
            f"Final tie ({scenario.final_label})",
            float(times[final_idx]),
            final_force,
            "#22c55e" if THRESHOLD_LOW <= final_force <= THRESHOLD_HIGH else "#ef4444",
        ),
    ]

    return SimulatedSuture(
        scenario=scenario,
        times=times,
        pressure=pressure,
        phases=phases,
        markers=markers,
    )


def zone_for(pressure: float) -> str:
    if pressure < THRESHOLD_LOW:
        return "too_low"
    if pressure <= THRESHOLD_HIGH:
        return "good"
    return "too_high"


def save_csv(sim: SimulatedSuture, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Simulated suture session"])
        writer.writerow(["Scenario", sim.scenario.name])
        writer.writerow(["Description", sim.scenario.description])
        writer.writerow(["Knot peak target", sim.scenario.knot_peak])
        writer.writerow(["Final pull peak target", sim.scenario.final_peak])
        writer.writerow(["Threshold low", THRESHOLD_LOW])
        writer.writerow(["Threshold high", THRESHOLD_HIGH])
        writer.writerow([])
        writer.writerow(["elapsed_s", "pressure", "phase", "zone"])
        for t, p in zip(sim.times, sim.pressure):
            phase = next((label for a, b, label in sim.phases if a <= t <= b), "unknown")
            writer.writerow([f"{t:.3f}", int(round(p)), phase, zone_for(p)])


def plot_single(sim: SimulatedSuture, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(11, 5.5))

    phase_colors = {
        "baseline": "#1e293b",
        "positioning": "#334155",
        "surgeon_knot": "#422006",
        "settle": "#1e293b",
        "final_pull": "#14532d",
        "release": "#1e293b",
    }
    phase_labels = {
        "baseline": "Baseline (rest)",
        "positioning": "Positioning",
        "surgeon_knot": "Surgeon's knot",
        "settle": "Settle",
        "final_pull": "Final pull",
        "release": "Release",
    }

    for start, end, label in sim.phases:
        ax.axvspan(start, end, color=phase_colors.get(label, "#1e293b"), alpha=0.18)

    ax.plot(sim.times, sim.pressure, color="#818cf8", linewidth=2.2, label="Pressure")
    ax.axhline(THRESHOLD_LOW, color="#3b82f6", linestyle="--", linewidth=1.5, label=f"Low ({THRESHOLD_LOW})")
    ax.axhline(THRESHOLD_HIGH, color="#ef4444", linestyle="--", linewidth=1.5, label=f"High ({THRESHOLD_HIGH})")
    ax.axhspan(THRESHOLD_LOW, THRESHOLD_HIGH, color="#22c55e", alpha=0.08)

    for marker in sim.markers:
        ax.scatter([marker.time_s], [marker.force], color=marker.color, s=90, zorder=5)
        ax.annotate(
            f"{marker.name}\n{marker.force:.0f}",
            (marker.time_s, marker.force),
            textcoords="offset points",
            xytext=(8, 12),
            fontsize=9,
            color=marker.color,
            arrowprops=dict(arrowstyle="->", color=marker.color, lw=1),
        )

    ax.set_title(sim.scenario.name, fontsize=14, fontweight="bold", color="white")
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Pressure (0–375)")
    ax.set_ylim(0, PRESSURE_MAX + 10)
    ax.set_xlim(0, sim.times[-1])
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper right", fontsize=8)

    fig.patch.set_facecolor("#0f1419")
    ax.set_facecolor("#1a2332")
    ax.tick_params(colors="#cbd5e1")
    ax.xaxis.label.set_color("#cbd5e1")
    ax.yaxis.label.set_color("#cbd5e1")
    ax.title.set_color("white")
    for spine in ax.spines.values():
        spine.set_color("#334155")

    fig.text(
        0.5,
        0.01,
        sim.scenario.description,
        ha="center",
        fontsize=9,
        color="#94a3b8",
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    fig.savefig(path, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)


def plot_comparison(sims: list[SimulatedSuture], path: Path) -> None:
    fig, axes = plt.subplots(len(sims), 1, figsize=(11, 3.2 * len(sims)), sharex=True)
    if len(sims) == 1:
        axes = [axes]

    for ax, sim in zip(axes, sims):
        ax.plot(sim.times, sim.pressure, color="#818cf8", linewidth=1.8)
        ax.axhline(THRESHOLD_LOW, color="#3b82f6", linestyle="--", linewidth=1)
        ax.axhline(THRESHOLD_HIGH, color="#ef4444", linestyle="--", linewidth=1)
        ax.axhspan(THRESHOLD_LOW, THRESHOLD_HIGH, color="#22c55e", alpha=0.08)

        for marker in sim.markers:
            ax.scatter([marker.time_s], [marker.force], color=marker.color, s=50, zorder=5)

        final = sim.markers[-1]
        ax.set_ylabel("Pressure")
        ax.set_title(f"{sim.scenario.name} — final pull: {final.force:.0f}", fontsize=11, color="white")
        ax.set_ylim(0, PRESSURE_MAX + 10)
        ax.grid(True, alpha=0.2)
        ax.set_facecolor("#1a2332")
        ax.tick_params(colors="#cbd5e1")

    axes[-1].set_xlabel("Time (s)")
    fig.patch.set_facecolor("#0f1419")
    fig.suptitle("Suture force scenarios — comparison", fontsize=14, fontweight="bold", color="white")
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)


def main() -> None:
    np.random.seed(42)
    profile = load_recorded_profiles()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    scenarios = [
        SutureScenario(
            name="Correct technique",
            slug="correct",
            description="Surgeon's knot and final pull both in target range (100–200).",
            knot_peak=155,
            final_peak=165,
            final_label="Good",
        ),
        SutureScenario(
            name="Too little force",
            slug="too_low",
            description="Final pull is too weak — knot may not hold.",
            knot_peak=140,
            final_peak=68,
            final_label="Too Low",
        ),
        SutureScenario(
            name="Too much force",
            slug="too_high",
            description="Final pull exceeds safe range — risk of tissue damage.",
            knot_peak=160,
            final_peak=318,
            final_label="Too High",
        ),
        SutureScenario(
            name="Good knot, weak final pull",
            slug="good_knot_weak_final",
            description="Knot tied well but final pull does not seat the suture.",
            knot_peak=175,
            final_peak=82,
            final_label="Too Low",
        ),
        SutureScenario(
            name="Good knot, excessive final pull",
            slug="good_knot_high_final",
            description="Knot is fine but surgeon over-pulls on the loose end.",
            knot_peak=168,
            final_peak=342,
            final_label="Too High",
        ),
    ]

    simulations: list[SimulatedSuture] = []
    summary = []

    for scenario in scenarios:
        sim = simulate_suture(scenario, profile)
        simulations.append(sim)

        csv_path = OUT_DIR / f"{scenario.slug}.csv"
        plot_path = OUT_DIR / f"{scenario.slug}.png"
        save_csv(sim, csv_path)
        plot_single(sim, plot_path)

        summary.append(
            {
                "scenario": scenario.name,
                "slug": scenario.slug,
                "knot_force": round(sim.markers[1].force),
                "final_force": round(sim.markers[2].force),
                "final_zone": zone_for(sim.markers[2].force),
                "csv": str(csv_path.relative_to(OUT_DIR.parent.parent)),
                "plot": str(plot_path.relative_to(OUT_DIR.parent.parent)),
            }
        )

    comparison_path = OUT_DIR / "all_scenarios_comparison.png"
    plot_comparison(simulations, comparison_path)

    meta_path = OUT_DIR / "simulation_summary.json"
    meta_path.write_text(
        json.dumps(
            {
                "source_recordings": [p.name for p in DATA_DIR.glob("*.csv")],
                "recorded_profile": {
                    "rest_mean": round(profile.rest_mean, 1),
                    "rest_std": round(profile.rest_std, 1),
                    "pull_mean": round(profile.pull_mean, 1),
                    "pull_std": round(profile.pull_std, 1),
                    "sample_dt": round(profile.sample_dt, 3),
                },
                "scenarios": summary,
                "comparison_plot": str(comparison_path.relative_to(OUT_DIR.parent.parent)),
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"Recorded profile: rest={profile.rest_mean:.1f}±{profile.rest_std:.1f}, pull={profile.pull_mean:.1f}±{profile.pull_std:.1f}")
    print(f"Generated {len(simulations)} scenarios in {OUT_DIR}")
    for item in summary:
        print(
            f"  - {item['scenario']}: knot={item['knot_force']}, final={item['final_force']} ({item['final_zone']})"
        )
    print(f"Comparison plot: {comparison_path}")


if __name__ == "__main__":
    main()
