"""Shielding glass domain: constants, pure rules, validators, and specs.

Split from ``shielding_glass`` so the declarative half reads separately
from the service and CLI layer; ``shielding_glass`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

PANEL_ZONES = ("home_bench", "away_bench", "penalty_box", "goal_end", "side", "corner")
MIN_MATCH_THICKNESS_MM = 12
MAX_MONITORED_CRACK_MM = 150
REPLACEMENT_CENTS_PER_M2 = 18_500
SCRATCH_LIMIT = 40


def crack_verdict(crack_mm: int, reaches_edge: bool) -> str:
    """Verdict for one crack: sound, monitored, or out of service."""
    if crack_mm < 0:
        raise ValidationError("crack_mm cannot be negative")
    if crack_mm == 0 and not reaches_edge:
        return "sound"
    if reaches_edge or crack_mm > MAX_MONITORED_CRACK_MM:
        return "replace"
    return "monitor"


def replacement_cost_cents(area_tenths_m2: int) -> int:
    """Exact replacement cents for a panel area in tenths of m²."""
    if area_tenths_m2 <= 0:
        raise ValidationError("area_tenths_m2 must be positive")
    return area_tenths_m2 * REPLACEMENT_CENTS_PER_M2 // 10


def match_rated(thickness_mm: int) -> bool:
    """True when a panel is thick enough to face a match crowd."""
    return thickness_mm >= MIN_MATCH_THICKNESS_MM


PANEL_SPEC = spec(
    "shielding_panels",
    code=text(max_length=20),
    zone=text(choices=PANEL_ZONES),
    thickness_mm=count(minimum=6, maximum=25),
    area_tenths_m2=count(minimum=1, maximum=1_000),
    installed_at=stamp(),
    status=status("in_service", ("in_service", "monitored", "out_of_service", "replaced")),
    unique=("code",),
    transitions={
        "in_service": ("monitored", "out_of_service", "replaced"),
        "monitored": ("in_service", "out_of_service", "replaced"),
        "out_of_service": ("replaced",),
    },
)

INSPECTION_SPEC = recorded_spec(
    "shielding_inspections",
    panel_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(max_length=80),
    crack_mm=count(maximum=5_000),
    reaches_edge=flag(),
    scratch_count=count(maximum=10_000),
    verdict=text(choices=("sound", "monitor", "replace")),
    recheck_at=stamp(required=False),
)

REPLACEMENT_SPEC = spec(
    "shielding_replacements",
    panel_id=ref(),
    ordered_at=stamp(),
    supplier=text(max_length=80),
    quoted_cents=money(),
    fitted_at=stamp(required=False),
    status=status("ordered", ("ordered", "fitted", "cancelled")),
    transitions={"ordered": ("fitted", "cancelled")},
)

CLEANING_SPEC = recorded_spec(
    "shielding_cleanings",
    panel_id=ref(),
    cleaned_at=stamp(),
    operator_name=text(max_length=80),
    method=text(choices=("water", "acrylic_polish", "anti_fog")),
    minutes=count(minimum=1, maximum=600),
)

SPECS = specs_of(PANEL_SPEC, INSPECTION_SPEC, REPLACEMENT_SPEC, CLEANING_SPEC)
