"""Service layer for the woodwork shop: projects at the bench.

Board-foot arithmetic, validators, and specs live in
``woodwork_shop_domain``; this module keeps the functions that
read and write through the store.
Reports live in ``woodwork_shop_reports``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.woodwork_shop_domain import (
    FINISH_DRYING_HOURS,
    LOW_BOARDS,
    PROJECT_STATUSES,
    angle_ok,
    booking_fee_cents,
    booking_minutes,
    finish_ml,
    moisture_ready,
)
from rinkline.woodwork_shop_reports import bench_position as bench_position
from rinkline.woodwork_shop_reports import bookings_due as bookings_due
from rinkline.woodwork_shop_reports import project_position as project_position
from rinkline.woodwork_shop_reports import quote_woodwork as quote_woodwork
from rinkline.woodwork_shop_reports import woodwork_summary as woodwork_summary


def book_bench(store: Store, bench_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book a bench; fee follows the member's skill rate."""
    member = store.get("woodwork_members", member_id)
    fee = booking_fee_cents(booking_minutes(starts_at, ends_at), str(member["skill"]))
    row = store.add(
        "woodwork_bookings",
        bench_id=bench_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
        fee_cents=fee,
    )
    return row


def check_in_booking(store: Store, booking_id: int) -> Record:
    """Check a maker in; the bench moves to in use with them."""
    booking = store.get_in("woodwork_bookings", booking_id, ("booked",), "bench booking")
    with store.transaction():
        row = store.transition("woodwork_bookings", booking_id, "checked_in")
        bench = store.get("woodwork_benches", int(booking["bench_id"]))
        if bench["status"] == "available":
            store.transition("woodwork_benches", int(booking["bench_id"]), "in_use")
    return row


def complete_booking(store: Store, booking_id: int) -> Record:
    """Complete a booking; the bench returns to the available row."""
    booking = store.get_in("woodwork_bookings", booking_id, ("checked_in",), "bench booking")
    with store.transaction():
        row = store.transition("woodwork_bookings", booking_id, "completed")
        bench = store.get("woodwork_benches", int(booking["bench_id"]))
        if bench["status"] == "in_use":
            store.transition("woodwork_benches", int(booking["bench_id"]), "available")
    return row


def cancel_booking(store: Store, booking_id: int) -> Record:
    """Cancel a bench booking before check-in."""
    return store.transition("woodwork_bookings", booking_id, "cancelled")


def advance_project(store: Store, project_id: int, target: str) -> Record:
    """Move a project along its stages; completion needs a finish."""
    if target not in PROJECT_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(PROJECT_STATUSES)}")
    if target == "completed" and not store.count(
        "woodwork_finishes", {"project_id": project_id, "status": "recorded"}
    ):
        raise ConflictError("project has no finish applied yet")
    if target == "milling":
        latest = store.latest(
            "woodwork_moisture", where={"project_id": project_id}, order="measured_at"
        )
        if latest is not None and not int(latest["ready"]):
            raise ConflictError("latest moisture reading is outside the workable band")
    return store.transition("woodwork_projects", project_id, target)


def use_timber(
    store: Store, project_id: int, timber_lot_id: int, boards: int, used_at: str
) -> Record:
    """Draw boards for a project; stock and cost move together."""
    lot = store.get("woodwork_timber_lots", timber_lot_id)
    cost = boards * int(lot["price_cents_per_board"])
    with store.transaction():
        row = store.add(
            "woodwork_timber_uses",
            project_id=project_id,
            timber_lot_id=timber_lot_id,
            boards=boards,
            used_at=used_at,
            cost_cents=cost,
        )
        left = int(lot["boards_left"]) - boards
        drawn = store.patch("woodwork_timber_lots", timber_lot_id, boards_left=left)
        if left == 0 and lot["status"] in ("available", "low"):
            drawn = store.transition("woodwork_timber_lots", timber_lot_id, "depleted")
        elif left <= LOW_BOARDS and lot["status"] == "available":
            drawn = store.transition("woodwork_timber_lots", timber_lot_id, "low")
    row["cost_cents"] = cost
    row["boards_left"] = left
    row["lot_status"] = drawn["status"]
    return row


def restock_timber(store: Store, timber_lot_id: int, boards: int) -> Record:
    """Add boards back to a lot, within its original count."""
    if boards < 1:
        raise ValidationError("boards must be positive")
    lot = store.get("woodwork_timber_lots", timber_lot_id)
    left = int(lot["boards_left"]) + boards
    if left > int(lot["boards_total"]):
        raise ConflictError("restock exceeds the lot's original board count")
    with store.transaction():
        row = store.patch("woodwork_timber_lots", timber_lot_id, boards_left=left)
        if lot["status"] in ("depleted", "low") and left > LOW_BOARDS:
            row = store.transition("woodwork_timber_lots", timber_lot_id, "available")
    row["boards_left"] = left
    return row


def sharpen_tool(
    store: Store, tool_id: int, sharpened_at: str, sharpener_name: str, angle_degrees: int
) -> Record:
    """Hone a tool; a wrong angle quarantines it for regrinding."""
    tool = store.get("woodwork_tools", tool_id)
    passed = angle_ok(str(tool["kind"]), angle_degrees)
    with store.transaction():
        row = store.add(
            "woodwork_sharpenings",
            tool_id=tool_id,
            sharpened_at=sharpened_at,
            sharpener_name=sharpener_name,
            angle_degrees=angle_degrees,
            passed=1 if passed else 0,
        )
        if passed and tool["status"] in ("dull", "quarantined"):
            store.transition("woodwork_tools", tool_id, "sharp")
        if not passed and tool["status"] in ("sharp", "dull"):
            store.transition("woodwork_tools", tool_id, "quarantined")
    row["tool_status"] = store.get("woodwork_tools", tool_id)["status"]
    return row


def record_moisture(store: Store, project_id: int, measured_at: str, moisture_bp: int) -> Record:
    """Record a moisture reading; readiness is derived, not typed."""
    ready = moisture_ready(moisture_bp)
    row = store.add(
        "woodwork_moisture",
        project_id=project_id,
        measured_at=measured_at,
        moisture_bp=moisture_bp,
        ready=1 if ready else 0,
    )
    row["ready"] = ready
    return row


def apply_finish(store: Store, project_id: int, finish: str, coats: int, applied_at: str) -> Record:
    """Apply a finish; volume and next-coat time are derived."""
    project = store.get("woodwork_projects", project_id)
    area = int(project["length_mm"]) * int(project["width_mm"])
    ml = finish_ml(finish, area, coats)
    row = store.add(
        "woodwork_finishes",
        project_id=project_id,
        finish=finish,
        coats=coats,
        applied_at=applied_at,
        ml_used=ml,
    )
    row["next_coat_at"] = format_ts(
        parse_ts(applied_at, "applied_at") + timedelta(hours=FINISH_DRYING_HOURS[finish])
    )
    return row
