"""Reports for the glassblowing studio: due lists and positions.

Furnace bookings due, piece, furnace, and batch positions,
the window summary, and the quote, split from the
transactional services in ``glassblowing_studio_services``
so aggregation reads stay apart from gathers and anneals."""

from __future__ import annotations

from datetime import datetime

from rinkline import glassblowing_studio_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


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
