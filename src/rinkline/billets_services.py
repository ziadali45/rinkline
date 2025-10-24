"""Service layer for billets: transactional logic.

Constants, pure rules, validators, and specs live in
``billets_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.billets_domain import _family, check_expiry, stipend_cents
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def family_position(store: Store, family_id: int, at: datetime) -> Record:
    """Beds taken, check expiry, and stipend owed for one family."""
    family = _family(store, family_id)
    placements = store.list("billet_placements", where={"family_id": family_id})
    active = [row for row in placements if row["status"] == "active"]
    owed = 0
    for placement in placements:
        paid = store.sum_field(
            "billet_payments",
            "amount_cents",
            where={"placement_id": placement["id"], "status": "paid"},
        )
        owed += int(placement["stipend_total_cents"]) - paid
    expiry = check_expiry(str(family["checked_at"]))
    return {
        "family_id": family_id,
        "status": family["status"],
        "spare_bedrooms": family["spare_bedrooms"],
        "active_placements": len(active),
        "beds_free": int(family["spare_bedrooms"]) - len(active),
        "check_expires_at": expiry,
        "check_current": at < parse_ts(expiry),
        "stipend_owed_cents": owed,
    }


def end_placement(
    store: Store, placement_id: int, ended_at: str, reason: str, moved: bool
) -> Record:
    """End or move a placement; reason is part of the record."""
    parse_ts(ended_at, "ended_at")
    if not reason.strip():
        raise ValidationError("ending a placement needs a recorded reason")
    placement = store.get("billet_placements", placement_id)
    if parse_ts(ended_at) < parse_ts(str(placement["starts_at"])):
        raise ValidationError("ended_at cannot precede the placement start")
    target = "moved" if moved else "ended"
    updated = store.transition("billet_placements", placement_id, target)
    updated["ended_at"] = ended_at
    updated["end_reason"] = reason
    return updated


def billets_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Placements and stipend spend over a window (manager)."""
    placements = store.list_between(
        "billet_placements", "starts_at", format_ts(start), format_ts(end)
    )
    payments = store.list_between(
        "billet_payments",
        "paid_at",
        format_ts(start),
        format_ts(end),
        where={"status": "paid"},
    )
    return {
        "families_approved": store.count("billet_families", {"status": "approved"}),
        "placements_started": len(placements),
        "placements_active": store.count("billet_placements", {"status": "active"}),
        "nights_booked": commands.total_cents(placements, "nights"),
        "stipend_committed_cents": commands.total_cents(placements, "stipend_total_cents"),
        "stipend_paid_cents": commands.total_cents(payments, "amount_cents"),
    }


@commands.options("family_id", "at")
def family_show(ctx: commands.Context, args: commands.Args) -> Record:
    """Family position at an explicit date (manager)."""
    return family_position(
        ctx.store,
        commands.require_int(args, "family_id"),
        commands.require_date(args, "at"),
    )


@commands.options("id", "ended_at", "reason", "moved")
def end(ctx: commands.Context, args: commands.Args) -> Record:
    """End or move a placement with a reason (manager)."""
    return end_placement(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "ended_at"),
        commands.require(args, "reason"),
        commands.flag_value(args, "moved"),
    )


@commands.options("nights", "nightly_cents")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    nights = commands.require_int(args, "nights")
    nightly = commands.require_int(args, "nightly_cents")
    return {
        "nights": nights,
        "nightly_cents": nightly,
        "stipend_cents": stipend_cents(nights, nightly),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Billet summary over a window (manager)."""
    start, end = commands.date_window(args)
    return billets_summary(ctx.store, start, end)
