"""Lockers: assignment, prorated rent, deposits, and overdue fees.

Rules unique to this slice:
- Rent is monthly by size (small 1500 cents, large 2500) and prorated
  per started day over a 30-day month, rounded up to the cent, so a
  10-day small locker costs exactly 500 cents.
- The deposit is one month's rent for small lockers and 1.5x for
  large ones (they fit a full kit bag, which is what gets left).
- Overdue days cost 100 cents each, capped at the deposit: the rink
  keeps at most the deposit, never bills beyond it.
- A locker in maintenance or retired cannot be assigned; releasing
  clears the holder so the next assignment starts clean. Holder
  names are personal data, so listing lockers needs an operator.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline.commands import (
    Args,
    Command,
    Context,
    creator,
    lister,
    require,
    require_int,
    transitioner,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, money, stamp, status, text

MONTHLY_RENT_CENTS = {"small": 1_500, "large": 2_500}
DEPOSIT_FACTOR = {"small": 1.0, "large": 1.5}
OVERDUE_FEE_CENTS_PER_DAY = 100
DAYS_PER_MONTH = 30
MAX_RENT_DAYS = 365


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


LOCKER_SPEC = Spec(
    table="lockers",
    fields=(
        text("label", 40),
        text("size", choices=tuple(MONTHLY_RENT_CENTS)),
        text("zone", 40),
        status("available", ("available", "occupied", "maintenance", "retired")),
        text("holder_name", required=False),
        stamp("assigned_at", required=False),
        stamp("rented_until", required=False),
        money("deposit_cents", default=0),
        money("rent_cents", default=0),
    ),
    unique=("label",),
    status_field="status",
    transitions={
        "available": ("occupied", "maintenance", "retired"),
        "occupied": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
        "retired": (),
    },
)

SPECS = {LOCKER_SPEC.table: LOCKER_SPEC}

add_locker = creator("lockers", ("label", "size", "zone"))
list_lockers = lister("lockers", order="label", filters=("size", "status", "zone"))
retire_locker = transitioner("lockers", "retired")


def assign(ctx: Context, args: Args) -> Record:
    locker = ctx.store.get("lockers", require_int(args, "id"))
    if locker["status"] != "available":
        raise ConflictError(f"locker {locker['label']!r} is {locker['status']}")
    days = require_int(args, "days")
    assigned_at = parse_ts(require(args, "assigned_at"), "assigned_at")
    size = str(locker["size"])
    return ctx.store.transition(
        "lockers",
        int(locker["id"]),
        "occupied",
        {
            "holder_name": require(args, "holder_name"),
            "assigned_at": format_ts(assigned_at),
            "rented_until": format_ts(assigned_at + timedelta(days=days)),
            "deposit_cents": deposit_cents(size),
            "rent_cents": rent_cents(size, days),
        },
    )


def release(ctx: Context, args: Args) -> Record:
    locker = ctx.store.get("lockers", require_int(args, "id"))
    if locker["status"] != "occupied":
        raise ConflictError(f"locker {locker['label']!r} is not occupied")
    released_at = require(args, "released_at")
    fee = overdue_fee_cents(str(locker["rented_until"]), released_at, int(locker["deposit_cents"]))
    updated = ctx.store.transition(
        "lockers",
        int(locker["id"]),
        "available",
        {
            "holder_name": None,
            "assigned_at": None,
            "rented_until": None,
            "deposit_cents": 0,
            "rent_cents": 0,
        },
    )
    updated["overdue_fee_cents"] = fee
    updated["deposit_refund_cents"] = int(locker["deposit_cents"]) - fee
    return updated


def overdue(ctx: Context, args: Args) -> list[Record]:
    """Occupied lockers past their paid date, as of an explicit date."""
    at = parse_ts(require(args, "at"), "at")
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


def quote(_ctx: Context, args: Args) -> Record:
    size = require(args, "size")
    days = require_int(args, "days")
    return {
        "size": size,
        "days": days,
        "rent_cents": rent_cents(size, days),
        "deposit_cents": deposit_cents(size),
        "total_due_cents": rent_cents(size, days) + deposit_cents(size),
    }


COMMANDS = (
    Command("lockers add", "Add a locker to a zone.", add_locker, ("label", "size", "zone")),
    Command(
        "lockers list",
        "List lockers (holder names are sensitive).",
        list_lockers,
        ("size", "status", "zone"),
    ),
    Command("lockers quote", "Rent and deposit for a size and term.", quote, ("size", "days")),
    Command(
        "lockers assign",
        "Assign a locker to a holder.",
        assign,
        ("id", "holder_name", "assigned_at", "days"),
    ),
    Command(
        "lockers release", "Release; overdue fee capped at deposit.", release, ("id", "released_at")
    ),
    Command("lockers overdue", "Overdue lockers as of a date.", overdue, ("at",)),
    Command("lockers retire", "Retire a locker permanently.", retire_locker, ("id",)),
)
