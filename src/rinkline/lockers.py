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

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.lockers_reports import (
    MAX_RENT_DAYS,
    MONTHLY_RENT_CENTS,
    deposit_cents,
    occupancy,
    overdue,
    overdue_fee_cents,
    renewal_terms,
    rent_cents,
)
from rinkline.lockers_waitlist import assign, release, renew, transfer
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

__all__ = [
    "COMMANDS",
    "SPECS",
    "assign",
    "deposit_cents",
    "occupancy",
    "overdue",
    "overdue_fee_cents",
    "release",
    "renew",
    "renewal_terms",
    "rent_cents",
    "transfer",
]

CONDITIONS = ("good", "damaged", "unclean", "lock_fault")
OUT_OF_SERVICE = ("damaged", "lock_fault")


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
