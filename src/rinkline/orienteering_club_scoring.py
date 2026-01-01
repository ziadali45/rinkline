"""Scoring for the orienteering club: exact arithmetic.

Effective distance, estimated time, climb ratio, overtime
penalties, split times, and event fees, with the catalogue
constants they price from, split from
``orienteering_club_domain`` apart from validators and specs."""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ValidationError

CLASS_CODES = ("M21", "W21", "M35", "W35", "M50", "W50", "M16", "W16")


FORMATS = ("classic", "sprint", "score", "night")


# Winning pace in seconds per effective kilometre by class; the
# open classes run fastest, juniors and veterans are handicapped
# by the course length their class is set, not by this table.
PACE_SECONDS_PER_KM = {
    "M21": 300,
    "W21": 330,
    "M35": 330,
    "W35": 360,
    "M50": 390,
    "W50": 420,
    "M16": 360,
    "W16": 390,
}


# Entry fee in cents by format; night events need control
# reflectors and a longer safety cover, so they cost most.
FEE_CENTS = {"classic": 900, "sprint": 700, "score": 800, "night": 1_100}


# Score events dock ten points per started minute over the limit.
OVERTIME_POINTS_PER_MINUTE = 10


def effective_metres(length_m: int, climb_m: int) -> int:
    """Course length with climb folded in: ten metres up, a hundred flat."""
    if length_m < 1 or climb_m < 0:
        raise ValidationError("length_m must be positive and climb_m not negative")
    return length_m + climb_m * 10


def estimated_seconds(length_m: int, climb_m: int, class_code: str) -> int:
    """Estimated winning time for a course in a class, whole seconds."""
    if class_code not in PACE_SECONDS_PER_KM:
        raise ValidationError(f"class_code must be one of {', '.join(CLASS_CODES)}: {class_code!r}")
    return effective_metres(length_m, climb_m) * PACE_SECONDS_PER_KM[class_code] // 1_000


def climb_ratio_bp(length_m: int, climb_m: int) -> int:
    """Climb as basis points of course length, the planner's check."""
    if length_m < 1 or climb_m < 0:
        raise ValidationError("length_m must be positive and climb_m not negative")
    return climb_m * 10_000 // length_m


def overtime_penalty(elapsed_seconds: int, limit_minutes: int) -> int:
    """Score points docked for finishing past a score-event limit."""
    if elapsed_seconds < 0 or limit_minutes < 1:
        raise ValidationError("elapsed must not be negative and limit positive")
    over = elapsed_seconds - limit_minutes * 60
    if over <= 0:
        return 0
    started_minutes = (over + 59) // 60
    return started_minutes * OVERTIME_POINTS_PER_MINUTE


def split_seconds(previous_at: str, punched_at: str) -> int:
    """Seconds between two punches, refusing time travel."""
    seconds = int(
        minutes_between(parse_ts(previous_at, "previous_at"), parse_ts(punched_at, "punched_at"))
        * 60
    )
    if seconds < 0:
        raise ValidationError("punched_at sits before the previous punch")
    return seconds


def event_fee_cents(format_name: str, controls_planned: int) -> int:
    """Entry fee by format, long courses carrying a control levy."""
    if format_name not in FEE_CENTS:
        raise ValidationError(f"format must be one of {', '.join(FORMATS)}: {format_name!r}")
    if controls_planned < 1:
        raise ValidationError("controls_planned must be positive")
    return FEE_CENTS[format_name] + max(0, controls_planned - 20) * 10
