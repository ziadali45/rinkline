"""Service layer for the glassblowing studio: pieces at the furnace.

Annealing arithmetic, validators, and specs live in
``glassblowing_studio_domain``; this module keeps the functions
that read and write through the store.
Reports live in ``glassblowing_studio_reports``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import glassblowing_studio_domain as domain
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.glassblowing_studio_reports import batch_position as batch_position
from rinkline.glassblowing_studio_reports import furnace_bookings_due as furnace_bookings_due
from rinkline.glassblowing_studio_reports import furnace_position as furnace_position
from rinkline.glassblowing_studio_reports import glass_summary as glass_summary
from rinkline.glassblowing_studio_reports import piece_position as piece_position
from rinkline.glassblowing_studio_reports import quote_glass as quote_glass
from rinkline.store import Record, Store


def book_furnace(
    store: Store, furnace_id: int, member_id: int, starts_at: str, ends_at: str
) -> Record:
    """Book furnace time; fee follows skill and furnace size."""
    furnace = store.get("glass_furnaces", furnace_id)
    member = store.get("glass_members", member_id)
    fee = domain.furnace_fee_cents(
        domain.furnace_minutes(starts_at, ends_at),
        str(member["skill"]),
        str(furnace["kind"]),
        int(furnace["capacity_kg"]),
    )
    return store.add(
        "glass_bookings",
        furnace_id=furnace_id,
        member_id=member_id,
        fee_cents=fee,
        starts_at=starts_at,
        ends_at=ends_at,
    )


def check_in_furnace_booking(store: Store, booking_id: int) -> Record:
    """Check a blower in; the furnace must already be hot."""
    booking = store.get_in("glass_bookings", booking_id, ("booked",), "furnace booking")
    furnace = store.get("glass_furnaces", int(booking["furnace_id"]))
    if furnace["status"] != "hot":
        raise ConflictError(f"furnace is {furnace['status']}, not hot")
    return store.transition("glass_bookings", booking_id, "checked_in")


def complete_furnace_booking(store: Store, booking_id: int) -> Record:
    """Complete a furnace booking after check-in."""
    store.get_in("glass_bookings", booking_id, ("checked_in",), "furnace booking")
    return store.transition("glass_bookings", booking_id, "completed")


def cancel_furnace_booking(store: Store, booking_id: int) -> Record:
    """Cancel a furnace booking before check-in."""
    return store.transition("glass_bookings", booking_id, "cancelled")


def advance_piece(store: Store, piece_id: int, target: str) -> Record:
    """Move a piece along; finishing needs a passed annealing."""
    if target not in domain.PIECE_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(domain.PIECE_STATUSES)}")
    piece = store.get("glass_pieces", piece_id)
    if target == "shaping" and not store.count(
        "glass_gathers", {"piece_id": piece_id, "status": "recorded"}
    ):
        raise ConflictError("piece has no gather to shape yet")
    if target == "finished":
        latest = store.latest("glass_annealings", where={"piece_id": piece_id}, order="started_at")
        if latest is None or not int(latest["passed"]):
            raise ConflictError("piece has no passed annealing run")
        gathered = store.sum_field(
            "glass_gathers", "grams", {"piece_id": piece_id, "status": "recorded"}
        )
        if abs(domain.weight_variance_bp(int(piece["target_grams"]), gathered)) > 2_500:
            raise ConflictError("gathered weight is more than a quarter off target")
    return store.transition("glass_pieces", piece_id, target)


def gather_glass(
    store: Store, piece_id: int, batch_id: int, grams: int, gathered_at: str
) -> Record:
    """Gather molten glass; batch stock and cost move together."""
    batch = store.get("glass_batches", batch_id)
    cost = domain.gather_cost_cents(grams, int(batch["price_cents_per_kg"]))
    with store.transaction():
        row = store.add(
            "glass_gathers",
            piece_id=piece_id,
            batch_id=batch_id,
            grams=grams,
            gathered_at=gathered_at,
            cost_cents=cost,
        )
        left = int(batch["grams_left"]) - grams
        drawn = store.patch("glass_batches", batch_id, grams_left=left)
        if left == 0 and batch["status"] in ("available", "low"):
            drawn = store.transition("glass_batches", batch_id, "depleted")
        elif left <= domain.GLASS_LOW_GRAMS and batch["status"] == "available":
            drawn = store.transition("glass_batches", batch_id, "low")
    row["cost_cents"] = cost
    row["grams_left"] = left
    row["batch_status"] = drawn["status"]
    return row


def restock_batch(store: Store, batch_id: int, grams: int) -> Record:
    """Melt more glass into a batch, within its original size."""
    if grams < 1:
        raise ValidationError("grams must be positive")
    batch = store.get("glass_batches", batch_id)
    left = int(batch["grams_left"]) + grams
    if left > int(batch["grams_total"]):
        raise ConflictError("restock exceeds the batch's original weight")
    with store.transaction():
        row = store.patch("glass_batches", batch_id, grams_left=left)
        if batch["status"] in ("depleted", "low") and left > domain.GLASS_LOW_GRAMS:
            row = store.transition("glass_batches", batch_id, "available")
    row["grams_left"] = left
    return row


def record_annealing(
    store: Store,
    piece_id: int,
    started_at: str,
    annealer_name: str,
    soak: int,
    cooling_rate_c_per_hour: int,
) -> Record:
    """Record an annealing run; the verdict is derived, not typed."""
    piece = store.get("glass_pieces", piece_id)
    passed = domain.anneal_passed(
        str(piece["kind"]), int(piece["thickness_mm"]), soak, cooling_rate_c_per_hour
    )
    row = store.add(
        "glass_annealings",
        piece_id=piece_id,
        started_at=started_at,
        annealer_name=annealer_name,
        soak_minutes=soak,
        cooling_rate_c_per_hour=cooling_rate_c_per_hour,
        passed=1 if passed else 0,
    )
    row["passed"] = passed
    row["ready_at"] = format_ts(
        parse_ts(started_at, "started_at")
        + timedelta(
            minutes=soak,
            hours=domain.cooling_hours(str(piece["kind"]), cooling_rate_c_per_hour),
        )
    )
    return row


def inspect_tool(
    store: Store, tool_id: int, checked_at: str, checker_name: str, wall_mm_x10: int
) -> Record:
    """Measure a tool wall; a thin wall sidelines the tool."""
    tool = store.get("glass_tools", tool_id)
    passed = domain.wall_sound(str(tool["kind"]), wall_mm_x10)
    with store.transaction():
        row = store.add(
            "glass_inspections",
            tool_id=tool_id,
            checked_at=checked_at,
            checker_name=checker_name,
            wall_mm_x10=wall_mm_x10,
            passed=1 if passed else 0,
        )
        if passed and tool["status"] == "damaged":
            store.transition("glass_tools", tool_id, "ready")
        if not passed and tool["status"] == "ready":
            store.transition("glass_tools", tool_id, "damaged")
    row["tool_status"] = store.get("glass_tools", tool_id)["status"]
    return row


def use_frit(store: Store, piece_id: int, frit_lot_id: int, grams: int, used_at: str) -> Record:
    """Roll a gather in frit; lot stock and cost move together."""
    lot = store.get("glass_frit_lots", frit_lot_id)
    cost = domain.gather_cost_cents(grams, int(lot["price_cents_per_kg"]))
    with store.transaction():
        row = store.add(
            "glass_frit_uses",
            piece_id=piece_id,
            frit_lot_id=frit_lot_id,
            grams=grams,
            used_at=used_at,
            cost_cents=cost,
        )
        left = int(lot["grams_left"]) - grams
        drawn = store.patch("glass_frit_lots", frit_lot_id, grams_left=left)
        if left == 0 and lot["status"] in ("available", "low"):
            drawn = store.transition("glass_frit_lots", frit_lot_id, "depleted")
        elif left <= 500 and lot["status"] == "available":
            drawn = store.transition("glass_frit_lots", frit_lot_id, "low")
    row["cost_cents"] = cost
    row["grams_left"] = left
    row["lot_status"] = drawn["status"]
    return row
