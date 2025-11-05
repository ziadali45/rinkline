"""Service layer for the textile studio: transactional logic.

Constants, pure weaving rules, validators, and specs live in
``textile_studio_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.textile_studio_domain import (
    BOOKING_STATUSES,
    FIBRES,
    LOOM_KINDS,
    LOOM_STATUSES,
    LOW_YARN_GRAMS,
    MEMBER_TIERS,
    PROJECT_STATUSES,
    YARN_STATUSES,
    booking_fee_cents,
    booking_minutes,
    dye_ratio_bp,
    shrinkage_bp,
    tension_passes,
    warp_ends,
    yarn_cost_cents,
    yarn_needed_grams,
)


def book_loom(store: Store, loom_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book a loom; fee, loom clash, and member clash checked live."""
    member = store.get("textile_members", member_id)
    minutes = booking_minutes(starts_at, ends_at)
    fee = booking_fee_cents(minutes, str(member["tier"]))
    row = store.add(
        "textile_bookings",
        loom_id=loom_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
        fee_cents=fee,
    )
    row["fee_cents"] = fee
    row["minutes"] = minutes
    row["member_name"] = member["name"]
    return row


def check_in_booking(store: Store, booking_id: int) -> Record:
    """Check a weaver in; the loom moves to in use with them."""
    booking = store.get_in("textile_bookings", booking_id, ("booked",), "loom booking")
    with store.transaction():
        row = store.transition("textile_bookings", booking_id, "checked_in")
        loom = store.get("textile_looms", int(booking["loom_id"]))
        if loom["status"] == "available":
            store.transition("textile_looms", int(booking["loom_id"]), "in_use")
    return row


def complete_booking(store: Store, booking_id: int) -> Record:
    """Complete a booking; the loom returns to the available row."""
    booking = store.get_in("textile_bookings", booking_id, ("checked_in",), "loom booking")
    with store.transaction():
        row = store.transition("textile_bookings", booking_id, "completed")
        loom = store.get("textile_looms", int(booking["loom_id"]))
        if loom["status"] == "in_use":
            store.transition("textile_looms", int(booking["loom_id"]), "available")
    return row


def cancel_booking(store: Store, booking_id: int) -> Record:
    """Cancel a loom booking before check-in."""
    return store.transition("textile_bookings", booking_id, "cancelled")


def _draw_yarn(store: Store, yarn_lot_id: int, grams: int) -> Record:
    """Draw grams from a lot, flagging low and depleted states."""
    lot = store.get("textile_yarn_lots", yarn_lot_id)
    left = int(lot["grams_left"]) - grams
    if left < 0:
        raise ConflictError(f"yarn lot holds {lot['grams_left']} g, not {grams} g")
    row = store.patch("textile_yarn_lots", yarn_lot_id, grams_left=left)
    if left == 0 and lot["status"] in ("available", "low"):
        row = store.transition("textile_yarn_lots", yarn_lot_id, "depleted")
    elif left <= LOW_YARN_GRAMS and lot["status"] == "available":
        row = store.transition("textile_yarn_lots", yarn_lot_id, "low")
    row["grams_left"] = left
    return row


def use_yarn(store: Store, yarn_lot_id: int, project_id: int, used_at: str, grams: int) -> Record:
    """Use yarn on a project; stock and cost move together."""
    lot = store.get("textile_yarn_lots", yarn_lot_id)
    cost = yarn_cost_cents(grams, int(lot["price_cents_per_100g"]))
    with store.transaction():
        row = store.add(
            "textile_yarn_uses",
            yarn_lot_id=yarn_lot_id,
            project_id=project_id,
            used_at=used_at,
            grams=grams,
            cost_cents=cost,
        )
        drawn = _draw_yarn(store, yarn_lot_id, grams)
    row["cost_cents"] = cost
    row["grams_left"] = drawn["grams_left"]
    row["lot_status"] = drawn["status"]
    return row


def dye_batch(
    store: Store,
    yarn_lot_id: int,
    dyed_at: str,
    dyer_name: str,
    grams: int,
    dye_grams: int,
    shade: str,
) -> Record:
    """Dye a yarn quantity; ratio range and stock checked live."""
    ratio = dye_ratio_bp(dye_grams, grams)
    with store.transaction():
        row = store.add(
            "textile_dye_batches",
            yarn_lot_id=yarn_lot_id,
            dyed_at=dyed_at,
            dyer_name=dyer_name,
            grams=grams,
            dye_grams=dye_grams,
            dye_bp=ratio,
            shade=shade,
        )
        drawn = _draw_yarn(store, yarn_lot_id, grams)
    row["dye_bp"] = ratio
    row["grams_left"] = drawn["grams_left"]
    return row


def inspect_loom(
    store: Store, loom_id: int, checked_at: str, checker_name: str, tension_bp: int
) -> Record:
    """Inspect warp tension; a failure sidelines the loom."""
    passed = tension_passes(tension_bp)
    loom = store.get("textile_looms", loom_id)
    with store.transaction():
        row = store.add(
            "textile_inspections",
            loom_id=loom_id,
            checked_at=checked_at,
            checker_name=checker_name,
            tension_bp=tension_bp,
            passed=1 if passed else 0,
        )
        if not passed and loom["status"] in ("available", "in_use"):
            store.transition("textile_looms", loom_id, "under_repair")
        if passed and loom["status"] == "under_repair":
            store.transition("textile_looms", loom_id, "available")
    row["passed"] = 1 if passed else 0
    row["loom_status"] = store.get("textile_looms", loom_id)["status"]
    return row


def advance_project(store: Store, project_id: int, target: str) -> Record:
    """Move a project along warped, weaving, finishing, completed."""
    if target not in PROJECT_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(PROJECT_STATUSES)}")
    return store.transition("textile_projects", project_id, target)


def restock_yarn(store: Store, yarn_lot_id: int, grams: int) -> Record:
    """Add grams back to a lot; a depleted lot returns to stock."""
    if grams < 1:
        raise ValidationError("grams must be positive")
    lot = store.get("textile_yarn_lots", yarn_lot_id)
    left = int(lot["grams_left"]) + grams
    if left > int(lot["grams_total"]):
        raise ConflictError("restock exceeds the lot's original weight")
    with store.transaction():
        row = store.patch("textile_yarn_lots", yarn_lot_id, grams_left=left)
        if lot["status"] in ("depleted", "low") and left > LOW_YARN_GRAMS:
            row = store.transition("textile_yarn_lots", yarn_lot_id, "available")
    row["grams_left"] = left
    return row


def bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked loom sessions starting inside a stated horizon."""
    rows = store.list_due(
        "textile_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["loom_code"] = store.get("textile_looms", int(row["loom_id"]))["code"]
        row["member_name"] = store.get("textile_members", int(row["member_id"]))["name"]
        row["minutes"] = booking_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def loom_position(store: Store, loom_id: int) -> Record:
    """Projects, bookings, fees, and inspections for one loom."""
    loom = store.get("textile_looms", loom_id)
    inspections = store.list(
        "textile_inspections", where={"loom_id": loom_id, "status": "recorded"}
    )
    return {
        "loom_id": loom_id,
        "code": loom["code"],
        "kind": loom["kind"],
        "width_cm": loom["width_cm"],
        "status": loom["status"],
        "projects": store.count("textile_projects", {"loom_id": loom_id}),
        "projects_live": store.count(
            "textile_projects",
            {"loom_id": loom_id, "status": ("warped", "weaving", "finishing")},
        ),
        "bookings": store.count("textile_bookings", {"loom_id": loom_id}),
        "booking_fees_cents": store.sum_field(
            "textile_bookings",
            "fee_cents",
            {"loom_id": loom_id, "status": ("checked_in", "completed")},
        ),
        "inspections": len(inspections),
        "inspections_passed": sum(int(row["passed"]) for row in inspections),
    }


def project_position(store: Store, project_id: int) -> Record:
    """Warp ends, yarn used, and cost for one weaving project."""
    project = store.get("textile_projects", project_id)
    return {
        "project_id": project_id,
        "title": project["title"],
        "status": project["status"],
        "member_name": store.get("textile_members", int(project["member_id"]))["name"],
        "loom_code": store.get("textile_looms", int(project["loom_id"]))["code"],
        "warp_ends": warp_ends(int(project["width_cm"]), int(project["sett_per_cm"])),
        "yarn_used_grams": store.sum_field(
            "textile_yarn_uses", "grams", {"project_id": project_id, "status": "recorded"}
        ),
        "yarn_cost_cents": store.sum_field(
            "textile_yarn_uses", "cost_cents", {"project_id": project_id, "status": "recorded"}
        ),
        "yarn_needed_grams": yarn_needed_grams(
            int(project["warp_cm"]), int(project["width_cm"]), int(project["sett_per_cm"]), 2
        ),
    }


def textile_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Looms, yarn, bookings, dye, and inspections in a window."""
    window = store.window(start, end)
    return {
        "looms_by_kind": store.group_counts("textile_looms", "kind", choices=LOOM_KINDS),
        "looms_by_status": store.group_counts("textile_looms", "status", choices=LOOM_STATUSES),
        "yarn_by_fibre": store.group_counts("textile_yarn_lots", "fibre", choices=FIBRES),
        "yarn_by_status": store.group_counts("textile_yarn_lots", "status", choices=YARN_STATUSES),
        "yarn_left_grams": store.sum_field("textile_yarn_lots", "grams_left", {}),
        "members_by_tier": store.group_counts("textile_members", "tier", choices=MEMBER_TIERS),
        "projects_by_status": store.group_counts(
            "textile_projects", "status", choices=PROJECT_STATUSES
        ),
        "bookings": window.count("textile_bookings", "starts_at"),
        "bookings_by_status": store.group_counts(
            "textile_bookings", "status", choices=BOOKING_STATUSES
        ),
        "dye_batches": window.count("textile_dye_batches", "dyed_at", status="recorded"),
        "inspections": window.count("textile_inspections", "checked_at", status="recorded"),
        "yarn_used_grams": window.total("textile_yarn_uses", "grams", "used_at", status="recorded"),
    }


def quote_textile(
    width_cm: int, warp_cm: int, sett_per_cm: int, grams_per_metre: int, minutes: int
) -> Record:
    """Warp ends, yarn needed, shrinkage, and hire fee for a shape."""
    return {
        "warp_ends": warp_ends(width_cm, sett_per_cm),
        "yarn_needed_grams": yarn_needed_grams(warp_cm, width_cm, sett_per_cm, grams_per_metre),
        "shrinkage_bp": shrinkage_bp(width_cm, width_cm * 9 // 10),
        "booking_fee_cents": booking_fee_cents(minutes, "member"),
        "dye_bp": dye_ratio_bp(20, 1_000),
    }
