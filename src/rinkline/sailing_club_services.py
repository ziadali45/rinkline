"""Service layer for the sailing club: boats on the water.

Handicap arithmetic, validators, and specs live in
``sailing_club_domain``; this module keeps the functions that
read and write through the store.
Reports live in ``sailing_club_reports``.
"""

from __future__ import annotations

from rinkline import sailing_club_domain as domain
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError
from rinkline.sailing_club_reports import boat_bookings_due as boat_bookings_due
from rinkline.sailing_club_reports import boat_position as boat_position
from rinkline.sailing_club_reports import member_position as member_position
from rinkline.sailing_club_reports import quote_sailing as quote_sailing
from rinkline.sailing_club_reports import sailing_summary as sailing_summary
from rinkline.store import Record, Store


def book_boat(
    store: Store,
    boat_id: int,
    member_id: int,
    starts_at: str,
    ends_at: str,
    crew: int,
) -> Record:
    """Book a boat; fee follows class and skipper level."""
    boat = store.get("sailing_boats", boat_id)
    member = store.get("sailing_members", member_id)
    fee = domain.boat_fee_cents(
        domain.boat_minutes(starts_at, ends_at), str(boat["boat_class"]), str(member["level"])
    )
    return store.add(
        "sailing_bookings",
        boat_id=boat_id,
        member_id=member_id,
        starts_at=starts_at,
        crew=crew,
        ends_at=ends_at,
        fee_cents=fee,
    )


def check_out_booking(store: Store, booking_id: int) -> Record:
    """Check a boat out; its latest rig inspection must pass."""
    booking = store.get_in("sailing_bookings", booking_id, ("booked",), "boat booking")
    latest = store.latest(
        "sailing_inspections", where={"boat_id": int(booking["boat_id"])}, order="checked_at"
    )
    if latest is not None and not int(latest["passed"]):
        raise ConflictError("boat's latest rig inspection failed")
    return store.transition("sailing_bookings", booking_id, "checked_out")


def return_booking(store: Store, booking_id: int) -> Record:
    """Return a checked-out boat to the pontoon."""
    store.get_in("sailing_bookings", booking_id, ("checked_out",), "boat booking")
    return store.transition("sailing_bookings", booking_id, "returned")


def cancel_boat_booking(store: Store, booking_id: int) -> Record:
    """Cancel a boat booking before check-out."""
    return store.transition("sailing_bookings", booking_id, "cancelled")


def record_outing(
    store: Store,
    boat_id: int,
    member_id: int,
    departed_at: str,
    returned_at: str,
    distance_nm_x10: int,
) -> Record:
    """Log an outing; average speed derives from the window."""
    store.get("sailing_boats", boat_id)
    store.get("sailing_members", member_id)
    departed = parse_ts(departed_at, "departed_at")
    returned = parse_ts(returned_at, "returned_at")
    require_order(departed, returned, "outing")
    seconds = int((returned - departed).total_seconds())
    row = store.add(
        "sailing_outings",
        boat_id=boat_id,
        member_id=member_id,
        departed_at=departed_at,
        returned_at=returned_at,
        distance_nm_x10=distance_nm_x10,
    )
    row["speed_knots_x100"] = domain.speed_knots_x100(distance_nm_x10, seconds) if seconds else 0
    return row


def finish_entry(store: Store, entry_id: int, elapsed_seconds: int) -> Record:
    """Finish a race entry; corrected time is derived."""
    entry = store.get_in("sailing_entries", entry_id, ("entered",), "race entry")
    race = store.get("sailing_races", int(entry["race_id"]))
    if race["status"] != "scheduled":
        raise ConflictError(f"race is {race['status']}")
    corrected = domain.corrected_seconds(str(race["boat_class"]), elapsed_seconds)
    with store.transaction():
        store.patch(
            "sailing_entries",
            entry_id,
            elapsed_seconds=elapsed_seconds,
            corrected_seconds=corrected,
        )
        row = store.transition("sailing_entries", entry_id, "finished")
    row["corrected_seconds"] = corrected
    row["speed_knots_x100"] = domain.speed_knots_x100(int(race["course_nm_x10"]), elapsed_seconds)
    return row


def retire_entry(store: Store, entry_id: int) -> Record:
    """Retire an entry from its race."""
    store.get_in("sailing_entries", entry_id, ("entered",), "race entry")
    return store.transition("sailing_entries", entry_id, "retired")


def sail_race(store: Store, race_id: int) -> Record:
    """Mark a race sailed once every entry is settled."""
    store.get_in("sailing_races", race_id, ("scheduled",), "race")
    unsettled = store.count("sailing_entries", {"race_id": race_id, "status": "entered"})
    if unsettled:
        raise ConflictError(f"race still has {unsettled} unsettled entries")
    if not store.count("sailing_entries", {"race_id": race_id, "status": "finished"}):
        raise ConflictError("race has no finishers to sail")
    return store.transition("sailing_races", race_id, "sailed")


def race_results(store: Store, race_id: int) -> list[Record]:
    """Finishers in corrected-time order with series points."""
    race = store.get("sailing_races", race_id)
    rows = store.list(
        "sailing_entries",
        where={"race_id": race_id, "status": "finished"},
        order="corrected_seconds",
        limit=200,
    )
    for place, row in enumerate(rows, start=1):
        row["place"] = place
        row["points"] = domain.place_points(place)
        row["boat_code"] = store.get("sailing_boats", int(row["boat_id"]))["code"]
        row["helm_name"] = store.get("sailing_members", int(row["helm_id"]))["name"]
        row["course_nm_x10"] = race["course_nm_x10"]
    return rows


def inspect_boat(
    store: Store, boat_id: int, checked_at: str, checker_name: str, rig_tension_bp: int
) -> Record:
    """Measure rig tension; a failed rig sends the boat to repair."""
    boat = store.get("sailing_boats", boat_id)
    passed = domain.rig_ok(rig_tension_bp)
    with store.transaction():
        row = store.add(
            "sailing_inspections",
            boat_id=boat_id,
            checked_at=checked_at,
            checker_name=checker_name,
            rig_tension_bp=rig_tension_bp,
            passed=1 if passed else 0,
        )
        if passed and boat["status"] == "maintenance":
            store.transition("sailing_boats", boat_id, "ready")
        if not passed and boat["status"] == "ready":
            store.transition("sailing_boats", boat_id, "maintenance")
    row["boat_status"] = store.get("sailing_boats", boat_id)["status"]
    return row


def repair_sail(
    store: Store, sail_id: int, repaired_at: str, repairer_name: str, patch_dm2: int
) -> Record:
    """Patch a sail; cost derives from cloth kind and area."""
    sail = store.get("sailing_sails", sail_id)
    cost = domain.patch_cost_cents(str(sail["kind"]), patch_dm2)
    with store.transaction():
        row = store.add(
            "sailing_repairs",
            sail_id=sail_id,
            repaired_at=repaired_at,
            repairer_name=repairer_name,
            patch_dm2=patch_dm2,
            cost_cents=cost,
        )
        if sail["status"] == "repair":
            store.transition("sailing_sails", sail_id, "in_use")
    row["cost_cents"] = cost
    row["sail_status"] = store.get("sailing_sails", sail_id)["status"]
    return row


def assign_mooring(store: Store, mooring_id: int, boat_id: int, assigned_at: str) -> Record:
    """Assign a free mooring; the mooring turns occupied with it."""
    with store.transaction():
        row = store.add(
            "sailing_mooring_assignments",
            mooring_id=mooring_id,
            boat_id=boat_id,
            assigned_at=assigned_at,
        )
        store.transition("sailing_moorings", mooring_id, "occupied")
    row["mooring_status"] = store.get("sailing_moorings", mooring_id)["status"]
    return row


def release_mooring(store: Store, assignment_id: int) -> Record:
    """Release a mooring assignment; the mooring frees with it."""
    assignment = store.get_in(
        "sailing_mooring_assignments", assignment_id, ("active",), "mooring assignment"
    )
    with store.transaction():
        row = store.transition("sailing_mooring_assignments", assignment_id, "released")
        mooring = store.get("sailing_moorings", int(assignment["mooring_id"]))
        if mooring["status"] == "occupied":
            store.transition("sailing_moorings", int(assignment["mooring_id"]), "free")
    row["mooring_status"] = store.get("sailing_moorings", int(assignment["mooring_id"]))["status"]
    return row
