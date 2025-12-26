"""Service layer for the blacksmith forge: projects at the anvil.

Temper arithmetic, validators, and specs live in
``blacksmith_forge_domain``; this module keeps the functions
that read and write through the store.
Reports live in ``blacksmith_forge_reports``.
"""

from __future__ import annotations

from rinkline import blacksmith_forge_domain as domain
from rinkline.blacksmith_forge_reports import forge_summary as forge_summary
from rinkline.blacksmith_forge_reports import hearth_bookings_due as hearth_bookings_due
from rinkline.blacksmith_forge_reports import hearth_position as hearth_position
from rinkline.blacksmith_forge_reports import project_position as project_position
from rinkline.blacksmith_forge_reports import quote_forge as quote_forge
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def book_hearth(
    store: Store, hearth_id: int, member_id: int, starts_at: str, ends_at: str
) -> Record:
    """Book hearth time; fee follows skill and fuel kind."""
    hearth = store.get("forge_hearths", hearth_id)
    member = store.get("forge_members", member_id)
    fee = domain.hearth_fee_cents(
        domain.hearth_minutes(starts_at, ends_at), str(member["skill"]), str(hearth["kind"])
    )
    return store.add(
        "forge_bookings",
        hearth_id=hearth_id,
        member_id=member_id,
        starts_at=starts_at,
        fee_cents=fee,
        ends_at=ends_at,
    )


def check_in_hearth_booking(store: Store, booking_id: int) -> Record:
    """Check a smith in; the hearth must already be lit."""
    booking = store.get_in("forge_bookings", booking_id, ("booked",), "hearth booking")
    hearth = store.get("forge_hearths", int(booking["hearth_id"]))
    if hearth["status"] != "lit":
        raise ConflictError(f"hearth is {hearth['status']}, not lit")
    return store.transition("forge_bookings", booking_id, "checked_in")


def complete_hearth_booking(store: Store, booking_id: int) -> Record:
    """Complete a hearth booking after check-in."""
    store.get_in("forge_bookings", booking_id, ("checked_in",), "hearth booking")
    return store.transition("forge_bookings", booking_id, "completed")


def cancel_hearth_booking(store: Store, booking_id: int) -> Record:
    """Cancel a hearth booking before check-in."""
    return store.transition("forge_bookings", booking_id, "cancelled")


def advance_project(store: Store, project_id: int, target: str) -> Record:
    """Move a project along; finishing needs a passed quench."""
    if target not in domain.PROJECT_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(domain.PROJECT_STATUSES)}")
    if target == "grinding" and not store.count(
        "forge_steel_uses", {"project_id": project_id, "status": "recorded"}
    ):
        raise ConflictError("project has drawn no steel to grind yet")
    if target == "finished":
        latest = store.latest(
            "forge_quenches", where={"project_id": project_id}, order="quenched_at"
        )
        if latest is None or not int(latest["passed"]):
            raise ConflictError("project has no passed quench")
    return store.transition("forge_projects", project_id, target)


def use_steel(store: Store, project_id: int, steel_lot_id: int, bars: int, used_at: str) -> Record:
    """Draw bars for a project; stock and cost move together."""
    lot = store.get("forge_steel_lots", steel_lot_id)
    cost = domain.steel_cost_cents(bars, int(lot["price_cents_per_bar"]))
    with store.transaction():
        row = store.add(
            "forge_steel_uses",
            project_id=project_id,
            steel_lot_id=steel_lot_id,
            bars=bars,
            used_at=used_at,
            cost_cents=cost,
        )
        left = int(lot["bars_left"]) - bars
        drawn = store.patch("forge_steel_lots", steel_lot_id, bars_left=left)
        if left == 0 and lot["status"] in ("available", "low"):
            drawn = store.transition("forge_steel_lots", steel_lot_id, "depleted")
        elif left <= domain.FORGE_LOW_BARS and lot["status"] == "available":
            drawn = store.transition("forge_steel_lots", steel_lot_id, "low")
    row["cost_cents"] = cost
    row["bars_left"] = left
    row["lot_status"] = drawn["status"]
    row["grams_drawn"] = bars * int(lot["bar_weight_grams"])
    return row


def restock_steel(store: Store, steel_lot_id: int, bars: int) -> Record:
    """Add bars back to a lot, within its original count."""
    if bars < 1:
        raise ValidationError("bars must be positive")
    lot = store.get("forge_steel_lots", steel_lot_id)
    left = int(lot["bars_left"]) + bars
    if left > int(lot["bars_total"]):
        raise ConflictError("restock exceeds the lot's original bar count")
    with store.transaction():
        row = store.patch("forge_steel_lots", steel_lot_id, bars_left=left)
        if lot["status"] in ("depleted", "low") and left > domain.FORGE_LOW_BARS:
            row = store.transition("forge_steel_lots", steel_lot_id, "available")
    row["bars_left"] = left
    return row


def burn_coal(store: Store, coal_lot_id: int, kg: int, burned_at: str) -> Record:
    """Burn coal from a lot; the burn is recorded as it draws."""
    if kg < 1:
        raise ValidationError("kg must be positive")
    lot = store.get("forge_coal_lots", coal_lot_id)
    if kg > int(lot["kg_left"]):
        raise ConflictError(f"coal lot holds {lot['kg_left']} kg")
    cost = kg * int(lot["price_cents_per_kg"])
    with store.transaction():
        row = store.add(
            "forge_coal_burns",
            coal_lot_id=coal_lot_id,
            kg=kg,
            burned_at=burned_at,
            cost_cents=cost,
        )
        left = int(lot["kg_left"]) - kg
        drawn = store.patch("forge_coal_lots", coal_lot_id, kg_left=left)
        if left == 0 and lot["status"] in ("available", "low"):
            drawn = store.transition("forge_coal_lots", coal_lot_id, "depleted")
        elif left <= 50 and lot["status"] == "available":
            drawn = store.transition("forge_coal_lots", coal_lot_id, "low")
    row["kg_left"] = left
    row["cost_cents"] = cost
    row["lot_status"] = drawn["status"]
    return row


def record_quench(
    store: Store,
    project_id: int,
    quenched_at: str,
    smith_name: str,
    medium: str,
    temp_c: int,
    hardness_hrc_x10: int,
) -> Record:
    """Record a quench; the verdict is derived, not typed."""
    project = store.get("forge_projects", project_id)
    passed = domain.quench_passed(str(project["grade"]), medium, temp_c, hardness_hrc_x10)
    row = store.add(
        "forge_quenches",
        project_id=project_id,
        quenched_at=quenched_at,
        smith_name=smith_name,
        medium=medium,
        temp_c=temp_c,
        hardness_hrc_x10=hardness_hrc_x10,
        passed=1 if passed else 0,
    )
    row["passed"] = passed
    row["carbon_bp"] = domain.carbon_bp(str(project["grade"]))
    return row


def dress_tool(
    store: Store, tool_id: int, dressed_at: str, dresser_name: str, flatness_um: int
) -> Record:
    """Dress a tool face; a dished face sidelines the tool."""
    tool = store.get("forge_tools", tool_id)
    passed = domain.face_sound(str(tool["kind"]), flatness_um)
    with store.transaction():
        row = store.add(
            "forge_dressings",
            tool_id=tool_id,
            dressed_at=dressed_at,
            dresser_name=dresser_name,
            flatness_um=flatness_um,
            passed=1 if passed else 0,
        )
        if passed and tool["status"] in ("damaged", "dressed"):
            store.transition("forge_tools", tool_id, "ready")
        if not passed and tool["status"] in ("ready", "dressed"):
            store.transition("forge_tools", tool_id, "damaged")
    row["tool_status"] = store.get("forge_tools", tool_id)["status"]
    return row
