"""Archery scoring: end points, handicaps, and session fees.

Bow kinds, string-wear limit, score classes, handicap points,
and inspection cadence, split from validators and table specs.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.units import basis_points as basis_points
from rinkline.units import notice_refund_cents

BOW_KINDS = ("recurve", "compound", "longbow", "barebow")
BOW_STATUSES = ("available", "hired", "maintenance", "retired")
SESSION_STATUSES = ("scheduled", "open", "completed", "cancelled")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
ARCHERS_PER_LANE = 2
MAX_SESSION_MINUTES = 240
BOW_INSPECTION_DAYS = 90
STRING_WEAR_LIMIT_BASIS_POINTS = 3_000
DISTANCE_SURCHARGE_CENTS_PER_M = 2
# Handicap allowance by bow kind in basis points of the raw score:
# a compound's let-off and sights earn less help than a longbow.
HANDICAP_BASIS_POINTS = {"compound": 200, "recurve": 600, "barebow": 900, "longbow": 1_200}


def end_max_points(arrows: int) -> int:
    """Most points an end can score: ten per arrow, exact."""
    if arrows < 1:
        raise ValidationError("arrows must be positive")
    return arrows * 10


def score_basis_points(points: int, arrows: int) -> int:
    """Score as a share of the end maximum, exact basis points."""
    return basis_points(points, end_max_points(arrows), "end maximum")


def score_class(points: int, arrows: int) -> str:
    """Classification label from the score share of the maximum."""
    share = score_basis_points(points, arrows)
    if share >= 9_000:
        return "master"
    if share >= 8_000:
        return "expert"
    if share >= 6_500:
        return "sharpshooter"
    if share >= 5_000:
        return "bowman"
    return "novice"


def handicap_points(points: int, bow_kind: str, distance_m: int) -> int:
    """Points after the kind-and-distance handicap allowance."""
    if bow_kind not in HANDICAP_BASIS_POINTS:
        raise ValidationError(f"bow_kind must be one of {', '.join(BOW_KINDS)}: {bow_kind!r}")
    if points < 0:
        raise ValidationError("points must not be negative")
    if distance_m < 1:
        raise ValidationError("distance_m must be positive")
    allowance = HANDICAP_BASIS_POINTS[bow_kind] + distance_m * 10
    return points + points * allowance // 10_000


def session_fee_cents(base_cents: int, distance_m: int) -> int:
    """Per-archer fee: base plus a surcharge per metre of distance."""
    if base_cents < 1:
        raise ValidationError("base_cents must be positive")
    if distance_m < 1:
        raise ValidationError("distance_m must be positive")
    return base_cents + distance_m * DISTANCE_SURCHARGE_CENTS_PER_M


def bow_inspection_due_at(inspected_at: str) -> str:
    """When a bow inspection lapses, exact days after the check."""
    return format_ts(parse_ts(inspected_at, "inspected_at") + timedelta(days=BOW_INSPECTION_DAYS))


def archery_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at a week, half at two days."""
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, ((168, 10_000), (48, 5_000)))
