"""Service layer for the glassblowing studio: pieces at the furnace.

Annealing arithmetic, validators, and specs live in
``glassblowing_studio_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import glassblowing_studio_domain as domain
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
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


def furnace_bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked furnace sessions starting inside a stated horizon."""
    rows = store.list_due(
        "glass_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["furnace_code"] = store.get("glass_furnaces", int(row["furnace_id"]))["code"]
        row["member_name"] = store.get("glass_members", int(row["member_id"]))["name"]
        row["minutes"] = domain.furnace_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def piece_position(store: Store, piece_id: int) -> Record:
    """Gathers, annealing, and weight variance for one piece."""
    piece = store.get("glass_pieces", piece_id)
    gathered = store.sum_field(
        "glass_gathers", "grams", {"piece_id": piece_id, "status": "recorded"}
    )
    latest = store.latest("glass_annealings", where={"piece_id": piece_id}, order="started_at")
    return {
        "piece_id": piece_id,
        "title": piece["title"],
        "kind": piece["kind"],
        "colour": piece["colour"],
        "status": piece["status"],
        "member_name": store.get("glass_members", int(piece["member_id"]))["name"],
        "target_grams": piece["target_grams"],
        "gathered_grams": gathered,
        "variance_bp": domain.weight_variance_bp(int(piece["target_grams"]), gathered),
        "gather_cost_cents": store.sum_field(
            "glass_gathers", "cost_cents", {"piece_id": piece_id, "status": "recorded"}
        ),
        "annealings": store.count("glass_annealings", {"piece_id": piece_id, "status": "recorded"}),
        "latest_annealing_passed": bool(int(latest["passed"])) if latest else None,
        "soak_minutes_needed": domain.soak_minutes(int(piece["thickness_mm"])),
        "frit_grams": store.sum_field(
            "glass_frit_uses", "grams", {"piece_id": piece_id, "status": "recorded"}
        ),
        "frit_cost_cents": store.sum_field(
            "glass_frit_uses", "cost_cents", {"piece_id": piece_id, "status": "recorded"}
        ),
    }


def furnace_position(store: Store, furnace_id: int) -> Record:
    """Bookings and fees for one furnace."""
    furnace = store.get("glass_furnaces", furnace_id)
    return {
        "furnace_id": furnace_id,
        "code": furnace["code"],
        "kind": furnace["kind"],
        "capacity_kg": furnace["capacity_kg"],
        "status": furnace["status"],
        "bookings": store.count("glass_bookings", {"furnace_id": furnace_id}),
        "booking_fees_cents": store.sum_field(
            "glass_bookings",
            "fee_cents",
            {"furnace_id": furnace_id, "status": ("checked_in", "completed")},
        ),
    }


def batch_position(store: Store, batch_id: int) -> Record:
    """Stock, cullet share, and gathers for one glass batch."""
    batch = store.get("glass_batches", batch_id)
    return {
        "batch_id": batch_id,
        "code": batch["code"],
        "colour": batch["colour"],
        "status": batch["status"],
        "grams_left": batch["grams_left"],
        "cullet_share_bp": domain.cullet_share_bp(
            int(batch["cullet_grams"]), int(batch["grams_total"])
        ),
        "gathers": store.count("glass_gathers", {"batch_id": batch_id, "status": "recorded"}),
        "gathered_grams": store.sum_field(
            "glass_gathers", "grams", {"batch_id": batch_id, "status": "recorded"}
        ),
    }


def glass_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Furnaces, batches, pieces, bookings, and tools in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("furnaces_by_kind", "glass_furnaces", "kind", domain.FURNACE_KINDS),
                ("members_by_skill", "glass_members", "skill", domain.GLASS_SKILLS),
                ("batches_by_colour", "glass_batches", "colour", domain.COLOURS),
                ("batches_by_status", "glass_batches", "status", domain.GLASS_BATCH_STATUSES),
                ("pieces_by_kind", "glass_pieces", "kind", domain.PIECE_KINDS),
                ("pieces_by_status", "glass_pieces", "status", domain.PIECE_STATUSES),
                ("tools_by_kind", "glass_tools", "kind", domain.TOOL_KINDS),
                ("tools_by_status", "glass_tools", "status", domain.GLASS_TOOL_STATUSES),
            )
        ),
        "grams_left": store.sum_field("glass_batches", "grams_left", {}),
        "frit_grams_left": store.sum_field("glass_frit_lots", "grams_left", {}),
        "bookings": window.count("glass_bookings", "starts_at"),
        "gathers": window.count("glass_gathers", "gathered_at", status="recorded"),
        "annealings": window.count("glass_annealings", "started_at", status="recorded"),
        "frit_uses": window.count("glass_frit_uses", "used_at", status="recorded"),
    }


def quote_glass(
    kind: str,
    thickness_mm: int,
    target_grams: int,
    price_cents_per_kg: int,
    skill: str,
    furnace_kind: str,
    capacity_kg: int,
    minutes: int,
) -> Record:
    """Soak, cooling, gather cost, and booking fee for a piece."""
    if kind not in domain.MAX_COOLING_C_PER_HOUR:
        raise ValidationError(f"kind must be one of {', '.join(domain.PIECE_KINDS)}: {kind!r}")
    return {
        "soak_minutes": domain.soak_minutes(thickness_mm),
        "cooling_hours_at_max_rate": domain.cooling_hours(
            kind, domain.MAX_COOLING_C_PER_HOUR[kind]
        ),
        "gather_cost_cents": domain.gather_cost_cents(target_grams, price_cents_per_kg),
        "furnace_fee_cents": domain.furnace_fee_cents(minutes, skill, furnace_kind, capacity_kg),
    }
