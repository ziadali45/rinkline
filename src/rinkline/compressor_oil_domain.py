"""Domain layer for compressor oil: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

OIL_GRADES = ("iso_vg_46", "iso_vg_68", "iso_vg_100", "poe_32")
NOMINAL_VISCOSITY_TENTHS_CST = {
    "iso_vg_46": 460,
    "iso_vg_68": 680,
    "iso_vg_100": 1000,
    "poe_32": 320,
}
VISCOSITY_TOLERANCE_BPS = 1000
ACID_WATCH_TENTHS = 5
ACID_CHANGE_TENTHS = 10
WATER_WATCH_PPM = 100
WATER_CHANGE_PPM = 200


def viscosity_deviation_bps(grade: str, viscosity_tenths_cst: int) -> int:
    """Distance from the grade's nominal viscosity, in basis points."""
    if grade not in NOMINAL_VISCOSITY_TENTHS_CST:
        raise ValidationError(f"grade must be one of {', '.join(OIL_GRADES)}")
    nominal = NOMINAL_VISCOSITY_TENTHS_CST[grade]
    return abs(viscosity_tenths_cst - nominal) * 10_000 // nominal


def sample_verdict(grade: str, viscosity_tenths_cst: int, acid_tenths: int, water_ppm: int) -> str:
    """Pass, watch, or change, from the three stated numbers."""
    if min(viscosity_tenths_cst, acid_tenths, water_ppm) < 0:
        raise ValidationError("sample numbers cannot be negative")
    if acid_tenths >= ACID_CHANGE_TENTHS or water_ppm >= WATER_CHANGE_PPM:
        return "change"
    if (
        viscosity_deviation_bps(grade, viscosity_tenths_cst) > VISCOSITY_TOLERANCE_BPS
        or acid_tenths >= ACID_WATCH_TENTHS
        or water_ppm >= WATER_WATCH_PPM
    ):
        return "watch"
    return "pass"


STOCK_SPEC = spec(
    "oil_stocks",
    code=text(max_length=20),
    grade=text(choices=OIL_GRADES),
    stock_ml=count(maximum=10_000_000, default=0),
    status=status("in_use", ("in_use", "quarantined", "retired")),
    unique=("code",),
    transitions={
        "in_use": ("quarantined", "retired"),
        "quarantined": ("in_use", "retired"),
    },
)

SAMPLE_SPEC = recorded_spec(
    "oil_samples",
    compressor_code=text(max_length=20),
    grade=text(choices=OIL_GRADES),
    sampled_at=stamp(),
    viscosity_tenths_cst=count(minimum=50, maximum=3000),
    acid_tenths=count(maximum=100),
    water_ppm=count(maximum=10_000),
    verdict=text(choices=("pass", "watch", "change"), default="pass"),
    operator_name=text(max_length=80),
)

TOPUP_SPEC = recorded_spec(
    "oil_topups",
    stock_id=ref(),
    compressor_code=text(max_length=20),
    topped_at=stamp(),
    millilitres=count(minimum=1, maximum=1_000_000),
    operator_name=text(max_length=80),
)

DELIVERY_SPEC = recorded_spec(
    "oil_deliveries",
    stock_id=ref(),
    delivered_at=stamp(),
    millilitres=count(minimum=1, maximum=10_000_000),
    cost_cents=money(),
)

CHANGE_SPEC = recorded_spec(
    "oil_changes",
    stock_id=ref(),
    compressor_code=text(max_length=20),
    changed_at=stamp(),
    drained_ml=count(maximum=10_000_000),
    filled_ml=count(minimum=1, maximum=10_000_000),
    disposal_cost_cents=money(),
    contractor_name=text(max_length=80),
)

SPECS = specs_of(STOCK_SPEC, SAMPLE_SPEC, TOPUP_SPEC, DELIVERY_SPEC, CHANGE_SPEC)
