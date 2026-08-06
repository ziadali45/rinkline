"""Service layer for creche: transactional domain logic.

Constants, pure rules, validators, and specs live in
``creche_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here. Bookings, ratio checks, pickups, and guardian history run here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.creche_domain import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CHILD_SPEC,
    CHILDREN_PER_STAFF,
    INCIDENT_KINDS,
    INCIDENT_SPEC,
    LATE_PICKUP_GRACE_MINUTES,
    MAX_BOOKING_MINUTES,
    MIN_BOOKING_MINUTES,
    RATIO_SPEC,
    ROOM_SPEC,
    SPECS,
    UNDER_TWO_PER_STAFF,
    _overlapping_bookings,
    _room,
    age_months,
    fee_cents,
    refund_cents,
    staff_needed,
)
from rinkline.dates import minutes_between, parse_ts
from rinkline.store import Record, Store

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CHILDREN_PER_STAFF",
    "CHILD_SPEC",
    "INCIDENT_KINDS",
    "INCIDENT_SPEC",
    "LATE_PICKUP_GRACE_MINUTES",
    "MAX_BOOKING_MINUTES",
    "MIN_BOOKING_MINUTES",
    "RATIO_SPEC",
    "ROOM_SPEC",
    "SPECS",
    "UNDER_TWO_PER_STAFF",
    "age_months",
    "book_place",
    "cancel_booking",
    "close_incident",
    "creche_summary",
    "fee_cents",
    "guardian_history",
    "overdue_pickups",
    "quote_place",
    "record_ratio_check",
    "refund_cents",
    "register_child",
    "room_position",
    "staff_needed",
)


def register_child(
    store: Store,
    room_id: int,
    child_name: str,
    guardian_name: str,
    guardian_email: str,
    date_of_birth: str,
    registered_at: str,
    allergy_note: str,
) -> Record:
    """Register a child; the age band is checked in the transaction."""
    row = store.add(
        "creche_children",
        room_id=room_id,
        child_name=child_name,
        guardian_name=guardian_name,
        guardian_email=guardian_email,
        date_of_birth=date_of_birth,
        registered_at=registered_at,
        allergy_note=allergy_note,
    )
    row["age_months"] = age_months(date_of_birth, registered_at)
    return row


def book_place(store: Store, child_id: int, starts_at: str, ends_at: str, booked_at: str) -> Record:
    """Book a place; capacity, age, and fee are computed, not trusted."""
    child = store.get("creche_children", child_id)
    room = _room(store, int(child["room_id"]))
    minutes = int(minutes_between(parse_ts(starts_at), parse_ts(ends_at)))
    row = store.add(
        "creche_bookings",
        child_id=child_id,
        starts_at=starts_at,
        ends_at=ends_at,
        minutes=minutes,
        fee_cents=fee_cents(int(room["hourly_cents"]), minutes),
        booked_at=booked_at,
    )
    row["room_label"] = room["label"]
    row["places_left"] = int(room["capacity"]) - _overlapping_bookings(
        store, int(room["id"]), parse_ts(starts_at), parse_ts(ends_at)
    )
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("creche_bookings", booking_id, ("booked",), "booking")
    refund = refund_cents(int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("creche_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["fee_cents"]) - refund
    return row


def record_ratio_check(
    store: Store,
    room_id: int,
    checked_at: str,
    checker_name: str,
    children_present: int,
    under_two_present: int,
    staff_present: int,
) -> Record:
    """Record a ratio check; pass or fail derives from the ratio rule."""
    needed = staff_needed(children_present, under_two_present)
    row = store.add(
        "creche_ratio_checks",
        room_id=room_id,
        checked_at=checked_at,
        checker_name=checker_name,
        children_present=children_present,
        under_two_present=under_two_present,
        staff_present=staff_present,
        passed=1 if staff_present >= needed else 0,
    )
    row["staff_needed"] = needed
    return row


def close_incident(store: Store, incident_id: int, guardian_notified_at: str) -> Record:
    """Close an incident only with the guardian notification stamped."""
    parse_ts(guardian_notified_at, "guardian_notified_at")
    return store.transition(
        "creche_incidents",
        incident_id,
        "closed",
        {"guardian_notified_at": guardian_notified_at},
    )


def overdue_pickups(store: Store, at: datetime) -> list[Record]:
    """Checked-in children still here past the grace minutes."""
    rows: list[Record] = []
    bookings = store.list("creche_bookings", where={"status": "checked_in"}, order="ends_at")
    # Only the checked-in bookings' children are loaded, by id set,
    # never the whole register to name a handful of late pickups.
    children = store.get_many("creche_children", [int(row["child_id"]) for row in bookings])
    for booking in bookings:
        due = parse_ts(str(booking["ends_at"])) + timedelta(minutes=LATE_PICKUP_GRACE_MINUTES)
        if at <= due:
            continue
        child = children[int(booking["child_id"])]
        rows.append(
            {
                "booking_id": booking["id"],
                "child_name": child["child_name"],
                "guardian_name": child["guardian_name"],
                "ends_at": booking["ends_at"],
                "minutes_late": int((at - parse_ts(str(booking["ends_at"]))).total_seconds() // 60),
            }
        )
    return rows


def room_position(store: Store, room_id: int) -> Record:
    """Children, bookings, ratio failures, and money for one room."""
    room = _room(store, room_id)
    children = store.list("creche_children", where={"room_id": room_id})
    # Every figure aggregates in SQL over this room's children
    # (an empty room binds an empty IN set, matching nothing);
    # no booking or incident row loads to be counted here.
    child_ids = tuple(int(row["id"]) for row in children)
    live = {"child_id": child_ids, "status": ("booked", "checked_in", "completed")}
    checks = {"room_id": room_id, "status": "recorded"}
    return {
        "room_id": room_id,
        "label": room["label"],
        "capacity": room["capacity"],
        "children_registered": commands.count_where(children, "status", "registered"),
        "bookings": store.count("creche_bookings", {"child_id": child_ids}),
        "fees_cents": store.sum_field("creche_bookings", "fee_cents", live),
        "refunded_cents": store.sum_field(
            "creche_bookings", "refunded_cents", {"child_id": child_ids}
        ),
        "ratio_checks": store.count("creche_ratio_checks", checks),
        "ratio_failures": store.count("creche_ratio_checks", {**checks, "passed": 0}),
        "incidents_open": store.count(
            "creche_incidents", {"child_id": child_ids, "status": "open"}
        ),
    }


def creche_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, fees, refunds, and incidents over a window."""
    window = store.window(start, end)
    live = {"status": ("booked", "checked_in", "completed")}
    return {
        "bookings": window.count("creche_bookings", "starts_at"),
        "bookings_by_status": window.groups(
            "creche_bookings", "status", BOOKING_STATUSES, "starts_at"
        ),
        "child_minutes": window.total("creche_bookings", "minutes", "starts_at", **live),
        "fees_cents": window.total("creche_bookings", "fee_cents", "starts_at", **live),
        "refunded_cents": window.total("creche_bookings", "refunded_cents", "starts_at"),
        "incidents": window.count("creche_incidents", "occurred_at"),
        "incidents_by_kind": window.groups(
            "creche_incidents", "kind", INCIDENT_KINDS, "occurred_at"
        ),
        "ratio_failures": window.count("creche_ratio_checks", "checked_at", passed=0),
    }


def quote_place(hourly_cents: int, minutes: int, children_present: int) -> Record:
    """Fee and staffing for a hypothetical place (viewer-safe)."""
    return {
        "minutes": minutes,
        "fee_cents": fee_cents(hourly_cents, minutes),
        "children_present": children_present,
        "staff_needed": staff_needed(children_present, 0),
    }


def guardian_history(store: Store, guardian_email: str) -> list[Record]:
    """One guardian's children and bookings, oldest booking first."""
    # The guardian match folds case in SQL and the bookings are
    # bounded to those children; neither register loads whole.
    children = store.list_lower("creche_children", "guardian_email", guardian_email)
    names = {int(row["id"]): row["child_name"] for row in children}
    rows: list[Record] = []
    bookings = store.list("creche_bookings", where={"child_id": tuple(names)}, order="starts_at")
    for booking in bookings:
        rows.append(
            {
                "booking_id": booking["id"],
                "child_name": names[int(booking["child_id"])],
                "starts_at": booking["starts_at"],
                "status": booking["status"],
                "fee_cents": booking["fee_cents"],
                "refunded_cents": booking["refunded_cents"],
            }
        )
    return rows
