"""Scoring for the sailing club: exact arithmetic.

Corrected time, speed, place points, crew and rig verdicts,
patch cost, and boat fees, with the catalogue constants
they price from, split from ``sailing_club_domain`` apart
from validators and specs."""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError

BOAT_CLASSES = ("dinghy", "keelboat", "catamaran", "trimaran")


LEVELS = ("novice", "competent", "racing")


SAIL_KINDS = ("main", "jib", "genoa", "spinnaker")


# Boat hire per hour in cents by class; a catamaran's twin
# hulls and trampoline cost more to keep than a dinghy.
HOURLY_CENTS = {"dinghy": 1_800, "keelboat": 3_600, "catamaran": 4_200, "trimaran": 4_800}


# Novices hire with an instructor aboard, priced into the fee.
LEVEL_SURCHARGE_BP = {"novice": 2_500, "competent": 0, "racing": -1_000}


# Portsmouth-style handicap in basis points by class: corrected
# time is elapsed scaled down for slower classes.
HANDICAP_BP = {"dinghy": 11_500, "keelboat": 9_800, "catamaran": 8_500, "trimaran": 8_000}


# Minimum crew by class before a boat may leave the pontoon.
MIN_CREW = {"dinghy": 1, "keelboat": 2, "catamaran": 2, "trimaran": 3}


# Rig tension window in basis points of breaking strain; slack
# rigs pump, bar-tight rigs pull the mast through the deck.
RIG_TENSION_WINDOW_BP = (1_200, 2_500)


# Sail repair cost per square decimetre of patch in cents by
# kind; spinnaker cloth is dear and tears run long.
PATCH_CENTS_PER_DM2 = {"main": 90, "jib": 75, "genoa": 85, "spinnaker": 140}


# Points for finishing places in a club series, first down.
PLACE_POINTS = (10, 8, 6, 5, 4, 3, 2, 1)


def corrected_seconds(boat_class: str, elapsed_seconds: int) -> int:
    """Handicap-corrected race time, exact seconds."""
    if boat_class not in HANDICAP_BP:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    if elapsed_seconds < 1:
        raise ValidationError("elapsed_seconds must be positive")
    return elapsed_seconds * 10_000 // HANDICAP_BP[boat_class]


def speed_knots_x100(course_nm_x10: int, elapsed_seconds: int) -> int:
    """Average speed over a course in hundredths of a knot."""
    if course_nm_x10 < 1 or elapsed_seconds < 1:
        raise ValidationError("course and elapsed time must be positive")
    return course_nm_x10 * 360_000 // (elapsed_seconds * 10)


def place_points(place: int) -> int:
    """Series points for a finishing place, zero past eighth."""
    if place < 1:
        raise ValidationError("place must be positive")
    return PLACE_POINTS[place - 1] if place <= len(PLACE_POINTS) else 0


def crew_ok(boat_class: str, crew: int) -> bool:
    """Whether a crew meets the class minimum to sail."""
    if boat_class not in MIN_CREW:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    return crew >= MIN_CREW[boat_class]


def rig_ok(tension_bp: int) -> bool:
    """Whether rig tension sits inside the safe window."""
    low, high = RIG_TENSION_WINDOW_BP
    return low <= tension_bp <= high


def patch_cost_cents(kind: str, patch_dm2: int) -> int:
    """Cost of a sail patch by cloth kind and area."""
    if kind not in PATCH_CENTS_PER_DM2:
        raise ValidationError(f"kind must be one of {', '.join(SAIL_KINDS)}: {kind!r}")
    if patch_dm2 < 1:
        raise ValidationError("patch_dm2 must be positive")
    return PATCH_CENTS_PER_DM2[kind] * patch_dm2


def boat_fee_cents(minutes: int, boat_class: str, level: str) -> int:
    """Boat hire by class, adjusted for the skipper's level."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if boat_class not in HOURLY_CENTS:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    if level not in LEVEL_SURCHARGE_BP:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}: {level!r}")
    base = HOURLY_CENTS[boat_class] * minutes // 60
    return base * (10_000 + LEVEL_SURCHARGE_BP[level]) // 10_000


def boat_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a boat booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "boat booking")
    return int((ends - starts).total_seconds()) // 60
