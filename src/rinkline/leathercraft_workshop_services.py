"""Service layer for the leathercraft workshop: projects at the bench.

Hide-yield arithmetic, validators, and specs live in
``leathercraft_workshop_domain``; this module keeps the
functions that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import leathercraft_workshop_domain as domain
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def book_bench(store: Store, bench_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book a bench; fee follows the member's skill rate."""
    member = store.get("leather_members", member_id)
    fee = domain.bench_fee_cents(domain.bench_minutes(starts_at, ends_at), str(member["skill"]))
    return store.add(
        "leather_bookings",
        fee_cents=fee,
        bench_id=bench_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
    )


def check_in_bench_booking(store: Store, booking_id: int) -> Record:
    """Check a maker in; the bench moves to in use with them."""
    booking = store.get_in("leather_bookings", booking_id, ("booked",), "bench booking")
    with store.transaction():
        row = store.transition("leather_bookings", booking_id, "checked_in")
        bench = store.get("leather_benches", int(booking["bench_id"]))
        if bench["status"] == "available":
            store.transition("leather_benches", int(booking["bench_id"]), "in_use")
    return row


def complete_bench_booking(store: Store, booking_id: int) -> Record:
    """Complete a booking; the bench returns to the available row."""
    booking = store.get_in("leather_bookings", booking_id, ("checked_in",), "bench booking")
    with store.transaction():
        row = store.transition("leather_bookings", booking_id, "completed")
        bench = store.get("leather_benches", int(booking["bench_id"]))
        if bench["status"] == "in_use":
            store.transition("leather_benches", int(booking["bench_id"]), "available")
    return row


def cancel_bench_booking(store: Store, booking_id: int) -> Record:
    """Cancel a bench booking before check-in."""
    return store.transition("leather_bookings", booking_id, "cancelled")


def advance_project(store: Store, project_id: int, target: str) -> Record:
    """Move a project along; finishing needs passed stitching."""
    if target not in domain.PROJECT_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(domain.PROJECT_STATUSES)}")
    if target == "stitching" and not store.count(
        "leather_cuts", {"project_id": project_id, "status": "recorded"}
    ):
        raise ConflictError("project has cut no leather to stitch yet")
    if target == "finished":
        latest = store.latest(
            "leather_stitchings", where={"project_id": project_id}, order="stitched_at"
        )
        if latest is None or not int(latest["passed"]):
            raise ConflictError("project has no passed stitching")
        if not store.count("leather_dyeings", {"project_id": project_id, "status": "recorded"}):
            raise ConflictError("project has no dye applied yet")
    return store.transition("leather_projects", project_id, target)


def cut_leather(store: Store, project_id: int, hide_id: int, area_dm2: int, cut_at: str) -> Record:
    """Cut panels from a hide; stock and cost move together."""
    hide = store.get("leather_hides", hide_id)
    cost = area_dm2 * int(hide["price_cents_per_dm2"])
    with store.transaction():
        row = store.add(
            "leather_cuts",
            project_id=project_id,
            hide_id=hide_id,
            area_dm2=area_dm2,
            cut_at=cut_at,
            cost_cents=cost,
        )
        left = int(hide["area_dm2_left"]) - area_dm2
        drawn = store.patch("leather_hides", hide_id, area_dm2_left=left)
        if left == 0 and hide["status"] in ("available", "low"):
            drawn = store.transition("leather_hides", hide_id, "depleted")
        elif left <= domain.LEATHER_LOW_DM2 and hide["status"] == "available":
            drawn = store.transition("leather_hides", hide_id, "low")
    row["cost_cents"] = cost
    row["area_dm2_left"] = left
    row["hide_status"] = drawn["status"]
    return row


def restock_hide(store: Store, hide_id: int, area_dm2: int) -> Record:
    """Return uncut area to a hide, within its original size."""
    if area_dm2 < 1:
        raise ValidationError("area_dm2 must be positive")
    hide = store.get("leather_hides", hide_id)
    left = int(hide["area_dm2_left"]) + area_dm2
    if left > int(hide["area_dm2_total"]):
        raise ConflictError("restock exceeds the hide's original area")
    with store.transaction():
        row = store.patch("leather_hides", hide_id, area_dm2_left=left)
        if hide["status"] in ("depleted", "low") and left > domain.LEATHER_LOW_DM2:
            row = store.transition("leather_hides", hide_id, "available")
    row["area_dm2_left"] = left
    return row


def record_stitching(
    store: Store,
    project_id: int,
    stitched_at: str,
    stitcher_name: str,
    seam_cm: int,
    stitches_per_cm_x10: int,
) -> Record:
    """Record stitching; count and verdict are derived."""
    project = store.get("leather_projects", project_id)
    passed = domain.stitch_passed(str(project["item"]), stitches_per_cm_x10)
    stitches = domain.stitch_count(seam_cm, stitches_per_cm_x10)
    row = store.add(
        "leather_stitchings",
        project_id=project_id,
        stitched_at=stitched_at,
        stitcher_name=stitcher_name,
        seam_cm=seam_cm,
        stitches_per_cm_x10=stitches_per_cm_x10,
        stitches=stitches,
        passed=1 if passed else 0,
    )
    row["passed"] = passed
    row["thread_mm"] = domain.thread_mm(seam_cm)
    return row


def apply_dye(store: Store, project_id: int, colour: str, coats: int, dyed_at: str) -> Record:
    """Dye a project; volume derives from area and coats."""
    project = store.get("leather_projects", project_id)
    ml = domain.dye_ml(colour, int(project["area_dm2"]), coats)
    row = store.add(
        "leather_dyeings",
        project_id=project_id,
        colour=colour,
        coats=coats,
        dyed_at=dyed_at,
        ml_used=ml,
    )
    row["ml_used"] = ml
    return row


def strop_tool(
    store: Store, tool_id: int, stropped_at: str, stropper_name: str, angle_degrees: int
) -> Record:
    """Strop a tool; a wrong angle damages the edge it meant to save."""
    tool = store.get("leather_tools", tool_id)
    passed = domain.angle_sound(str(tool["kind"]), angle_degrees)
    with store.transaction():
        row = store.add(
            "leather_stroppings",
            tool_id=tool_id,
            stropped_at=stropped_at,
            stropper_name=stropper_name,
            angle_degrees=angle_degrees,
            passed=1 if passed else 0,
        )
        if passed and tool["status"] in ("dull", "damaged"):
            store.transition("leather_tools", tool_id, "sharp")
        if not passed and tool["status"] in ("sharp", "dull"):
            store.transition("leather_tools", tool_id, "damaged")
    row["tool_status"] = store.get("leather_tools", tool_id)["status"]
    return row


def use_thread(
    store: Store, project_id: int, thread_lot_id: int, metres: int, used_at: str
) -> Record:
    """Draw waxed thread for a seam; stock and cost move together."""
    lot = store.get("leather_thread_lots", thread_lot_id)
    cost = metres * int(lot["price_cents_per_metre"])
    with store.transaction():
        row = store.add(
            "leather_thread_uses",
            project_id=project_id,
            thread_lot_id=thread_lot_id,
            metres=metres,
            used_at=used_at,
            cost_cents=cost,
        )
        left = int(lot["metres_left"]) - metres
        drawn = store.patch("leather_thread_lots", thread_lot_id, metres_left=left)
        if left == 0 and lot["status"] in ("available", "low"):
            drawn = store.transition("leather_thread_lots", thread_lot_id, "depleted")
        elif left <= 10 and lot["status"] == "available":
            drawn = store.transition("leather_thread_lots", thread_lot_id, "low")
    row["cost_cents"] = cost
    row["metres_left"] = left
    row["lot_status"] = drawn["status"]
    return row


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
