"""Service layer for the sailing club: boats on the water.

Handicap arithmetic, validators, and specs live in
``sailing_club_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import sailing_club_domain as domain
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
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
