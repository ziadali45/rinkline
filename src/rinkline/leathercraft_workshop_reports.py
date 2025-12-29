"""Reports for the leathercraft workshop: due and positions.

Bench bookings due, project and bench positions, the window
summary, and the quote, split from the transactional
services in ``leathercraft_workshop_services`` so bench
reads stay apart from cutting, dyeing, and stitching."""

from __future__ import annotations

from datetime import datetime

from rinkline import leathercraft_workshop_domain as domain
from rinkline.store import Record, Store


def bench_bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked bench sessions starting inside a stated horizon."""
    rows = store.list_due(
        "leather_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["bench_code"] = store.get("leather_benches", int(row["bench_id"]))["code"]
        row["member_name"] = store.get("leather_members", int(row["member_id"]))["name"]
        row["minutes"] = domain.bench_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def project_position(store: Store, project_id: int) -> Record:
    """Cuts, stitching, dye, and yield for one project."""
    project = store.get("leather_projects", project_id)
    latest = store.latest(
        "leather_stitchings", where={"project_id": project_id}, order="stitched_at"
    )
    return {
        "project_id": project_id,
        "title": project["title"],
        "item": project["item"],
        "species": project["species"],
        "status": project["status"],
        "member_name": store.get("leather_members", int(project["member_id"]))["name"],
        "area_dm2": project["area_dm2"],
        "cut_dm2": store.sum_field(
            "leather_cuts", "area_dm2", {"project_id": project_id, "status": "recorded"}
        ),
        "leather_cost_cents": store.sum_field(
            "leather_cuts", "cost_cents", {"project_id": project_id, "status": "recorded"}
        ),
        "stitches": store.sum_field(
            "leather_stitchings", "stitches", {"project_id": project_id, "status": "recorded"}
        ),
        "latest_stitching_passed": bool(int(latest["passed"])) if latest else None,
        "dye_ml_used": store.sum_field(
            "leather_dyeings", "ml_used", {"project_id": project_id, "status": "recorded"}
        ),
        "thread_mm_needed": domain.thread_mm(int(project["seam_cm"])),
        "thread_metres_used": store.sum_field(
            "leather_thread_uses", "metres", {"project_id": project_id, "status": "recorded"}
        ),
        "thread_cost_cents": store.sum_field(
            "leather_thread_uses", "cost_cents", {"project_id": project_id, "status": "recorded"}
        ),
    }


def bench_position(store: Store, bench_id: int) -> Record:
    """Bookings and fees for one bench."""
    bench = store.get("leather_benches", bench_id)
    return {
        "bench_id": bench_id,
        "code": bench["code"],
        "kind": bench["kind"],
        "status": bench["status"],
        "bookings": store.count("leather_bookings", {"bench_id": bench_id}),
        "booking_fees_cents": store.sum_field(
            "leather_bookings",
            "fee_cents",
            {"bench_id": bench_id, "status": ("checked_in", "completed")},
        ),
    }


def leather_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Benches, hides, projects, bookings, and tools in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("benches_by_kind", "leather_benches", "kind", domain.BENCH_KINDS),
                ("members_by_skill", "leather_members", "skill", domain.LEATHER_SKILLS),
                ("hides_by_species", "leather_hides", "species", domain.HIDE_SPECIES),
                ("hides_by_status", "leather_hides", "status", domain.LEATHER_HIDE_STATUSES),
                ("projects_by_item", "leather_projects", "item", domain.ITEM_KINDS),
                ("projects_by_status", "leather_projects", "status", domain.PROJECT_STATUSES),
                ("tools_by_kind", "leather_tools", "kind", domain.TOOL_KINDS),
                ("tools_by_status", "leather_tools", "status", domain.LEATHER_TOOL_STATUSES),
                ("dyeings_by_colour", "leather_dyeings", "colour", domain.DYE_COLOURS),
            )
        ),
        "area_dm2_left": store.sum_field("leather_hides", "area_dm2_left", {}),
        "bookings": window.count("leather_bookings", "starts_at"),
        "cuts": window.count("leather_cuts", "cut_at", status="recorded"),
        "stitchings": window.count("leather_stitchings", "stitched_at", status="recorded"),
        "thread_uses": window.count("leather_thread_uses", "used_at", status="recorded"),
        "thread_metres_left": store.sum_field("leather_thread_lots", "metres_left", {}),
    }


def quote_leather(
    species: str,
    hide_dm2: int,
    project_dm2: int,
    seam_cm: int,
    stitches_per_cm_x10: int,
    colour: str,
    coats: int,
    skill: str,
    minutes: int,
) -> Record:
    """Usable area, hides, stitches, thread, dye, and fee."""
    return {
        "usable_dm2_per_hide": domain.usable_dm2(species, hide_dm2),
        "hides_needed": domain.hides_needed(species, hide_dm2, project_dm2),
        "stitches": domain.stitch_count(seam_cm, stitches_per_cm_x10),
        "thread_mm": domain.thread_mm(seam_cm),
        "dye_ml": domain.dye_ml(colour, project_dm2, coats),
        "bench_fee_cents": domain.bench_fee_cents(minutes, skill),
    }
