"""Scoring for the blacksmith forge: exact arithmetic.

Temper colours, quench verdicts, steel cost, grind loss,
hearth fees, and carbon windows, with the catalogue
constants they price from, split from
``blacksmith_forge_domain`` apart from validators and specs."""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError

HEARTH_KINDS = ("coal", "gas", "induction")


FORGE_SKILLS = ("beginner", "intermediate", "advanced")


STEEL_GRADES = ("mild", "spring", "tool", "stainless", "damascus")


TOOL_KINDS = ("hammer", "tongs", "anvil", "hardy", "swage")


QUENCH_MEDIA = ("oil", "water", "brine", "air")


# Hearth time per hour in cents by skill; a beginner prices in
# the smith watching the colour of every heat.
HOURLY_CENTS = {"beginner": 2_100, "intermediate": 1_650, "advanced": 1_350}


# Fuel surcharge per booking hour by hearth kind in cents; coal
# is cheap to buy and dear in the tending it demands.
FUEL_CENTS_PER_HOUR = {"coal": 300, "gas": 450, "induction": 240}


# Carbon content in basis points by grade: mild steel barely
# hardens, tool steel hardens hard and cracks if hurried.
CARBON_BP = {"mild": 20, "spring": 60, "tool": 95, "stainless": 45, "damascus": 75}


# Quench temperature window in degrees by grade; below the
# window the steel stays soft, above it the grain coarsens.
QUENCH_WINDOW_C = {
    "mild": (850, 920),
    "spring": (820, 880),
    "tool": (790, 850),
    "stainless": (1_000, 1_060),
    "damascus": (800, 860),
}


# Expected hardness after a sound quench, tenths of HRC, and
# the medium each grade tolerates without cracking.
EXPECTED_HRC_X10 = {"mild": 250, "spring": 520, "tool": 620, "stainless": 560, "damascus": 580}


SAFE_MEDIA = {
    "mild": ("oil", "water", "brine", "air"),
    "spring": ("oil", "air"),
    "tool": ("oil", "air"),
    "stainless": ("air", "oil"),
    "damascus": ("oil",),
}


# Temper colour bands: the oxide film names the temperature a
# polished blade was drawn back to, straw through blue.
TEMPER_BANDS = (
    (220, "pale_straw"),
    (240, "straw"),
    (260, "brown"),
    (280, "purple"),
    (300, "blue"),
)


# Face flatness ceiling in micrometres by tool kind; a dished
# anvil face prints its dish into every workpiece.
MAX_FLATNESS_UM = {"hammer": 80, "tongs": 150, "anvil": 60, "hardy": 50, "swage": 70}


def temper_colour(temp_c: int) -> str:
    """Oxide colour a tempering temperature draws on steel."""
    if temp_c < 180:
        return "bright"
    colour = "grey"
    for ceiling, name in TEMPER_BANDS:
        if temp_c <= ceiling:
            return name
        colour = name
    return colour if temp_c <= 340 else "grey"


def quench_passed(grade: str, medium: str, temp_c: int, hardness_hrc_x10: int) -> bool:
    """Whether a quench sat in window, medium, and hardness."""
    if grade not in QUENCH_WINDOW_C:
        raise ValidationError(f"grade must be one of {', '.join(STEEL_GRADES)}: {grade!r}")
    if medium not in QUENCH_MEDIA:
        raise ValidationError(f"medium must be one of {', '.join(QUENCH_MEDIA)}: {medium!r}")
    low, high = QUENCH_WINDOW_C[grade]
    return (
        low <= temp_c <= high
        and medium in SAFE_MEDIA[grade]
        and hardness_hrc_x10 >= EXPECTED_HRC_X10[grade] - 30
    )


def steel_cost_cents(bars: int, price_cents_per_bar: int) -> int:
    """Cost of whole bars drawn from a steel lot."""
    if bars < 1 or price_cents_per_bar < 0:
        raise ValidationError("bars must be positive and price non-negative")
    return bars * price_cents_per_bar


def grind_loss_bp(forged_grams: int, finished_grams: int) -> int:
    """Share of forged weight ground away, in basis points."""
    if forged_grams < 1 or finished_grams < 0 or finished_grams > forged_grams:
        raise ValidationError("finished grams must sit inside the forged weight")
    return (forged_grams - finished_grams) * 10_000 // forged_grams


def hearth_fee_cents(minutes: int, skill: str, hearth_kind: str) -> int:
    """Hearth time plus fuel, both scaled by booking length."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(FORGE_SKILLS)}: {skill!r}")
    if hearth_kind not in FUEL_CENTS_PER_HOUR:
        raise ValidationError(f"hearth kind must be one of {', '.join(HEARTH_KINDS)}")
    return (HOURLY_CENTS[skill] + FUEL_CENTS_PER_HOUR[hearth_kind]) * minutes // 60


def hearth_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a hearth booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "hearth booking")
    return int((ends - starts).total_seconds()) // 60


def face_sound(kind: str, flatness_um: int) -> bool:
    """Whether a tool face is flat enough for its kind."""
    if kind not in MAX_FLATNESS_UM:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    return flatness_um <= MAX_FLATNESS_UM[kind]


def carbon_bp(grade: str) -> int:
    """Carbon content of a steel grade in basis points."""
    if grade not in CARBON_BP:
        raise ValidationError(f"grade must be one of {', '.join(STEEL_GRADES)}: {grade!r}")
    return CARBON_BP[grade]
