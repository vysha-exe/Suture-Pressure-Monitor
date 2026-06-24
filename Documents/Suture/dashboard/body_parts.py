"""
Tissue-specific approximate suture tie forces (Newtons) for dashboard calibration.

Values are literature-informed estimates for training feedback, not patient-specific
clinical prescriptions. Sources include general surgical knot-tying force studies
(e.g. knot security vs. tissue trauma tradeoffs) and typical tissue handling guides.

Calibration maps Newtons → pressure units (0–375) using a fixed scale anchored so
general skin (1.0–2.0 N) maps to pressure 100–200 on the current sensor setup.
"""

from __future__ import annotations

from dataclasses import dataclass

PRESSURE_MAX = 375
BASELINE_DURATION_S = 5

# 100 pressure units ≈ 1.0 N (anchored to general skin closure at 100–200)
PRESSURE_UNITS_PER_NEWTON = 100.0

DEFAULT_BODY_PART_ID = "skin_general"


@dataclass(frozen=True)
class BodyPart:
    id: str
    name: str
    n_min: float  # minimum recommended tie force (N)
    n_max: float  # maximum recommended tie force (N)
    n_optimal: float  # target mid-range (N)
    notes: str


BODY_PARTS: tuple[BodyPart, ...] = (
    BodyPart(
        id="vascular",
        name="Blood vessels (microvascular)",
        n_min=0.15,
        n_max=0.6,
        n_optimal=0.35,
        notes="Very low tension; excess force risks lumen compromise.",
    ),
    BodyPart(
        id="face_periorbital",
        name="Face / periorbital skin",
        n_min=0.3,
        n_max=0.9,
        n_optimal=0.55,
        notes="Delicate skin; cosmetic areas need minimal tie force.",
    ),
    BodyPart(
        id="oral_mucosa",
        name="Oral mucosa",
        n_min=0.5,
        n_max=1.5,
        n_optimal=0.9,
        notes="Moist mucosa; secure but avoid tearing friable tissue.",
    ),
    BodyPart(
        id="intestine_gi",
        name="Intestine / GI tract",
        n_min=0.4,
        n_max=1.2,
        n_optimal=0.75,
        notes="Soft hollow viscus; low tension to avoid cheese-wiring.",
    ),
    BodyPart(
        id="skin_general",
        name="Skin (general / trunk / limbs)",
        n_min=1.0,
        n_max=2.0,
        n_optimal=1.5,
        notes="Default reference; moderate apposition without strangulation.",
    ),
    BodyPart(
        id="scalp",
        name="Scalp",
        n_min=1.2,
        n_max=2.5,
        n_optimal=1.8,
        notes="Thicker skin; slightly higher force than general skin.",
    ),
    BodyPart(
        id="joint_capsule",
        name="Joint capsule / synovial tissue",
        n_min=1.5,
        n_max=3.0,
        n_optimal=2.0,
        notes="Firm but not overtight; avoids stiffness from overtension.",
    ),
    BodyPart(
        id="fascia",
        name="Fascia / aponeurosis",
        n_min=2.0,
        n_max=4.5,
        n_optimal=3.0,
        notes="Dense tissue; higher force for secure closure.",
    ),
    BodyPart(
        id="tendon",
        name="Tendon / ligament",
        n_min=2.5,
        n_max=5.5,
        n_optimal=3.5,
        notes="High-strength repair; still avoid excessive crush injury.",
    ),
)

_BODY_PART_BY_ID = {p.id: p for p in BODY_PARTS}


def get_body_part(part_id: str) -> BodyPart:
    if part_id not in _BODY_PART_BY_ID:
        raise KeyError(f"Unknown body part: {part_id}")
    return _BODY_PART_BY_ID[part_id]


def newtons_to_pressure(newtons: float) -> int:
    return int(round(newtons * PRESSURE_UNITS_PER_NEWTON))


def pressure_to_newtons(pressure: float) -> float:
    return round(pressure / PRESSURE_UNITS_PER_NEWTON, 2)


def thresholds_for_body_part(part: BodyPart) -> tuple[int, int]:
    low = newtons_to_pressure(part.n_min)
    high = newtons_to_pressure(part.n_max)
    low = max(0, min(low, PRESSURE_MAX - 10))
    high = max(low + 10, min(high, PRESSURE_MAX))
    return low, high


def baseline_max_for_thresholds(threshold_low: int, threshold_high: int) -> int:
    """Scale baseline rest cap (~10% of good band) for the selected tissue."""
    span = threshold_high - threshold_low
    return max(5, min(25, int(span * 0.1)))


def classify_pressure(
    pressure: int, threshold_low: int, threshold_high: int
) -> str:
    if pressure < threshold_low:
        return "low"
    if pressure <= threshold_high:
        return "good"
    return "high"


def body_part_payload(part: BodyPart) -> dict:
    t_low, t_high = thresholds_for_body_part(part)
    return {
        "id": part.id,
        "name": part.name,
        "n_min": part.n_min,
        "n_max": part.n_max,
        "n_optimal": part.n_optimal,
        "notes": part.notes,
        "threshold_low": t_low,
        "threshold_high": t_high,
        "baseline_max_pressure": baseline_max_for_thresholds(t_low, t_high),
        "pressure_units_per_newton": PRESSURE_UNITS_PER_NEWTON,
    }


def all_body_parts_payload() -> list[dict]:
    return [body_part_payload(p) for p in BODY_PARTS]
