"""Sauna scoring: heat bands, exposure limits, and fees.

Cabin kinds, block pricing, refund and cooldown arithmetic,
cleaning dilution, split from booking validators and specs.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ValidationError
from rinkline.units import notice_refund_cents

CABIN_KINDS = ("finnish", "infrared", "steam")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
FAULT_KINDS = ("heater", "door_seal", "bench", "sensor", "drain")
FAULT_STATUSES = ("open", "in_progress", "done", "cancelled")
INCIDENT_KINDS = ("faint", "burn", "slip", "panic", "chest_pain")
BLOCK_MINUTES = 15
MAX_SESSION_MINUTES = 120
PRIVATE_UPLIFT_BASIS_POINTS = 15_000
READING_FRESH_MINUTES = 60
CLEANING_FRESH_MINUTES = 120
FAULT_SIDELINE_SEVERITY = 4
# Heat and humidity bands per cabin kind: tenths of a degree and
# basis points of relative humidity, both ends inclusive.
HEAT_BANDS = {
    "finnish": (700, 1_000, 500, 2_000),
    "infrared": (450, 650, 2_000, 4_000),
    "steam": (400, 500, 9_000, 10_000),
}


def heat_band(kind: str) -> tuple[int, int, int, int]:
    """Temperature and humidity band for a cabin kind."""
    if kind not in HEAT_BANDS:
        raise ValidationError(f"kind must be one of {', '.join(CABIN_KINDS)}: {kind!r}")
    return HEAT_BANDS[kind]


def reading_passes(kind: str, tenths_c: int, humidity_basis_points: int) -> bool:
    """Whether a reading sits inside both bands for the cabin kind."""
    low_c, high_c, low_h, high_h = heat_band(kind)
    return low_c <= tenths_c <= high_c and low_h <= humidity_basis_points <= high_h


def max_exposure_minutes(tenths_c: int) -> int:
    """Longest safe stretch at a temperature, hotter means shorter."""
    if tenths_c < 300 or tenths_c > 1_100:
        raise ValidationError(f"tenths_c must sit 300-1100 for a sauna: {tenths_c}")
    if tenths_c >= 950:
        return 10
    if tenths_c >= 850:
        return 15
    if tenths_c >= 750:
        return 20
    if tenths_c >= 600:
        return 30
    if tenths_c >= 450:
        return 45
    return 60


def sauna_blocks(starts_at: str, ends_at: str) -> int:
    """Started quarter-hour blocks in a sauna window, exact."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "sauna booking")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_SESSION_MINUTES:
        raise ValidationError(f"a session runs at most {MAX_SESSION_MINUTES} minutes: {minutes}")
    return (minutes + BLOCK_MINUTES - 1) // BLOCK_MINUTES


def sauna_fee_cents(
    block_cents: int, starts_at: str, ends_at: str, guests: int, private: bool
) -> int:
    """Fee per guest per started block; private hire lifts by half."""
    if block_cents < 1:
        raise ValidationError("block_cents must be positive")
    if guests < 1:
        raise ValidationError("guests must be positive")
    fee = sauna_blocks(starts_at, ends_at) * guests * block_cents
    if private:
        fee = fee * PRIVATE_UPLIFT_BASIS_POINTS // 10_000
    return fee


def sauna_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at two days, half at twelve hours."""
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, ((48, 10_000), (12, 5_000)))


def cooldown_until(ends_at: str, tenths_c: int) -> str:
    """When the cabin is cool enough to clean, exact minutes after."""
    minutes = tenths_c // 50
    return format_ts(parse_ts(ends_at, "ends_at") + timedelta(minutes=minutes))


def cleaning_ml(capacity: int, kind: str) -> int:
    """Sanitiser millilitres for one clean; steam rooms take double."""
    heat_band(kind)
    if capacity < 1:
        raise ValidationError("capacity must be positive")
    return capacity * 50 if kind == "steam" else capacity * 25
