"""Locker assignment lifecycle and the locker waitlist.

Assignment, release, renewal, and transfer moved here from
``lockers`` so that module keeps the register and inspections; this
module owns holders coming and going, including the queue for a
locker that is not free yet.

Waitlist rules unique to this slice:
- A place in the queue is for one size in one zone, joined at an
  explicit date. The same holder may not queue twice for the same
  size and zone while an earlier entry is still live.
- Offering is strict first-come: only the earliest waiting entry
  matching an available locker's size and zone may be offered that
  locker, and the offer holds for exactly 48 hours.
- Accepting inside the offer window assigns the locker on the
  normal rent and deposit terms, in the same transaction as the
  waitlist entry closes, so a locker is never promised twice.
- An offer left to lapse is swept to ``expired`` at an explicit
  date; the holder rejoins at the back like everyone else.
- Holder names are personal data: the queue list needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.lockers_reports import (
    MONTHLY_RENT_CENTS,
    deposit_cents,
    overdue_fee_cents,
    renewal_terms,
    rent_cents,
)
from rinkline.store import Record, Spec, Store, count, stamp, status, text

OFFER_HOURS = 48
LIVE_WAITLIST_STATUSES = ("waiting", "offered")


def _validate_waitlist(store: Store, values: Record) -> None:
    holder = str(values["holder_name"]).lower()
    for other in store.list("locker_waitlist"):
        if other["status"] not in LIVE_WAITLIST_STATUSES or other["id"] == values.get("id"):
            continue
        same = (
            str(other["holder_name"]).lower() == holder
            and other["size"] == values["size"]
            and other["zone"] == values["zone"]
        )
        if same:
            raise ConflictError(
                f"{values['holder_name']!r} already queues for a {values['size']} "
                f"locker in {values['zone']}"
            )


WAITLIST_SPEC = Spec(
    table="locker_waitlist",
    fields=(
        text("holder_name"),
        text("size", choices=tuple(MONTHLY_RENT_CENTS)),
        text("zone", 40),
        stamp("joined_at"),
        count("offered_locker_id", minimum=1, required=False),
        stamp("offer_expires_at", required=False),
        status("waiting", ("waiting", "offered", "accepted", "cancelled", "expired")),
    ),
    transitions={
        "waiting": ("offered", "cancelled"),
        "offered": ("accepted", "cancelled", "expired"),
    },
    before_create=_validate_waitlist,
)

SPECS = {WAITLIST_SPEC.table: WAITLIST_SPEC}

join_waitlist = commands.creator("locker_waitlist", ("holder_name", "size", "zone", "joined_at"))
list_waitlist = commands.lister(
    "locker_waitlist", order="joined_at", filters=("size", "zone", "status")
)
cancel_waitlist = commands.transitioner("locker_waitlist", "cancelled")


def queue_position(store: Store, entry: Record) -> int:
    """1-based place among live entries for the same size and zone."""
    ahead = 0
    for other in store.list("locker_waitlist", order="joined_at"):
        if other["status"] not in LIVE_WAITLIST_STATUSES:
            continue
        if other["size"] != entry["size"] or other["zone"] != entry["zone"]:
            continue
        if int(other["id"]) == int(entry["id"]):
            return ahead + 1
        ahead += 1
    raise ConflictError(f"waitlist entry #{entry['id']} is no longer live")


@commands.options("id")
def waitlist_position(ctx: commands.Context, args: commands.Args) -> Record:
    entry = ctx.store.get("locker_waitlist", commands.require_int(args, "id"))
    return {
        "id": entry["id"],
        "holder_name": entry["holder_name"],
        "size": entry["size"],
        "zone": entry["zone"],
        "status": entry["status"],
        "position": queue_position(ctx.store, entry),
        "offered_locker_id": entry["offered_locker_id"],
        "offer_expires_at": entry["offer_expires_at"],
    }


@commands.options("locker_id", "at")
def offer_locker(ctx: commands.Context, args: commands.Args) -> Record:
    """Offer an available locker to the head of its queue."""
    locker = ctx.store.get("lockers", commands.require_int(args, "locker_id"))
    commands.guard_status(locker, ("available",), f"locker {locker['label']!r} is {{status}}")
    at = commands.require_date(args, "at")
    waiting = [
        entry
        for entry in ctx.store.list("locker_waitlist", order="joined_at")
        if entry["status"] == "waiting"
        and entry["size"] == locker["size"]
        and entry["zone"] == locker["zone"]
    ]
    if not waiting:
        raise ConflictError(f"nobody queues for a {locker['size']} locker in {locker['zone']}")
    head = waiting[0]
    offered = ctx.store.transition(
        "locker_waitlist",
        int(head["id"]),
        "offered",
        {
            "offered_locker_id": locker["id"],
            "offer_expires_at": format_ts(at + timedelta(hours=OFFER_HOURS)),
        },
    )
    offered["locker_label"] = locker["label"]
    return offered


@commands.options("id", "accepted_at", "days")
def accept_offer(ctx: commands.Context, args: commands.Args) -> Record:
    """Accept an offer: assign the locker and close the entry together."""
    entry = commands.get_guarded(
        ctx, "locker_waitlist", args, ("offered",), "waitlist entry #{id} is {status}"
    )
    accepted_at = commands.require_date(args, "accepted_at")
    if accepted_at > parse_ts(str(entry["offer_expires_at"])):
        raise ConflictError(f"offer expired at {entry['offer_expires_at']}")
    locker = ctx.store.get("lockers", int(entry["offered_locker_id"]))
    commands.guard_status(locker, ("available",), f"locker {locker['label']!r} is {{status}}")
    days = commands.require_int(args, "days")
    size = str(locker["size"])
    with ctx.store.transaction():
        assigned = ctx.store.transition(
            "lockers",
            int(locker["id"]),
            "occupied",
            {
                "holder_name": entry["holder_name"],
                "assigned_at": format_ts(accepted_at),
                "rented_until": format_ts(accepted_at + timedelta(days=days)),
                "deposit_cents": deposit_cents(size),
                "rent_cents": rent_cents(size, days),
            },
        )
        ctx.store.transition("locker_waitlist", int(entry["id"]), "accepted")
    assigned["waitlist_id"] = entry["id"]
    return assigned


@commands.options("at")
def expire_offers(ctx: commands.Context, args: commands.Args) -> Record:
    """Sweep lapsed offers to expired as of an explicit date."""
    at = commands.require_date(args, "at")
    expired_ids: list[int] = []
    with ctx.store.transaction():
        for entry in ctx.store.list("locker_waitlist", order="joined_at"):
            if entry["status"] != "offered":
                continue
            if parse_ts(str(entry["offer_expires_at"])) < at:
                ctx.store.transition("locker_waitlist", int(entry["id"]), "expired")
                expired_ids.append(int(entry["id"]))
    return {"at": format_ts(at), "expired_ids": expired_ids, "expired": len(expired_ids)}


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


COMMANDS = (
    commands.cmd("lockers assign", "Assign a locker to a holder.", assign),
    commands.cmd("lockers release", "Release; overdue fee capped at deposit.", release),
    commands.cmd("lockers renew", "Renew an occupied locker within grace.", renew),
    commands.cmd("lockers transfer", "Transfer a locker to a new holder.", transfer),
    commands.cmd("lockers waitlist-join", "Join the queue for a size and zone.", join_waitlist),
    commands.cmd("lockers waitlist", "List the waitlist (names sensitive).", list_waitlist),
    commands.cmd("lockers waitlist-offer", "Offer a locker to the queue head.", offer_locker),
    commands.cmd("lockers waitlist-accept", "Accept an offer and take the locker.", accept_offer),
    commands.cmd("lockers waitlist-cancel", "Leave the locker waitlist.", cancel_waitlist),
    commands.cmd("lockers waitlist-expire", "Expire lapsed offers as of a date.", expire_offers),
    commands.cmd("lockers waitlist-position", "Queue position for one entry.", waitlist_position),
)
