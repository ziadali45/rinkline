"""Textile scoring: warp ends, yarn needs, and dye ratios.

Loom kinds, fibres, hourly rates, tension pass mark, and yarn
cost arithmetic, split from project validators and specs.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError
from rinkline.units import basis_points as basis_points

LOOM_KINDS = ("floor", "table", "rigid_heddle", "tapestry", "inkle")
FIBRES = ("wool", "cotton", "linen", "silk", "alpaca", "bamboo")
MEMBER_TIERS = ("member", "student", "resident")
# Loom hire per hour in cents by tier; residents weave at the
# studio daily and pay the lowest rate, students half of member.
HOURLY_RATE_CENTS = {"member": 600, "student": 300, "resident": 200}
LOOM_STATUSES = ("available", "in_use", "under_repair", "retired")
YARN_STATUSES = ("available", "low", "depleted", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PROJECT_STATUSES = ("warped", "weaving", "finishing", "completed", "abandoned")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
# Dye uptake the studio accepts, basis points of yarn weight:
# under one percent barely tints, over eight wastes dyestuff.
DYE_MIN_BP = 100
DYE_MAX_BP = 800
TENSION_PASS_BP = 7_000
LOW_YARN_GRAMS = 100


def warp_ends(width_cm: int, sett_per_cm: int) -> int:
    """Warp threads a cloth width needs at a stated sett."""
    if width_cm < 1 or sett_per_cm < 1:
        raise ValidationError("width_cm and sett_per_cm must be positive")
    return width_cm * sett_per_cm


def yarn_needed_grams(warp_cm: int, weft_cm: int, sett_per_cm: int, grams_per_metre: int) -> int:
    """Yarn a woven piece takes, warp and weft, whole grams.

    Warp threads run the warp length at the sett across the
    width; weft picks run the width at the same sett along the
    length. Both are carried in centimetres and the yarn's
    grams per metre, with a tenth added for loom waste.
    """
    if warp_cm < 1 or weft_cm < 1 or sett_per_cm < 1 or grams_per_metre < 1:
        raise ValidationError("dimensions, sett, and grams_per_metre must be positive")
    width_cm = weft_cm
    warp_metres = warp_ends(width_cm, sett_per_cm) * warp_cm // 100
    weft_metres = sett_per_cm * warp_cm * width_cm // 100
    total_metres = warp_metres + weft_metres
    return total_metres * grams_per_metre * 11 // 10


def dye_ratio_bp(dye_grams: int, yarn_grams: int) -> int:
    """Dyestuff as basis points of the yarn weight dyed."""
    return basis_points(dye_grams, yarn_grams, "yarn grams")


def dye_within_range(dye_grams: int, yarn_grams: int) -> bool:
    """Whether a dye bath sits inside the studio's uptake range."""
    ratio = dye_ratio_bp(dye_grams, yarn_grams)
    return DYE_MIN_BP <= ratio <= DYE_MAX_BP


def shrinkage_bp(before_cm: int, after_cm: int) -> int:
    """Cloth shrinkage on washing, basis points of the loom state."""
    if before_cm < 1 or after_cm < 0 or after_cm > before_cm:
        raise ValidationError("after_cm sits between zero and before_cm")
    return (before_cm - after_cm) * 10_000 // before_cm


def booking_fee_cents(minutes: int, tier: str) -> int:
    """Loom hire fee for a booking length at the tier hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if tier not in HOURLY_RATE_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return HOURLY_RATE_CENTS[tier] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a loom booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "loom booking")
    return int((ends - starts).total_seconds()) // 60


def yarn_cost_cents(grams: int, price_cents_per_100g: int) -> int:
    """Cost of a yarn quantity at its lot price per hundred grams."""
    if grams < 0 or price_cents_per_100g < 0:
        raise ValidationError("grams and price must not be negative")
    return grams * price_cents_per_100g // 100


def tension_passes(tension_bp: int) -> bool:
    """Whether a loom's warp tension passes the studio check."""
    if not 0 <= tension_bp <= 10_000:
        raise ValidationError("tension_bp must sit 0-10000")
    return tension_bp >= TENSION_PASS_BP
