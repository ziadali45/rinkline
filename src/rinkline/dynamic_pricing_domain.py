"""Domain layer for dynamic pricing: constants, pure rules, validators, specs.

Split from ``dynamic_pricing`` so the declarative half reads separately
from the transactional service functions; ``dynamic_pricing`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

SESSION_KINDS = ("public", "training", "league", "party", "school")
PEAK_START_HOUR = 17
PEAK_END_HOUR = 21
MAX_LOCK_HOURS = 72
LOCK_STATUSES = ("active", "redeemed", "expired", "cancelled")


def is_peak(session_at: datetime) -> bool:
    """Weekends and weekday evenings price as peak."""
    return session_at.weekday() >= 5 or PEAK_START_HOUR <= session_at.hour < PEAK_END_HOUR


def _apply_bps(cents: int, basis_points: int) -> int:
    return (cents * basis_points + 5_000) // 10_000


def quote_price(
    base_cents: int,
    peak_multiplier_bps: int,
    occupancy_threshold_bps: int,
    occupancy_uplift_bps: int,
    early_bird_discount_bps: int,
    early_bird_days: int,
    floor_cents: int,
    cap_cents: int,
    *,
    peak: bool,
    occupancy_bps: int,
    days_ahead: int,
) -> tuple[int, tuple[str, ...]]:
    """Price one session; returns the cents and adjustments applied."""
    if base_cents <= 0:
        raise ValidationError("base_cents must be positive")
    if floor_cents > cap_cents:
        raise ValidationError("floor_cents cannot exceed cap_cents")
    if not 0 <= occupancy_bps <= 10_000:
        raise ValidationError("occupancy_bps must be between 0 and 10000")
    price = base_cents
    applied: list[str] = []
    if peak and peak_multiplier_bps != 10_000:
        price = _apply_bps(price, peak_multiplier_bps)
        applied.append("peak")
    if occupancy_bps >= occupancy_threshold_bps and occupancy_uplift_bps:
        price = _apply_bps(price, 10_000 + occupancy_uplift_bps)
        applied.append("occupancy")
    if days_ahead >= early_bird_days and early_bird_discount_bps:
        price = _apply_bps(price, 10_000 - early_bird_discount_bps)
        applied.append("early_bird")
    clamped = min(max(price, floor_cents), cap_cents)
    if clamped != price:
        applied.append("floor" if clamped == floor_cents else "cap")
    return clamped, tuple(applied)


def _check_rule(store: Store, values: Record) -> None:
    if int(values["floor_cents"]) > int(values["cap_cents"]):
        raise ValidationError("floor_cents cannot exceed cap_cents")
    if not int(values["floor_cents"]) <= int(values["base_cents"]) <= int(values["cap_cents"]):
        raise ValidationError("base_cents must sit between floor and cap")


RULE_SPEC = spec(
    "pricing_rules",
    name=text(max_length=60),
    session_kind=text(choices=SESSION_KINDS),
    base_cents=count(minimum=1, maximum=1_000_000),
    peak_multiplier_bps=count(minimum=10_000, maximum=30_000, default=12_500),
    occupancy_threshold_bps=count(maximum=10_000, default=8_000),
    occupancy_uplift_bps=count(maximum=10_000, default=1_500),
    early_bird_discount_bps=count(maximum=9_000, default=1_000),
    early_bird_days=count(minimum=1, maximum=90, default=7),
    floor_cents=money(default=0),
    cap_cents=count(minimum=1, maximum=2_000_000),
    status=status("active", ("active", "retired")),
    unique=("name",),
    transitions={"active": ("retired",)},
    validate=_check_rule,
)

QUOTE_SPEC = recorded_spec(
    "price_quotes",
    rule_id=ref(),
    session_at=stamp(),
    quoted_at=stamp(),
    occupancy_bps=count(maximum=10_000),
    price_cents=money(),
    adjustments=text(max_length=60, required=False, default=""),
    operator_name=text(max_length=80),
)

LOCK_SPEC = spec(
    "price_locks",
    rule_id=ref(),
    customer_name=text(max_length=80),
    customer_email=email(),
    session_at=stamp(),
    locked_price_cents=money(),
    locked_at=stamp(),
    expires_at=stamp(),
    status=status("active", LOCK_STATUSES),
    transitions={"active": ("redeemed", "expired", "cancelled")},
)

SPECS = specs_of(RULE_SPEC, QUOTE_SPEC, LOCK_SPEC)
