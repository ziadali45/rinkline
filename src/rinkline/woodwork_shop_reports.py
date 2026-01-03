"""Reports for the woodwork shop: due lists and positions.

Bench bookings due, project and bench positions, the window
summary, and the quote, split from the transactional
services in ``woodwork_shop_services`` so timber reads stay
apart from cutting and finishing."""

from __future__ import annotations

from datetime import datetime

from rinkline.store import Record, Store
from rinkline.woodwork_shop_domain import (
    BENCH_TYPES,
    BOOKING_STATUSES,
    FINISHES,
    LOT_STATUSES,
    PROJECT_STATUSES,
    SKILLS,
    SPECIES,
    TOOL_STATUSES,
    board_feet_x100,
    boards_needed,
    booking_fee_cents,
    booking_minutes,
    finish_ml,
)


def bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked bench sessions starting inside a stated horizon."""
    rows = store.list_due(
        "woodwork_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["bench_code"] = store.get("woodwork_benches", int(row["bench_id"]))["code"]
        row["member_name"] = store.get("woodwork_members", int(row["member_id"]))["name"]
        row["minutes"] = booking_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def project_position(store: Store, project_id: int) -> Record:
    """Timber, moisture, finish, and volume for one project."""
    project = store.get("woodwork_projects", project_id)
    latest = store.latest(
        "woodwork_moisture", where={"project_id": project_id}, order="measured_at"
    )
    return {
        "project_id": project_id,
        "title": project["title"],
        "species": project["species"],
        "status": project["status"],
        "member_name": store.get("woodwork_members", int(project["member_id"]))["name"],
        "board_feet_x100": board_feet_x100(
            int(project["length_mm"]), int(project["width_mm"]), int(project["thickness_mm"])
        ),
        "boards_used": store.sum_field(
            "woodwork_timber_uses", "boards", {"project_id": project_id, "status": "recorded"}
        ),
        "timber_cost_cents": store.sum_field(
            "woodwork_timber_uses",
            "cost_cents",
            {"project_id": project_id, "status": "recorded"},
        ),
        "latest_moisture_bp": latest["moisture_bp"] if latest else None,
        "moisture_ready": bool(int(latest["ready"])) if latest else None,
        "finishes": store.count(
            "woodwork_finishes", {"project_id": project_id, "status": "recorded"}
        ),
        "finish_ml_used": store.sum_field(
            "woodwork_finishes", "ml_used", {"project_id": project_id, "status": "recorded"}
        ),
    }


def bench_position(store: Store, bench_id: int) -> Record:
    """Bookings and fees for one bench."""
    bench = store.get("woodwork_benches", bench_id)
    return {
        "bench_id": bench_id,
        "code": bench["code"],
        "bench_type": bench["bench_type"],
        "status": bench["status"],
        "bookings": store.count("woodwork_bookings", {"bench_id": bench_id}),
        "booking_fees_cents": store.sum_field(
            "woodwork_bookings",
            "fee_cents",
            {"bench_id": bench_id, "status": ("checked_in", "completed")},
        ),
    }


def woodwork_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Benches, timber, projects, bookings, and tools in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("benches_by_type", "woodwork_benches", "bench_type", BENCH_TYPES),
                ("members_by_skill", "woodwork_members", "skill", SKILLS),
                ("timber_by_species", "woodwork_timber_lots", "species", SPECIES),
                ("timber_by_status", "woodwork_timber_lots", "status", LOT_STATUSES),
                ("projects_by_status", "woodwork_projects", "status", PROJECT_STATUSES),
                ("bookings_by_status", "woodwork_bookings", "status", BOOKING_STATUSES),
                ("tools_by_status", "woodwork_tools", "status", TOOL_STATUSES),
                ("finishes_by_kind", "woodwork_finishes", "finish", FINISHES),
            )
        ),
        "boards_left": store.sum_field("woodwork_timber_lots", "boards_left", {}),
        "bookings": window.count("woodwork_bookings", "starts_at"),
        "timber_uses": window.count("woodwork_timber_uses", "used_at", status="recorded"),
    }


def quote_woodwork(
    length_mm: int,
    width_mm: int,
    thickness_mm: int,
    board_length_mm: int,
    board_width_mm: int,
    board_thickness_mm: int,
    skill: str,
    minutes: int,
) -> Record:
    """Board feet, boards needed, and bench fee for a shape."""
    project_mm3 = length_mm * width_mm * thickness_mm
    board_mm3 = board_length_mm * board_width_mm * board_thickness_mm
    return {
        "board_feet_x100": board_feet_x100(length_mm, width_mm, thickness_mm),
        "boards_needed": boards_needed(project_mm3, board_mm3),
        "booking_fee_cents": booking_fee_cents(minutes, skill),
        "finish_ml_one_coat_oil": finish_ml("oil", length_mm * width_mm, 1),
    }
