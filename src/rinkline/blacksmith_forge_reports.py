"""Reports for the blacksmith forge: due and positions.

Hearth bookings due, project and hearth positions, the
window summary, and the quote, split from the transactional
services in ``blacksmith_forge_services`` so forge reads
stay apart from quenching and dressing tools."""

from __future__ import annotations

from datetime import datetime

from rinkline import blacksmith_forge_domain as domain
from rinkline.store import Record, Store


def hearth_bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked hearth sessions starting inside a stated horizon."""
    rows = store.list_due(
        "forge_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["hearth_code"] = store.get("forge_hearths", int(row["hearth_id"]))["code"]
        row["member_name"] = store.get("forge_members", int(row["member_id"]))["name"]
        row["minutes"] = domain.hearth_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def project_position(store: Store, project_id: int) -> Record:
    """Steel, quenches, and grind loss for one project."""
    project = store.get("forge_projects", project_id)
    bars = store.sum_field(
        "forge_steel_uses", "bars", {"project_id": project_id, "status": "recorded"}
    )
    latest = store.latest("forge_quenches", where={"project_id": project_id}, order="quenched_at")
    return {
        "project_id": project_id,
        "title": project["title"],
        "kind": project["kind"],
        "grade": project["grade"],
        "carbon_bp": domain.carbon_bp(str(project["grade"])),
        "status": project["status"],
        "member_name": store.get("forge_members", int(project["member_id"]))["name"],
        "bars_used": bars,
        "steel_cost_cents": store.sum_field(
            "forge_steel_uses", "cost_cents", {"project_id": project_id, "status": "recorded"}
        ),
        "quenches": store.count("forge_quenches", {"project_id": project_id, "status": "recorded"}),
        "latest_quench_passed": bool(int(latest["passed"])) if latest else None,
        "latest_hardness_hrc_x10": latest["hardness_hrc_x10"] if latest else None,
    }


def hearth_position(store: Store, hearth_id: int) -> Record:
    """Bookings and fees for one hearth."""
    hearth = store.get("forge_hearths", hearth_id)
    return {
        "hearth_id": hearth_id,
        "code": hearth["code"],
        "kind": hearth["kind"],
        "status": hearth["status"],
        "bookings": store.count("forge_bookings", {"hearth_id": hearth_id}),
        "booking_fees_cents": store.sum_field(
            "forge_bookings",
            "fee_cents",
            {"hearth_id": hearth_id, "status": ("checked_in", "completed")},
        ),
    }


def forge_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hearths, steel, projects, bookings, and tools in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("hearths_by_kind", "forge_hearths", "kind", domain.HEARTH_KINDS),
                ("members_by_skill", "forge_members", "skill", domain.FORGE_SKILLS),
                ("steel_by_grade", "forge_steel_lots", "grade", domain.STEEL_GRADES),
                ("steel_by_status", "forge_steel_lots", "status", domain.FORGE_LOT_STATUSES),
                ("projects_by_kind", "forge_projects", "kind", domain.PROJECT_KINDS),
                ("projects_by_status", "forge_projects", "status", domain.PROJECT_STATUSES),
                ("tools_by_kind", "forge_tools", "kind", domain.TOOL_KINDS),
                ("tools_by_status", "forge_tools", "status", domain.FORGE_TOOL_STATUSES),
                ("quenches_by_medium", "forge_quenches", "medium", domain.QUENCH_MEDIA),
            )
        ),
        "bars_left": store.sum_field("forge_steel_lots", "bars_left", {}),
        "coal_kg_left": store.sum_field("forge_coal_lots", "kg_left", {}),
        "bookings": window.count("forge_bookings", "starts_at"),
        "steel_uses": window.count("forge_steel_uses", "used_at", status="recorded"),
        "quenches": window.count("forge_quenches", "quenched_at", status="recorded"),
        "coal_burns": window.count("forge_coal_burns", "burned_at", status="recorded"),
        "coal_cost_cents": store.sum_field("forge_coal_burns", "cost_cents", {}),
        "steel_cost_cents": store.sum_field("forge_steel_uses", "cost_cents", {}),
        "coal_burned_kg": store.sum_field("forge_coal_burns", "kg", {}),
    }


def quote_forge(
    grade: str,
    bars: int,
    price_cents_per_bar: int,
    forged_grams: int,
    finished_grams: int,
    temper_temp_c: int,
    skill: str,
    hearth_kind: str,
    minutes: int,
) -> Record:
    """Steel cost, grind loss, temper colour, and booking fee."""
    return {
        "carbon_bp": domain.carbon_bp(grade),
        "steel_cost_cents": domain.steel_cost_cents(bars, price_cents_per_bar),
        "grind_loss_bp": domain.grind_loss_bp(forged_grams, finished_grams),
        "temper_colour": domain.temper_colour(temper_temp_c),
        "hearth_fee_cents": domain.hearth_fee_cents(minutes, skill, hearth_kind),
    }
