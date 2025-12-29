"""Scoring for the glassblowing studio: exact arithmetic.

Soak and cooling times, anneal verdicts, gather cost, weight
variance, and furnace fees, with the catalogue constants
they price from, split from ``glassblowing_studio_domain``
apart from validators and specs."""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError

FURNACE_KINDS = ("pot", "tank", "day_tank")


GLASS_SKILLS = ("beginner", "intermediate", "advanced")


PIECE_KINDS = ("vessel", "paperweight", "bauble", "platter", "goblet")


TOOL_KINDS = ("blowpipe", "punty", "jacks", "shears", "tweezers")


# Bench time at the glory hole per hour in cents by skill; a
# beginner prices in the gaffer watching every gather.
HOURLY_CENTS = {"beginner": 2_400, "intermediate": 1_800, "advanced": 1_500}


# Gas surcharge per kilogram of furnace capacity per booking,
# because a big tank burns whether the piece is small or not.
GAS_CENTS_PER_KG = {"pot": 4, "tank": 9, "day_tank": 6}


# Annealing soak minutes per millimetre of wall thickness: thick
# work holds stress longer and needs the longer soak to relax.
SOAK_MINUTES_PER_MM = 12


# Fastest safe cooling through the strain range, degrees per
# hour by piece kind; platters warp if cooled like baubles.
MAX_COOLING_C_PER_HOUR = {
    "vessel": 60,
    "paperweight": 45,
    "bauble": 90,
    "platter": 35,
    "goblet": 55,
}


ANNEAL_PEAK_C = 510


ROOM_C = 25


# Minimum sound wall in tenths of a millimetre by tool kind; a
# thin blowpipe wall overheats hands and folds under load.
MIN_WALL_MM_X10 = {"blowpipe": 18, "punty": 15, "jacks": 8, "shears": 10, "tweezers": 6}


def soak_minutes(thickness_mm: int) -> int:
    """Annealing soak for a wall thickness, exact minutes."""
    if thickness_mm < 1:
        raise ValidationError("thickness_mm must be positive")
    return thickness_mm * SOAK_MINUTES_PER_MM


def cooling_hours(kind: str, rate_c_per_hour: int) -> int:
    """Whole hours to cool from the annealing peak to room heat."""
    if kind not in MAX_COOLING_C_PER_HOUR:
        raise ValidationError(f"kind must be one of {', '.join(PIECE_KINDS)}: {kind!r}")
    if rate_c_per_hour < 1:
        raise ValidationError("rate_c_per_hour must be positive")
    span = ANNEAL_PEAK_C - ROOM_C
    return (span + rate_c_per_hour - 1) // rate_c_per_hour


def anneal_passed(kind: str, thickness_mm: int, soak: int, rate_c_per_hour: int) -> bool:
    """Whether an annealing run soaked long and cooled slowly."""
    if kind not in MAX_COOLING_C_PER_HOUR:
        raise ValidationError(f"kind must be one of {', '.join(PIECE_KINDS)}: {kind!r}")
    return soak >= soak_minutes(thickness_mm) and rate_c_per_hour <= MAX_COOLING_C_PER_HOUR[kind]


def gather_cost_cents(grams: int, price_cents_per_kg: int) -> int:
    """Cost of one gather of molten glass, rounded up to a cent."""
    if grams < 1 or price_cents_per_kg < 0:
        raise ValidationError("grams must be positive and price non-negative")
    return (grams * price_cents_per_kg + 999) // 1_000


def weight_variance_bp(target_grams: int, gathered_grams: int) -> int:
    """Gathered weight against target as signed basis points."""
    if target_grams < 1:
        raise ValidationError("target_grams must be positive")
    return (gathered_grams - target_grams) * 10_000 // target_grams


def furnace_fee_cents(minutes: int, skill: str, furnace_kind: str, capacity_kg: int) -> int:
    """Glory-hole time plus the furnace gas surcharge."""
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(GLASS_SKILLS)}: {skill!r}")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if furnace_kind not in GAS_CENTS_PER_KG:
        raise ValidationError(f"furnace kind must be one of {', '.join(FURNACE_KINDS)}")
    return HOURLY_CENTS[skill] * minutes // 60 + GAS_CENTS_PER_KG[furnace_kind] * capacity_kg


def furnace_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a furnace booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "furnace booking")
    return int((ends - starts).total_seconds()) // 60


def wall_sound(kind: str, wall_mm_x10: int) -> bool:
    """Whether a tool wall still meets its kind's minimum."""
    if kind not in MIN_WALL_MM_X10:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    return wall_mm_x10 >= MIN_WALL_MM_X10[kind]


def cullet_share_bp(cullet_grams: int, batch_grams: int) -> int:
    """Recycled cullet share of a batch in basis points."""
    if batch_grams < 1 or cullet_grams < 0 or cullet_grams > batch_grams:
        raise ValidationError("cullet grams must sit inside the batch weight")
    return cullet_grams * 10_000 // batch_grams
