"""Scoring for the orchard club: exact arithmetic.

Juice yield, sugar grades, expected crop, pruning season,
spray safety, and press fees, with the catalogue constants
they price from, split from ``orchard_club_domain`` apart
from validators and specs."""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ValidationError

TIERS = ("casual", "member", "patron")


VARIETIES = ("apple", "pear", "plum", "cherry", "quince")


ROOTSTOCKS = ("dwarf", "semi_dwarf", "vigorous")


SPRAY_KINDS = ("copper", "sulphur", "neem", "limewash")


# Press hire per hour in cents by tier; patrons fund the new
# screw press and pay the least to stand at it.
HOURLY_CENTS = {"casual": 1_500, "member": 1_050, "patron": 750}


# Juice yield in millilitres per kilogram of fruit by variety;
# quinces give up their juice grudgingly, pears freely.
JUICE_ML_PER_KG = {"apple": 620, "pear": 680, "plum": 540, "cherry": 580, "quince": 420}


# Sugar grade floors in Brix basis points: dessert fruit is
# picked sweet, cider fruit is picked sharp and graded lower.
GRADE_FLOORS_BP = (("dessert", 1_400), ("cider", 1_100), ("cooking", 800))


# Expected crop in grams for a bearing tree by rootstock; a
# vigorous standard outcrops a dwarf several times over.
EXPECTED_CROP_GRAMS = {"dwarf": 18_000, "semi_dwarf": 45_000, "vigorous": 110_000}


# Pruning months by variety: stone fruit is pruned in summer
# growth to dodge silver leaf, pome fruit in winter dormancy.
PRUNING_MONTHS = {
    "apple": (11, 12, 1, 2),
    "pear": (11, 12, 1, 2),
    "plum": (6, 7, 8),
    "cherry": (6, 7, 8),
    "quince": (11, 12, 1, 2),
}


# Withholding days between spraying and picking by substance;
# copper lingers longest on the skin of the fruit.
WITHHOLDING_DAYS = {"copper": 21, "sulphur": 7, "neem": 3, "limewash": 0}


# Dose ceiling in millilitres per tree by substance.
MAX_DOSE_ML = {"copper": 250, "sulphur": 180, "neem": 120, "limewash": 900}


def juice_ml(variety: str, fruit_grams: int) -> int:
    """Juice from a pressing of fruit, exact millilitres."""
    if variety not in JUICE_ML_PER_KG:
        raise ValidationError(f"variety must be one of {', '.join(VARIETIES)}: {variety!r}")
    if fruit_grams < 1:
        raise ValidationError("fruit_grams must be positive")
    return fruit_grams * JUICE_ML_PER_KG[variety] // 1_000


def sugar_grade(brix_bp: int) -> str:
    """Grade a harvest earns at its measured sugar level."""
    if brix_bp < 0:
        raise ValidationError("brix_bp must be non-negative")
    for grade, floor in GRADE_FLOORS_BP:
        if brix_bp >= floor:
            return grade
    return "windfall"


def expected_crop_grams(rootstock: str, age_years: int) -> int:
    """Crop a tree should carry, ramping up to bearing age."""
    if rootstock not in EXPECTED_CROP_GRAMS:
        raise ValidationError(f"rootstock must be one of {', '.join(ROOTSTOCKS)}")
    if age_years < 0:
        raise ValidationError("age_years must be non-negative")
    full = EXPECTED_CROP_GRAMS[rootstock]
    if age_years < 3:
        return 0
    if age_years < 6:
        return full // 2
    return full


def pruning_in_season(variety: str, month: int) -> bool:
    """Whether a month sits in the variety's pruning window."""
    if variety not in PRUNING_MONTHS:
        raise ValidationError(f"variety must be one of {', '.join(VARIETIES)}: {variety!r}")
    if not 1 <= month <= 12:
        raise ValidationError("month must be 1-12")
    return month in PRUNING_MONTHS[variety]


def spray_safe_at(substance: str, sprayed_at: str) -> str:
    """First moment fruit may be picked after a spraying."""
    if substance not in WITHHOLDING_DAYS:
        raise ValidationError(f"substance must be one of {', '.join(SPRAY_KINDS)}")
    moment = parse_ts(sprayed_at, "sprayed_at")
    return format_ts(moment + timedelta(days=WITHHOLDING_DAYS[substance]))


def dose_ok(substance: str, dose_ml: int) -> bool:
    """Whether a spray dose sits under the substance ceiling."""
    if substance not in MAX_DOSE_ML:
        raise ValidationError(f"substance must be one of {', '.join(SPRAY_KINDS)}")
    return 0 < dose_ml <= MAX_DOSE_ML[substance]


def press_fee_cents(minutes: int, tier: str, capacity_kg: int) -> int:
    """Press hire by tier plus a per-kilogram capacity charge."""
    if minutes < 1 or capacity_kg < 1:
        raise ValidationError("minutes and capacity_kg must be positive")
    if tier not in HOURLY_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(TIERS)}: {tier!r}")
    return HOURLY_CENTS[tier] * minutes // 60 + capacity_kg * 3


def press_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a press booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "press booking")
    return int((ends - starts).total_seconds()) // 60
