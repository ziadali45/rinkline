"""Service layer for sensory_room: transactional domain logic.

Constants, pure rules, validators, and specs live in
``sensory_room_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here. Room bookings, cleaning, and readings run here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.sensory_room_domain import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CHANGEOVER_MINUTES,
    CLEANING_INTERVAL_DAYS,
    CLEANING_METHODS,
    CLEANING_SPEC,
    EQUIPMENT_KINDS,
    EQUIPMENT_SPEC,
    READING_SPEC,
    ROOM_SPEC,
    SPECS,
    _room,
    cleaning_due_at,
    reading_passes,
    refund_cents,
    session_fee_cents,
)
from rinkline.store import (
    Record,
    Store,
)

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CHANGEOVER_MINUTES",
    "CLEANING_INTERVAL_DAYS",
    "CLEANING_METHODS",
    "CLEANING_SPEC",
    "EQUIPMENT_KINDS",
    "EQUIPMENT_SPEC",
    "READING_SPEC",
    "ROOM_SPEC",
    "SPECS",
    "book_session",
    "cancel_booking",
    "cleaning_due_at",
    "cleaning_due_list",
    "equipment_history",
    "quote_session",
    "reading_passes",
    "record_cleaning",
    "record_reading",
    "refund_cents",
    "room_position",
    "sensory_summary",
    "session_fee_cents",
)


def book_session(
    store: Store,
    room_id: int,
    booker_name: str,
    booker_email: str,
    starts_at: str,
    party_size: int,
    booked_at: str,
) -> Record:
    """Book a session; the end derives from the room's session length."""
    room = _room(store, room_id)
    ends = parse_ts(starts_at, "starts_at") + timedelta(minutes=int(room["session_minutes"]))
    row = store.add(
        "sensory_bookings",
        room_id=room_id,
        booker_name=booker_name,
        booker_email=booker_email,
        starts_at=starts_at,
        ends_at=ends.strftime("%Y-%m-%dT%H:%M:%SZ"),
        party_size=party_size,
        fee_cents=session_fee_cents(int(room["price_cents"]), party_size, int(room["capacity"])),
        booked_at=booked_at,
    )
    row["room_label"] = room["label"]
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("sensory_bookings", booking_id, ("booked",), "booking")
    refund = refund_cents(int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("sensory_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["fee_cents"]) - refund
    return row


def record_cleaning(
    store: Store, equipment_id: int, cleaned_at: str, method: str, cleaner_name: str
) -> Record:
    """Record a clean and advance the equipment's cleaning clock."""
    with store.transaction():
        row = store.add(
            "sensory_cleanings",
            equipment_id=equipment_id,
            cleaned_at=cleaned_at,
            method=method,
            cleaner_name=cleaner_name,
        )
        store.patch("sensory_equipment", equipment_id, last_cleaned_at=cleaned_at)
    row["next_due_at"] = cleaning_due_at(cleaned_at)
    return row


def record_reading(
    store: Store, room_id: int, read_at: str, decibels: int, lux: int, reader_name: str
) -> Record:
    """Record sound and light; pass or fail derives from the ceilings."""
    room = _room(store, room_id)
    passed = reading_passes(decibels, lux, int(room["max_decibels"]), int(room["max_lux"]))
    row = store.add(
        "sensory_readings",
        room_id=room_id,
        read_at=read_at,
        decibels=decibels,
        lux=lux,
        passed=1 if passed else 0,
        reader_name=reader_name,
    )
    row["room_label"] = room["label"]
    return row


def cleaning_due_list(store: Store, at: datetime) -> list[Record]:
    """Equipment past its cleaning clock at an explicit date."""
    rows: list[Record] = []
    for item in store.list("sensory_equipment", where={"status": "in_service"}, order="code"):
        due = cleaning_due_at(str(item["last_cleaned_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": item["code"],
                    "kind": item["kind"],
                    "room_id": item["room_id"],
                    "last_cleaned_at": item["last_cleaned_at"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def room_position(store: Store, room_id: int) -> Record:
    """Bookings, money, equipment, and calm readings for one room."""
    room = _room(store, room_id)
    bookings = store.list("sensory_bookings", where={"room_id": room_id})
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    equipment = store.list("sensory_equipment", where={"room_id": room_id})
    readings = store.list("sensory_readings", where={"room_id": room_id, "status": "recorded"})
    return {
        "room_id": room_id,
        "label": room["label"],
        "capacity": room["capacity"],
        "bookings": len(bookings),
        "visitors": commands.total_cents(live, "party_size"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "equipment_in_service": commands.count_where(equipment, "status", "in_service"),
        "readings": len(readings),
        "readings_failed": sum(1 for row in readings if not int(row["passed"])),
    }


def sensory_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, visitors, refunds, and failed readings over a window."""
    bookings = store.between("sensory_bookings", "starts_at", start, end)
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    readings = store.between("sensory_readings", "read_at", start, end)
    cleanings = store.between("sensory_cleanings", "cleaned_at", start, end)
    return {
        "bookings": len(bookings),
        "bookings_by_status": commands.counts_by(bookings, "status", BOOKING_STATUSES),
        "visitors": commands.total_cents(live, "party_size"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "readings_failed": sum(
            1 for row in readings if row["status"] == "recorded" and not int(row["passed"])
        ),
        "cleanings": len([row for row in cleanings if row["status"] == "recorded"]),
    }


def quote_session(price_cents: int, party_size: int, capacity: int) -> Record:
    """Flat fee and headroom for a party (viewer-safe)."""
    return {
        "party_size": party_size,
        "capacity": capacity,
        "places_left": capacity - party_size,
        "fee_cents": session_fee_cents(price_cents, party_size, capacity),
        "changeover_minutes": CHANGEOVER_MINUTES,
    }


def equipment_history(store: Store, equipment_id: int) -> list[Record]:
    """One item's cleaning record, oldest clean first."""
    equipment = store.get("sensory_equipment", equipment_id)
    rows: list[Record] = []
    cleanings = store.list(
        "sensory_cleanings",
        where={"equipment_id": equipment_id, "status": "recorded"},
        order="cleaned_at",
    )
    for cleaning in cleanings:
        rows.append(
            {
                "code": equipment["code"],
                "kind": equipment["kind"],
                "cleaned_at": cleaning["cleaned_at"],
                "method": cleaning["method"],
                "cleaner_name": cleaning["cleaner_name"],
                "next_due_at": cleaning_due_at(str(cleaning["cleaned_at"])),
            }
        )
    return rows
