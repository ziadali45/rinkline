"""Reports for the sauna: overdue faults and position.

Faults past their repair horizon, cabin position, the
window summary, and the quote, split from the transactional
services in ``sauna_services`` so oversight reads stay
apart from bookings and check-ins."""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.sauna_domain import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.sauna_domain import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.sauna_domain import _cabin as _cabin
from rinkline.sauna_domain import heat_band as heat_band
from rinkline.sauna_domain import max_exposure_minutes as max_exposure_minutes
from rinkline.sauna_domain import sauna_blocks as sauna_blocks
from rinkline.sauna_domain import sauna_fee_cents as sauna_fee_cents
from rinkline.store import Record, Store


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
