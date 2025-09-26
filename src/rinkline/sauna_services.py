"""Service layer for the sauna: transactional domain logic.

Constants, pure rules, validators, and specs live in
``sauna_domain``; this module keeps the functions that read and
write through the store and re-exports the domain names existing
callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sauna_domain import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.sauna_domain import BOOKING_SPEC as BOOKING_SPEC
from rinkline.sauna_domain import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.sauna_domain import CABIN_KINDS as CABIN_KINDS
from rinkline.sauna_domain import CABIN_SPEC as CABIN_SPEC
from rinkline.sauna_domain import CLEANING_FRESH_MINUTES as CLEANING_FRESH_MINUTES
from rinkline.sauna_domain import CLEANING_SPEC as CLEANING_SPEC
from rinkline.sauna_domain import FAULT_KINDS as FAULT_KINDS
from rinkline.sauna_domain import FAULT_SIDELINE_SEVERITY as FAULT_SIDELINE_SEVERITY
from rinkline.sauna_domain import FAULT_SPEC as FAULT_SPEC
from rinkline.sauna_domain import FAULT_STATUSES as FAULT_STATUSES
from rinkline.sauna_domain import HEAT_BANDS as HEAT_BANDS
from rinkline.sauna_domain import INCIDENT_KINDS as INCIDENT_KINDS
from rinkline.sauna_domain import INCIDENT_SPEC as INCIDENT_SPEC
from rinkline.sauna_domain import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.sauna_domain import PRIVATE_UPLIFT_BASIS_POINTS as PRIVATE_UPLIFT_BASIS_POINTS
from rinkline.sauna_domain import READING_FRESH_MINUTES as READING_FRESH_MINUTES
from rinkline.sauna_domain import READING_SPEC as READING_SPEC
from rinkline.sauna_domain import SPECS as SPECS
from rinkline.sauna_domain import _cabin as _cabin
from rinkline.sauna_domain import cleaning_ml as cleaning_ml
from rinkline.sauna_domain import cooldown_until as cooldown_until
from rinkline.sauna_domain import heat_band as heat_band
from rinkline.sauna_domain import max_exposure_minutes as max_exposure_minutes
from rinkline.sauna_domain import reading_passes as reading_passes
from rinkline.sauna_domain import sauna_blocks as sauna_blocks
from rinkline.sauna_domain import sauna_fee_cents as sauna_fee_cents
from rinkline.sauna_domain import sauna_refund_cents as sauna_refund_cents
from rinkline.sauna_domain import tenths_from_celsius as tenths_from_celsius
from rinkline.store import Record, Store


def book_sauna(
    store: Store,
    cabin_id: int,
    guest_name: str,
    guest_email: str,
    starts_at: str,
    ends_at: str,
    guests: int,
    private: bool,
) -> Record:
    """Book guests into a cabin; fee and capacity counted live."""
    cabin = _cabin(store, cabin_id)
    fee = sauna_fee_cents(int(cabin["block_cents"]), starts_at, ends_at, guests, private)
    row = store.add(
        "sauna_bookings",
        cabin_id=cabin_id,
        guest_name=guest_name,
        guest_email=guest_email,
        starts_at=starts_at,
        ends_at=ends_at,
        guests=guests,
        private=1 if private else 0,
        fee_cents=fee,
    )
    row["cabin_code"] = cabin["code"]
    row["blocks"] = sauna_blocks(starts_at, ends_at)
    return row


def cancel_sauna_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("sauna_bookings", booking_id, ("booked",), "sauna booking")
    refund = sauna_refund_cents(int(booking["paid_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("sauna_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["paid_cents"]) - refund
    return row


def record_reading(
    store: Store,
    cabin_id: int,
    read_at: str,
    tenths_c: int,
    humidity_basis_points: int,
    reader_name: str,
) -> Record:
    """Record heat and humidity; dangerous heat sidelines the cabin."""
    cabin = _cabin(store, cabin_id)
    passed = reading_passes(str(cabin["kind"]), tenths_c, humidity_basis_points)
    _low, high_c, _low_h, _high_h = heat_band(str(cabin["kind"]))
    with store.transaction():
        row = store.add(
            "sauna_readings",
            cabin_id=cabin_id,
            read_at=read_at,
            tenths_c=tenths_c,
            humidity_basis_points=humidity_basis_points,
            passed=1 if passed else 0,
            reader_name=reader_name,
        )
        row["cabin_sidelined"] = False
        if tenths_c > high_c + 100 and cabin["status"] == "in_service":
            store.transition("sauna_cabins", cabin_id, "out_of_service")
            row["cabin_sidelined"] = True
    row["max_exposure_minutes"] = max_exposure_minutes(min(tenths_c, 1_100))
    return row


def record_cleaning(store: Store, cabin_id: int, cleaned_at: str, cleaner_name: str) -> Record:
    """Record a clean; sanitiser volume derives from the cabin."""
    cabin = _cabin(store, cabin_id)
    row = store.add(
        "sauna_cleanings",
        cabin_id=cabin_id,
        cleaned_at=cleaned_at,
        cleaner_name=cleaner_name,
        chemical_ml=cleaning_ml(int(cabin["capacity"]), str(cabin["kind"])),
    )
    row["cabin_code"] = cabin["code"]
    return row


def check_in_sauna(store: Store, booking_id: int, at: str) -> Record:
    """Check guests in; fresh reading and cleaning are both demanded."""
    booking = store.get_in("sauna_bookings", booking_id, ("booked",), "sauna booking")
    cabin = _cabin(store, int(booking["cabin_id"]))
    if cabin["status"] != "in_service":
        raise ConflictError(f"cabin {cabin['code']!r} is {cabin['status']}")
    moment = parse_ts(at, "at")
    starts = parse_ts(str(booking["starts_at"]))
    if moment > parse_ts(str(booking["ends_at"])):
        raise ValidationError("check-in lands before the booking ends")
    readings = store.list(
        "sauna_readings",
        where={"cabin_id": cabin["id"], "status": "recorded", "passed": 1},
        order="read_at",
    )
    fresh_reading = any(
        starts - timedelta(minutes=READING_FRESH_MINUTES) <= parse_ts(str(row["read_at"])) <= starts
        for row in readings
    )
    if not fresh_reading:
        raise ConflictError("no fresh passed heat reading for this cabin")
    cleanings = store.list(
        "sauna_cleanings", where={"cabin_id": cabin["id"], "status": "recorded"}, order="cleaned_at"
    )
    fresh_cleaning = any(
        starts - timedelta(minutes=CLEANING_FRESH_MINUTES)
        <= parse_ts(str(row["cleaned_at"]))
        <= starts
        for row in cleanings
    )
    if not fresh_cleaning:
        raise ConflictError("no fresh cleaning recorded for this cabin")
    row = store.transition("sauna_bookings", booking_id, "checked_in")
    row["cabin_kind"] = cabin["kind"]
    return row


def report_fault(
    store: Store, cabin_id: int, reported_at: str, fault: str, severity: int
) -> Record:
    """Report a fault; a severe one takes the cabin out of service."""
    cabin = _cabin(store, cabin_id)
    with store.transaction():
        row = store.add(
            "sauna_faults",
            cabin_id=cabin_id,
            reported_at=reported_at,
            fault=fault,
            severity=severity,
        )
        row["cabin_sidelined"] = False
        if severity >= FAULT_SIDELINE_SEVERITY and cabin["status"] == "in_service":
            store.transition("sauna_cabins", cabin_id, "out_of_service")
            row["cabin_sidelined"] = True
    return row


def resolve_fault(store: Store, fault_id: int, cost_cents: int) -> Record:
    """Close a fault; the cabin returns when no severe fault stands."""
    fault = store.get_in("sauna_faults", fault_id, ("open", "in_progress"), "sauna fault")
    cabin = _cabin(store, int(fault["cabin_id"]))
    with store.transaction():
        row = store.transition("sauna_faults", fault_id, "done", {"cost_cents": cost_cents})
        standing = store.count(
            "sauna_faults",
            {"cabin_id": cabin["id"], "status": ("open", "in_progress")},
        )
        row["cabin_returned"] = False
        if standing == 0 and cabin["status"] == "out_of_service":
            store.transition("sauna_cabins", int(cabin["id"]), "in_service")
            row["cabin_returned"] = True
    return row


def record_incident(
    store: Store,
    booking_id: int,
    occurred_at: str,
    kind: str,
    minutes_in: int,
    ambulance: bool,
    handled_by: str,
) -> Record:
    """Record an incident; an ambulance ends the session at once."""
    booking = store.get("sauna_bookings", booking_id)
    with store.transaction():
        row = store.add(
            "sauna_incidents",
            booking_id=booking_id,
            occurred_at=occurred_at,
            kind=kind,
            minutes_in=minutes_in,
            ambulance=1 if ambulance else 0,
            handled_by=handled_by,
        )
        row["session_ended"] = False
        if ambulance and booking["status"] == "checked_in":
            store.transition("sauna_bookings", booking_id, "completed")
            row["session_ended"] = True
    return row


def faults_overdue(store: Store, at: datetime, older_than_days: int) -> list[Record]:
    """Open faults reported before a stated age, oldest first in SQL."""
    if not 0 <= older_than_days <= 365:
        raise ValidationError("older_than_days must be 0-365")
    cutoff = format_ts(at - timedelta(days=older_than_days))
    rows = store.list_compared(
        "sauna_faults",
        "reported_at",
        "<",
        cutoff,
        where={"status": ("open", "in_progress")},
        order="reported_at",
    )
    for row in rows:
        row["age_days"] = (at - parse_ts(str(row["reported_at"]))).days
    return rows


def cabin_position(store: Store, cabin_id: int) -> Record:
    """Bookings, money, readings, faults, and incidents for one cabin."""
    cabin = _cabin(store, cabin_id)
    bookings = store.list("sauna_bookings", where={"cabin_id": cabin_id})
    booking_ids = {int(row["id"]) for row in bookings}
    incidents = [
        row
        for row in store.list("sauna_incidents", where={"status": "recorded"})
        if int(row["booking_id"]) in booking_ids
    ]
    latest = store.latest(
        "sauna_readings", where={"cabin_id": cabin_id, "status": "recorded"}, order="read_at"
    )
    return {
        "cabin_id": cabin_id,
        "code": cabin["code"],
        "kind": cabin["kind"],
        "status": cabin["status"],
        "capacity": cabin["capacity"],
        "bookings_by_status": store.group_counts(
            "sauna_bookings", "status", where={"cabin_id": cabin_id}, choices=BOOKING_STATUSES
        ),
        "guests_booked": sum(
            int(row["guests"]) for row in bookings if row["status"] != "cancelled"
        ),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "reading_failures": store.count(
            "sauna_readings", {"cabin_id": cabin_id, "status": "recorded", "passed": 0}
        ),
        "latest_tenths_c": latest["tenths_c"] if latest else None,
        "open_faults": store.count(
            "sauna_faults", {"cabin_id": cabin_id, "status": ("open", "in_progress")}
        ),
        "fault_cost_cents": store.sum_field(
            "sauna_faults", "cost_cents", {"cabin_id": cabin_id, "status": "done"}
        ),
        "incidents": len(incidents),
        "ambulances": sum(1 for row in incidents if int(row["ambulance"])),
    }


def sauna_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, guests, money, and safety records over a window."""
    window = store.window(start, end)
    bookings = window.rows("sauna_bookings", "starts_at")
    live = [row for row in bookings if row["status"] != "cancelled"]
    return {
        "bookings": len(bookings),
        "guests": sum(int(row["guests"]) for row in live),
        "private_hires": sum(1 for row in live if int(row["private"])),
        "fees_cents": sum(int(row["fee_cents"]) for row in live),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "readings": window.count("sauna_readings", "read_at", status="recorded"),
        "reading_failures": window.count("sauna_readings", "read_at", status="recorded", passed=0),
        "cleanings": window.count("sauna_cleanings", "cleaned_at", status="recorded"),
        "chemical_ml": window.total(
            "sauna_cleanings", "chemical_ml", "cleaned_at", status="recorded"
        ),
        "incidents": window.count("sauna_incidents", "occurred_at", status="recorded"),
        "cabins_in_service": store.count("sauna_cabins", {"status": "in_service"}),
    }


def quote_sauna(
    block_cents: int, starts_at: str, ends_at: str, guests: int, private: bool, kind: str
) -> Record:
    """Fee, blocks, and heat band for a party shape (viewer-safe)."""
    low_c, high_c, low_h, high_h = heat_band(kind)
    return {
        "fee_cents": sauna_fee_cents(block_cents, starts_at, ends_at, guests, private),
        "blocks": sauna_blocks(starts_at, ends_at),
        "block_minutes": BLOCK_MINUTES,
        "tenths_c_band": [low_c, high_c],
        "humidity_basis_points_band": [low_h, high_h],
        "max_exposure_minutes": max_exposure_minutes(high_c),
    }
