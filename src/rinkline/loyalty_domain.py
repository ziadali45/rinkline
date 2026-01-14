"""Loyalty domain: tiers, point lots, and redemption specs.

Tier thresholds, points-per-spend, lot expiry rules, validators,
and table specs, split from earning, redeeming, and balances.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

TIERS = (("gold", 5_000, 15_000), ("silver", 1_000, 12_500), ("bronze", 0, 10_000))
POINT_LIFE_DAYS = 365
MIN_REDEEM_POINTS = 500
SOURCES = ("tickets", "rentals", "concessions", "proshop", "lessons", "passes")
REWARDS = ("free_skate", "free_rental", "sharpening", "guest_pass", "lesson_discount")


def tier_for(lifetime_points: int) -> tuple[str, int]:
    """Tier name and earn multiplier (basis points) for a lifetime."""
    if lifetime_points < 0:
        raise ValidationError("lifetime points must not be negative")
    for name, threshold, multiplier in TIERS:
        if lifetime_points >= threshold:
            return name, multiplier
    return "bronze", 10_000


def points_for_spend(spent_cents: int, lifetime_points: int) -> int:
    """Exact points for a receipt: one per 100 cents, tier-scaled."""
    if spent_cents < 0:
        raise ValidationError("spent_cents must not be negative")
    _name, multiplier = tier_for(lifetime_points)
    return spent_cents // 100 * multiplier // 10_000


def _validate_account(_store: Store, values: Record) -> None:
    if int(values["points_balance"]) < 0:
        raise ValidationError("points_balance must not be negative")
    if int(values["lifetime_points"]) < int(values["points_balance"]):
        raise ValidationError("lifetime points cannot be below the live balance")


def _validate_lot(store: Store, values: Record) -> None:
    account = store.get("loyalty_accounts", int(values["account_id"]))
    if account["status"] != "active" and "id" not in values:
        raise ConflictError(f"loyalty account #{account['id']} is {account['status']}")
    if int(values["points_remaining"]) > int(values["points_earned"]):
        raise ValidationError("points_remaining exceeds the lot's earned points")
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["earned_at"])):
        raise ValidationError("lot expires_at must be after earned_at")


def _validate_redemption(store: Store, values: Record) -> None:
    account = store.get("loyalty_accounts", int(values["account_id"]))
    if int(values["points"]) < MIN_REDEEM_POINTS:
        raise ValidationError(f"redemption needs at least {MIN_REDEEM_POINTS} points")
    if int(values["value_cents"]) != int(values["points"]):
        raise ValidationError("points redeem at exactly one cent each")
    if account["status"] != "active" and "id" not in values:
        raise ConflictError(f"loyalty account #{account['id']} is {account['status']}")


ACCOUNT_SPEC = Spec(
    table="loyalty_accounts",
    fields=(
        text("member_name", max_length=80),
        email("member_email"),
        stamp("joined_at"),
        count("points_balance", maximum=10_000_000, default=0),
        count("lifetime_points", maximum=100_000_000, default=0),
        status("active", ("active", "suspended", "closed")),
    ),
    unique=("member_email",),
    transitions={"active": ("suspended", "closed"), "suspended": ("active", "closed")},
    validate=_validate_account,
)
LOT_SPEC = Spec(
    table="loyalty_lots",
    fields=(
        ref("account_id"),
        stamp("earned_at"),
        stamp("expires_at"),
        count("points_earned", minimum=1, maximum=1_000_000),
        count("points_remaining", maximum=1_000_000),
        text("source", choices=SOURCES),
        money("spent_cents"),
        status("open", ("open", "spent", "expired")),
    ),
    transitions={"open": ("spent", "expired")},
    validate=_validate_lot,
)
REDEMPTION_SPEC = Spec(
    table="loyalty_redemptions",
    fields=(
        ref("account_id"),
        stamp("redeemed_at"),
        count("points", minimum=1, maximum=1_000_000),
        text("reward", choices=REWARDS),
        money("value_cents"),
        count("balance_after", maximum=10_000_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_redemption,
)
SPECS = {spec.table: spec for spec in (ACCOUNT_SPEC, LOT_SPEC, REDEMPTION_SPEC)}
