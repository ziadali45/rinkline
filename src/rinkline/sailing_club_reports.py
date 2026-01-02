"""Reports for the sailing club: due lists and positions.

Bookings due, boat and member positions, the window summary,
and the quote, split from the transactional services in
``sailing_club_services`` so reads that only aggregate stay
apart from writes that move boats and money."""

from __future__ import annotations

from datetime import datetime

from rinkline import sailing_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def boat_bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked sailings starting inside a stated horizon."""
    rows = store.list_due(
        "sailing_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["boat_code"] = store.get("sailing_boats", int(row["boat_id"]))["code"]
        row["member_name"] = store.get("sailing_members", int(row["member_id"]))["name"]
        row["minutes"] = domain.boat_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def boat_position(store: Store, boat_id: int) -> Record:
    """Bookings, outings, sails, and inspections for one boat."""
    boat = store.get("sailing_boats", boat_id)
    latest = store.latest("sailing_inspections", where={"boat_id": boat_id}, order="checked_at")
    return {
        "boat_id": boat_id,
        "code": boat["code"],
        "boat_class": boat["boat_class"],
        "status": boat["status"],
        "crew_ok_solo": domain.crew_ok(str(boat["boat_class"]), 1),
        "bookings": store.count("sailing_bookings", {"boat_id": boat_id}),
        "booking_fees_cents": store.sum_field(
            "sailing_bookings",
            "fee_cents",
            {"boat_id": boat_id, "status": ("checked_out", "returned")},
        ),
        "outings": store.count("sailing_outings", {"boat_id": boat_id, "status": "recorded"}),
        "distance_nm_x10": store.sum_field(
            "sailing_outings", "distance_nm_x10", {"boat_id": boat_id, "status": "recorded"}
        ),
        "sails": store.count("sailing_sails", {"boat_id": boat_id}),
        "latest_inspection_passed": bool(int(latest["passed"])) if latest else None,
        "active_moorings": store.count(
            "sailing_mooring_assignments", {"boat_id": boat_id, "status": "active"}
        ),
        "race_finishes": store.count("sailing_entries", {"boat_id": boat_id, "status": "finished"}),
    }


def member_position(store: Store, member_id: int) -> Record:
    """Bookings, outings, and race finishes for one member."""
    member = store.get("sailing_members", member_id)
    return {
        "member_id": member_id,
        "name": member["name"],
        "level": member["level"],
        "status": member["status"],
        "bookings": store.count("sailing_bookings", {"member_id": member_id}),
        "outings": store.count("sailing_outings", {"member_id": member_id, "status": "recorded"}),
        "race_finishes": store.count(
            "sailing_entries", {"helm_id": member_id, "status": "finished"}
        ),
    }


def sailing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Boats, races, entries, sails, and moorings in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("boats_by_class", "sailing_boats", "boat_class", domain.BOAT_CLASSES),
                ("boats_by_status", "sailing_boats", "status", domain.BOAT_STATUSES),
                ("members_by_level", "sailing_members", "level", domain.LEVELS),
                ("races_by_class", "sailing_races", "boat_class", domain.BOAT_CLASSES),
                ("races_by_status", "sailing_races", "status", domain.RACE_STATUSES),
                ("entries_by_status", "sailing_entries", "status", domain.ENTRY_STATUSES),
                ("sails_by_kind", "sailing_sails", "kind", domain.SAIL_KINDS),
                ("sails_by_status", "sailing_sails", "status", domain.SAIL_STATUSES),
                ("moorings_by_status", "sailing_moorings", "status", domain.MOORING_STATUSES),
            )
        ),
        "repair_cost_cents": store.sum_field("sailing_repairs", "cost_cents", {}),
        "bookings": window.count("sailing_bookings", "starts_at"),
        "races": window.count("sailing_races", "starts_at"),
        "outings": window.count("sailing_outings", "departed_at", status="recorded"),
        "moorings_assigned": store.count("sailing_mooring_assignments", {"status": "active"}),
    }


def quote_sailing(
    boat_class: str,
    level: str,
    minutes: int,
    course_nm_x10: int,
    elapsed_seconds: int,
    sail_kind: str,
    patch_dm2: int,
) -> Record:
    """Hire fee, corrected time, speed, and patch cost."""
    if boat_class not in domain.BOAT_CLASSES:
        raise ValidationError(
            f"class must be one of {', '.join(domain.BOAT_CLASSES)}: {boat_class!r}"
        )
    return {
        "boat_fee_cents": domain.boat_fee_cents(minutes, boat_class, level),
        "corrected_seconds": domain.corrected_seconds(boat_class, elapsed_seconds),
        "speed_knots_x100": domain.speed_knots_x100(course_nm_x10, elapsed_seconds),
        "patch_cost_cents": domain.patch_cost_cents(sail_kind, patch_dm2),
        "crew_ok_solo": domain.crew_ok(boat_class, 1),
    }
