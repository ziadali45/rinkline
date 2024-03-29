"""Locker pricing and occupancy reporting.

Rent, deposit, overdue-fee, and renewal arithmetic plus the overdue
and occupancy reports; ``lockers`` keeps assignment lifecycle commands
and re-exports these names.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

MONTHLY_RENT_CENTS = {"small": 1_500, "large": 2_500}
DEPOSIT_FACTOR = {"small": 1.0, "large": 1.5}
OVERDUE_FEE_CENTS_PER_DAY = 100
DAYS_PER_MONTH = 30
MAX_RENT_DAYS = 365
RENEWAL_GRACE_DAYS = 7


def rent_cents(size: str, days: int) -> int:
    try:
        monthly = MONTHLY_RENT_CENTS[size]
    except KeyError:
        raise ValidationError(f"unknown locker size {size!r}") from None
    if not 1 <= days <= MAX_RENT_DAYS:
        raise ValidationError(f"rent days must be 1-{MAX_RENT_DAYS}: {days}")
    return math.ceil(monthly * days / DAYS_PER_MONTH)


def deposit_cents(size: str) -> int:
    try:
        return round(MONTHLY_RENT_CENTS[size] * DEPOSIT_FACTOR[size])
    except KeyError:
        raise ValidationError(f"unknown locker size {size!r}") from None


def overdue_fee_cents(rented_until: str, released_at: str, deposit: int) -> int:
    late = parse_ts(released_at, "released_at") - parse_ts(rented_until)
    if late.total_seconds() <= 0:
        return 0
    days = math.ceil(late.total_seconds() / 86_400)
    return min(deposit, days * OVERDUE_FEE_CENTS_PER_DAY)


def renewal_terms(
    size: str, rented_until: str, renewed_at: str, days: int, deposit: int
) -> tuple[int, int, str]:
    """Return (rent_cents, overdue_fee_cents, new_until) for a renewal."""
    until = parse_ts(rented_until)
    renewed = parse_ts(renewed_at, "renewed_at")
    if renewed > until + timedelta(days=RENEWAL_GRACE_DAYS):
        raise ConflictError(
            f"renewal grace ended {format_ts(until + timedelta(days=RENEWAL_GRACE_DAYS))}; "
            "release and reassign instead"
        )
    fee = overdue_fee_cents(rented_until, renewed_at, deposit)
    base = max(until, renewed)
    return rent_cents(size, days), fee, format_ts(base + timedelta(days=days))


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Occupied lockers past their paid date, as of an explicit date."""
    at = parse_ts(commands.require(args, "at"), "at")
    rows = []
    for locker in ctx.store.list("lockers", where={"status": "occupied"}, order="label"):
        until = parse_ts(str(locker["rented_until"]))
        if until < at:
            locker["days_overdue"] = math.ceil((at - until).total_seconds() / 86_400)
            locker["fee_if_released_cents"] = overdue_fee_cents(
                str(locker["rented_until"]), format_ts(at), int(locker["deposit_cents"])
            )
            rows.append(locker)
    return rows


@commands.options()
def occupancy(ctx: commands.Context, _args: commands.Args) -> Record:
    """Zone occupancy counts; no holder names, so viewer-safe."""
    zones: dict[str, Record] = {}
    for locker in ctx.store.list("lockers", order="label"):
        zone = zones.setdefault(
            str(locker["zone"]),
            {
                "zone": locker["zone"],
                "total": 0,
                "occupied": 0,
                "available": 0,
                "maintenance": 0,
                "retired": 0,
            },
        )
        zone["total"] += 1
        zone[str(locker["status"])] += 1
    for zone in zones.values():
        usable = int(zone["total"]) - int(zone["retired"])
        zone["occupancy_pct"] = round(100.0 * int(zone["occupied"]) / usable, 2) if usable else 0.0
    totals = commands.by_status(ctx.store.list("lockers"))
    return {"zones": [zones[name] for name in sorted(zones)], "by_status": totals}
