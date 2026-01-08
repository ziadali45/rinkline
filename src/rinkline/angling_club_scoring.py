"""Angling scoring: catch points, specimen weights, permit fees.

Species points and specimen thresholds, bag limits, water
chemistry bounds, and permit pricing, split from the validators
and table specs that enforce them at the bank.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ValidationError

WATER_KINDS = ("lake", "river", "canal", "pond")
CATEGORIES = ("adult", "junior", "concession")
SPECIES = ("carp", "pike", "perch", "roach", "bream", "tench", "trout", "eel")
WATER_STATUSES = ("available", "closed", "resting", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PERMIT_STATUSES = ("active", "expired", "revoked")
MATCH_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
ENTRY_STATUSES = ("entered", "checked_in", "withdrawn")
# Points per kilogram by species: a kilo of roach is a harder
# day's work than a kilo of carp, and the table says so.
POINTS_PER_KG = {
    "carp": 10,
    "pike": 15,
    "perch": 20,
    "roach": 25,
    "bream": 12,
    "tench": 18,
    "trout": 22,
    "eel": 30,
}
# Specimen thresholds in grams: at or over, the fish is a
# specimen for the club book, whatever the match result.
SPECIMEN_GRAMS = {
    "carp": 9_000,
    "pike": 7_000,
    "perch": 1_200,
    "roach": 900,
    "bream": 3_500,
    "tench": 2_500,
    "trout": 2_000,
    "eel": 1_500,
}
# Bag limits per match entry; species absent here are unlimited
# by count and bounded only by the keepnet weight.
BAG_LIMITS = {"pike": 2, "eel": 1, "trout": 4}
KEEPNET_LIMIT_GRAMS = 25_000
# Permit day rates in cents by category, capped at a season.
DAY_RATE_CENTS = {"adult": 800, "junior": 300, "concession": 500}
SEASON_CAP_CENTS = {"adult": 12_000, "junior": 4_500, "concession": 7_500}
# Water chemistry a fishery must hold: dissolved oxygen and pH,
# both in tenths, checked at inspection.
OXYGEN_MIN_X10 = 50
PH_MIN_X10 = 65
PH_MAX_X10 = 85
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}


def catch_points(species: str, weight_grams: int) -> int:
    """Match points for one fish at its species rate per kilo."""
    if species not in POINTS_PER_KG:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return weight_grams * POINTS_PER_KG[species] // 1_000


def is_specimen(species: str, weight_grams: int) -> bool:
    """Whether a fish makes the specimen book for its species."""
    if species not in SPECIMEN_GRAMS:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    return weight_grams >= SPECIMEN_GRAMS[species]


def permit_days(starts_at: str, ends_at: str) -> int:
    """Whole permit days, part days counting as a day fished."""
    minutes = minutes_between(parse_ts(starts_at, "starts_at"), parse_ts(ends_at, "ends_at"))
    if minutes <= 0:
        raise ValidationError("permit ends_at must sit after starts_at")
    return int(minutes + 1_439) // 1_440


def permit_fee_cents(category: str, starts_at: str, ends_at: str) -> int:
    """Permit fee at the category day rate, capped at a season."""
    if category not in DAY_RATE_CENTS:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}: {category!r}")
    days = permit_days(starts_at, ends_at)
    return min(days * DAY_RATE_CENTS[category], SEASON_CAP_CENTS[category])


def water_chemistry_ok(oxygen_x10: int, ph_x10: int) -> bool:
    """Whether oxygen and pH sit inside the fishery's safe band."""
    return oxygen_x10 >= OXYGEN_MIN_X10 and PH_MIN_X10 <= ph_x10 <= PH_MAX_X10


def average_fish_grams(total_grams: int, fish_count: int) -> int:
    """Mean stocked fish weight in whole grams."""
    if fish_count < 1 or total_grams < 0:
        raise ValidationError("fish_count must be positive and total_grams not negative")
    return total_grams // fish_count
