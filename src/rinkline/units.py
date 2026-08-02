"""Exact unit conversions from Decimal inputs, stated once.

Slices weigh, measure, and rate in whole grams, millilitres,
watts, tenths of a degree, and becquerels. Callers who hold a
Decimal in the larger unit convert here, and a fraction of the
whole unit is refused rather than rounded: a harvest, a dose,
or a fridge reading must not quietly gain or lose a gram, a
millilitre, or a tenth on the way into the register. Slices
re-export the conversion their domain speaks in. Notice-based
cancellation refunds also live here, in both their call shapes.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError

__all__ = (
    "basis_points",
    "bq_from_decimal",
    "catalogue_fee_cents",
    "grams_from_kg",
    "league_points_for",
    "ml_from_litres",
    "notice_refund_cents",
    "period_of",
    "rate_bp",
    "share_bp",
    "tenths_from_celsius",
    "watts_from_kw",
)


def _whole(value: Decimal, factor: int, unit: str) -> int:
    scaled = value * factor
    if scaled != scaled.to_integral_value():
        raise ValidationError(f"{value} is not a whole number of {unit}")
    return int(scaled)


def grams_from_kg(kilograms: Decimal) -> int:
    """Whole grams from a Decimal kilogram weight, fractions refused."""
    grams = _whole(kilograms, 1_000, "grams")
    if grams <= 0:
        raise ValidationError("weight must be positive")
    return grams


def ml_from_litres(litres: Decimal) -> int:
    """Whole millilitres from a Decimal litre volume, fractions refused."""
    millilitres = _whole(litres, 1_000, "millilitres")
    if millilitres <= 0:
        raise ValidationError("volume must be positive")
    return millilitres


def watts_from_kw(kilowatts: Decimal) -> int:
    """Whole watts from a Decimal kilowatt rating, fractions refused."""
    watts = _whole(kilowatts, 1_000, "watts")
    if watts <= 0:
        raise ValidationError("rating must be positive")
    return watts


def tenths_from_celsius(celsius: Decimal) -> int:
    """Whole tenths of a degree, finer fractions refused."""
    return _whole(celsius, 10, "tenths of a degree")


def bq_from_decimal(value: Decimal) -> int:
    """Whole becquerels per cubic metre, fractions refused."""
    becquerels = _whole(value, 1, "becquerels")
    if becquerels < 0:
        raise ValidationError("becquerels must not be negative")
    return becquerels


def basis_points(part: int, total: int, label: str = "total") -> int:
    """Exact share of a whole in basis points, bounds refused.

    Slices kept spelling ``part * 10_000 // total`` with their own
    guard for a zero or over-full whole; the guard lives here once
    and the slice keeps only its domain wording for the whole.
    """
    if total < 1:
        raise ValidationError(f"{label} must be positive")
    if part < 0 or part > total:
        raise ValidationError(f"share must sit inside {label}")
    return part * 10_000 // total


def share_bp(part: int, total: int, message: str) -> int:
    """Share of a whole in basis points, empty whole reads zero.

    The reporting twin of :func:`basis_points`: a slice summary
    over no matches yet reports nought rather than refusing, but
    a part outside its whole is still a refused inconsistency.
    The slice keeps its own domain wording in ``message``.
    """
    if part < 0 or total < 0 or part > total:
        raise ValidationError(message)
    if total == 0:
        return 0
    return part * 10_000 // total


def rate_bp(count: int, per: int, message: str) -> int:
    """Per-match rate in basis points, no matches reads zero.

    30000 is three a match. Negative counts are refused with
    the slice's own wording in ``message``.
    """
    if count < 0 or per < 0:
        raise ValidationError(message)
    if per == 0:
        return 0
    return count * 10_000 // per


def notice_refund_cents(
    fee_cents: int,
    starts_at: str,
    cancelled_at: str,
    tiers: tuple[tuple[int, int], ...] | None = None,
    *,
    full_notice_days: int | None = None,
    half_notice_days: int | None = None,
) -> int:
    """Refund by notice, one home for both historical call shapes.

    Ladder callers pass ``tiers``: (notice hours, basis points)
    pairs, widest notice first. Day-tier callers (group bookings,
    catering, camps, ticketing, parties) pass ``full_notice_days``
    and ``half_notice_days``: full refund at or beyond the full
    line, half rounded down at or beyond the half line, nothing
    inside it. The day shape is exactly the ladder
    ``((full*24, 10_000), (half*24, 5_000))`` in integer cents, so
    both shapes share this one walk and cannot drift apart.
    Exactly one shape must be stated.
    """
    if tiers is None:
        if full_notice_days is None or half_notice_days is None:
            raise ValidationError("notice refund needs tiers or full/half notice days")
        if fee_cents < 0:
            raise ValidationError(f"paid_cents must be >= 0: {fee_cents}")
        if not 0 <= half_notice_days < full_notice_days:
            raise ValidationError(
                f"refund tiers must satisfy 0 <= half < full days: "
                f"{half_notice_days}, {full_notice_days}"
            )
        tiers = ((full_notice_days * 24, 10_000), (half_notice_days * 24, 5_000))
        notice = parse_ts(starts_at) - parse_ts(cancelled_at, "cancelled_at")
    else:
        if full_notice_days is not None or half_notice_days is not None:
            raise ValidationError("notice refund takes tiers or full/half notice days, not both")
        if fee_cents < 0:
            raise ValidationError("fee_cents must not be negative")
        notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    for hours, share in tiers:
        if notice >= timedelta(hours=hours):
            return fee_cents * share // 10_000
    return 0


def catalogue_fee_cents(
    field: str, kind: str, fees: dict[str, int], choices: tuple[str, ...]
) -> int:
    """Fee for one catalogue kind, refused outside the catalogue.

    Club domains spelled the same membership check against
    their fee table; the refusal names the field and the full
    catalogue exactly as each slice spelled it.
    """
    if kind not in fees:
        raise ValidationError(f"{field} must be one of {', '.join(choices)}")
    return fees[kind]


def league_points_for(
    score_for: int, score_against: int, win_points: int, draw_points: int, message: str
) -> int:
    """League points for one side: win, draw, or nothing.

    The slice states its win and draw values and its wording
    for a negative score; the comparison lives here once.
    """
    if min(score_for, score_against) < 0:
        raise ValidationError(message)
    if score_for > score_against:
        return win_points
    return draw_points if score_for == score_against else 0


def period_of(minute: int, period_minutes: int, match_minutes: int) -> int:
    """Period a match minute falls in, counted from one.

    Minutes run nought to one before the end: the final minute
    is the hooter, and play recorded at or past it is refused
    with the wording every period slice spelled.
    """
    if not 0 <= minute < match_minutes:
        raise ValidationError(f"minute sits between 0 and {match_minutes - 1}")
    return minute // period_minutes + 1
