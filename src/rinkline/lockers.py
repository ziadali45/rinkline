"""Lockers: assignment, rent, inspections, renewals, and transfers.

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
  names are personal data, so listing lockers needs an operator,
  while occupancy counts by zone expose no names and stay viewer.
- Inspections are stamped with the inspecting actor. A damaged or
  lock-fault finding takes an available locker out of service at
  once; an occupied one is flagged for action instead of evicting
  the holder. Returning to service needs the latest inspection to
  be good, so a locker cannot quietly re-enter service broken.
- Renewal extends from the paid-until date when renewed early, and
  from the renewal date (plus the capped overdue fee) when renewed
  inside a 7-day grace window; past grace, release and reassign.
- Transferring a locker to a new holder keeps the same paid term
  and deposit, and is recorded, so deposit refunds go to the right
  person even after a mid-term handover.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

MONTHLY_RENT_CENTS = {"small": 1_500, "large": 2_500}
DEPOSIT_FACTOR = {"small": 1.0, "large": 1.5}
OVERDUE_FEE_CENTS_PER_DAY = 100
DAYS_PER_MONTH = 30
MAX_RENT_DAYS = 365
RENEWAL_GRACE_DAYS = 7
CONDITIONS = ("good", "damaged", "unclean", "lock_fault")
OUT_OF_SERVICE = ("damaged", "lock_fault")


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
    transitions={
        "available": ("occupied", "maintenance", "retired"),
        "occupied": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)


def _validate_inspection(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    if locker["status"] == "retired":
        raise ConflictError(f"locker {locker['label']!r} is retired")


INSPECTION_SPEC = Spec(
    table="locker_inspections",
    fields=(
        ref("locker_id"),
        stamp("inspected_at"),
        text("condition", choices=CONDITIONS),
        text("notes", 300, required=False, default=""),
        text("inspector_name"),
        status("recorded", ("recorded", "action_required", "cleared")),
    ),
    transitions={"action_required": ("cleared",)},
    before_create=_validate_inspection,
)


def _validate_renewal(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")


RENEWAL_SPEC = Spec(
    table="locker_renewals",
    fields=(
        ref("locker_id"),
        stamp("renewed_at"),
        count("days", minimum=1, maximum=MAX_RENT_DAYS),
        money("rent_cents"),
        money("overdue_fee_cents", default=0),
        stamp("previous_until"),
        stamp("new_until"),
    ),
    before_create=_validate_renewal,
)


def _validate_transfer(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")
    if str(values["to_holder"]).lower() == str(values["from_holder"]).lower():
        raise ValidationError("to_holder already holds this locker")


TRANSFER_SPEC = Spec(
    table="locker_transfers",
    fields=(
        ref("locker_id"),
        text("from_holder"),
        text("to_holder"),
        stamp("transferred_at"),
    ),
    before_create=_validate_transfer,
)

SPECS = {spec.table: spec for spec in (LOCKER_SPEC, INSPECTION_SPEC, RENEWAL_SPEC, TRANSFER_SPEC)}

add_locker = commands.creator("lockers", ("label", "size", "zone"))
list_lockers = commands.lister("lockers", order="label", filters=("size", "status", "zone"))
retire_locker = commands.transitioner("lockers", "retired")
list_inspections = commands.lister(
    "locker_inspections", order="inspected_at", int_filters=("locker_id",)
)
list_transfers = commands.lister(
    "locker_transfers", order="transferred_at", int_filters=("locker_id",)
)


@commands.options("id", "holder_name", "assigned_at", "days")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    commands.guard_status(locker, ("available",), f"locker {locker['label']!r} is {{status}}")
    days = commands.require_int(args, "days")
    assigned_at = parse_ts(commands.require(args, "assigned_at"), "assigned_at")
    size = str(locker["size"])
    return ctx.store.transition(
        "lockers",
        int(locker["id"]),
        "occupied",
        {
            "holder_name": commands.require(args, "holder_name"),
            "assigned_at": format_ts(assigned_at),
            "rented_until": format_ts(assigned_at + timedelta(days=days)),
            "deposit_cents": deposit_cents(size),
            "rent_cents": rent_cents(size, days),
        },
    )


@commands.options("id", "released_at")
def release(ctx: commands.Context, args: commands.Args) -> Record:
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is not occupied")
    released_at = commands.require(args, "released_at")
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


@commands.options("id", "renewed_at", "days")
def renew(ctx: commands.Context, args: commands.Args) -> Record:
    """Extend an occupied locker; terms computed before anything writes."""
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")
    days = commands.require_int(args, "days")
    renewed_at = commands.require(args, "renewed_at")
    rent, fee, new_until = renewal_terms(
        str(locker["size"]),
        str(locker["rented_until"]),
        renewed_at,
        days,
        int(locker["deposit_cents"]),
    )
    with ctx.store.transaction():
        entry = ctx.store.create(
            "locker_renewals",
            {
                "locker_id": locker["id"],
                "renewed_at": renewed_at,
                "days": days,
                "rent_cents": rent,
                "overdue_fee_cents": fee,
                "previous_until": locker["rented_until"],
                "new_until": new_until,
            },
        )
        ctx.store.update(
            "lockers",
            int(locker["id"]),
            {
                "rented_until": new_until,
                "rent_cents": int(locker["rent_cents"]) + rent,
            },
        )
    entry["total_due_cents"] = rent + fee
    entry["holder_name"] = locker["holder_name"]
    return entry


@commands.options("id", "to_holder", "transferred_at")
def transfer(ctx: commands.Context, args: commands.Args) -> Record:
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    with ctx.store.transaction():
        moved = ctx.store.create(
            "locker_transfers",
            {
                "locker_id": locker["id"],
                "from_holder": locker["holder_name"],
                "to_holder": commands.require(args, "to_holder"),
                "transferred_at": commands.require(args, "transferred_at"),
            },
        )
        ctx.store.update("lockers", int(locker["id"]), {"holder_name": moved["to_holder"]})
    moved["rented_until"] = locker["rented_until"]
    moved["deposit_cents"] = locker["deposit_cents"]
    return moved


@commands.options("id", "inspected_at", "condition", "notes")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an inspection; serious findings pull the locker from use."""
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    condition = commands.require(args, "condition")
    if condition not in CONDITIONS:
        raise ValidationError(f"condition must be one of {', '.join(CONDITIONS)}: {condition!r}")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "locker_inspections",
            {
                "locker_id": locker["id"],
                "inspected_at": commands.require(args, "inspected_at"),
                "condition": condition,
                "notes": args.get("notes", ""),
                "inspector_name": ctx.actor.name,
                "status": "recorded" if condition == "good" else "action_required",
            },
        )
        if condition in OUT_OF_SERVICE and locker["status"] == "available":
            ctx.store.transition("lockers", int(locker["id"]), "maintenance")
            entry["locker_status"] = "maintenance"
        else:
            entry["locker_status"] = locker["status"]
    return entry


@commands.options("id")
def start_maintenance(ctx: commands.Context, args: commands.Args) -> Record:
    locker = commands.get_guarded(
        ctx, "lockers", args, ("available",), "locker #{id} is {status}; release it first"
    )
    return ctx.store.transition("lockers", int(locker["id"]), "maintenance")


@commands.options("id")
def return_to_service(ctx: commands.Context, args: commands.Args) -> Record:
    """Back to available only when the latest inspection says good."""
    locker = commands.get_guarded(
        ctx, "lockers", args, ("maintenance",), "locker #{id} is {status}"
    )
    inspections = ctx.store.list(
        "locker_inspections", where={"locker_id": locker["id"]}, order="inspected_at"
    )
    if not inspections or inspections[-1]["condition"] != "good":
        raise ConflictError(f"locker {locker['label']!r} needs a good inspection before returning")
    with ctx.store.transaction():
        updated = ctx.store.transition("lockers", int(locker["id"]), "available")
        for entry in inspections:
            if entry["status"] == "action_required":
                ctx.store.transition("locker_inspections", int(entry["id"]), "cleared")
    return updated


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


@commands.options("size", "days")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    size = commands.require(args, "size")
    days = commands.require_int(args, "days")
    return {
        "size": size,
        "days": days,
        "rent_cents": rent_cents(size, days),
        "deposit_cents": deposit_cents(size),
        "total_due_cents": rent_cents(size, days) + deposit_cents(size),
    }


COMMANDS = (
    commands.cmd("lockers add", "Add a locker to a zone.", add_locker),
    commands.cmd("lockers list", "List lockers (holder names are sensitive).", list_lockers),
    commands.cmd("lockers quote", "Rent and deposit for a size and term.", quote),
    commands.cmd("lockers assign", "Assign a locker to a holder.", assign),
    commands.cmd("lockers release", "Release; overdue fee capped at deposit.", release),
    commands.cmd("lockers renew", "Renew an occupied locker within grace.", renew),
    commands.cmd("lockers transfer", "Transfer a locker to a new holder.", transfer),
    commands.cmd("lockers transfers", "Transfer history (manager).", list_transfers),
    commands.cmd("lockers inspect", "Inspect a locker; faults pull it from use.", inspect),
    commands.cmd("lockers inspections", "List locker inspections.", list_inspections),
    commands.cmd(
        "lockers maintenance", "Take an available locker into maintenance.", start_maintenance
    ),
    commands.cmd("lockers return-to-service", "Return after a good inspection.", return_to_service),
    commands.cmd("lockers overdue", "Overdue lockers as of a date.", overdue),
    commands.cmd("lockers occupancy", "Occupancy by zone, no names.", occupancy),
    commands.cmd("lockers retire", "Retire a locker permanently.", retire_locker),
)
