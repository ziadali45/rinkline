"""Service layer for archery: transactional domain logic.

Constants, pure rules, validators, and specs live in
``archery_domain``; this module keeps the functions that read and
write through the store and re-exports the domain names existing
callers import from here.
Reports live in ``archery_reports``.
"""

from __future__ import annotations

from rinkline.archery_domain import ARCHERS_PER_LANE as ARCHERS_PER_LANE
from rinkline.archery_domain import BOOKING_SPEC as BOOKING_SPEC
from rinkline.archery_domain import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.archery_domain import BOW_INSPECTION_DAYS as BOW_INSPECTION_DAYS
from rinkline.archery_domain import BOW_KINDS as BOW_KINDS
from rinkline.archery_domain import BOW_SPEC as BOW_SPEC
from rinkline.archery_domain import BOW_STATUSES as BOW_STATUSES
from rinkline.archery_domain import DISTANCE_SURCHARGE_CENTS_PER_M as DISTANCE_SURCHARGE_CENTS_PER_M
from rinkline.archery_domain import END_SPEC as END_SPEC
from rinkline.archery_domain import HANDICAP_BASIS_POINTS as HANDICAP_BASIS_POINTS
from rinkline.archery_domain import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.archery_domain import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.archery_domain import RANGE_SPEC as RANGE_SPEC
from rinkline.archery_domain import SESSION_SPEC as SESSION_SPEC
from rinkline.archery_domain import SESSION_STATUSES as SESSION_STATUSES
from rinkline.archery_domain import SPECS as SPECS
from rinkline.archery_domain import STRING_WEAR_LIMIT_BASIS_POINTS as STRING_WEAR_LIMIT_BASIS_POINTS
from rinkline.archery_domain import _range as _range
from rinkline.archery_domain import archery_refund_cents as archery_refund_cents
from rinkline.archery_domain import basis_points as basis_points
from rinkline.archery_domain import bow_inspection_due_at as bow_inspection_due_at
from rinkline.archery_domain import end_max_points as end_max_points
from rinkline.archery_domain import grams_from_kg as grams_from_kg
from rinkline.archery_domain import handicap_points as handicap_points
from rinkline.archery_domain import score_basis_points as score_basis_points
from rinkline.archery_domain import score_class as score_class
from rinkline.archery_domain import session_fee_cents as session_fee_cents
from rinkline.archery_reports import archery_summary as archery_summary
from rinkline.archery_reports import bows_due as bows_due
from rinkline.archery_reports import leaderboard as leaderboard
from rinkline.archery_reports import quote_archery as quote_archery
from rinkline.archery_reports import range_position as range_position
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def schedule_session(
    store: Store,
    range_id: int,
    coach_name: str,
    starts_at: str,
    ends_at: str,
    distance_m: int,
    base_cents: int,
) -> Record:
    """Schedule a session; the per-archer fee derives from distance."""
    row = store.add(
        "archery_sessions",
        range_id=range_id,
        coach_name=coach_name,
        starts_at=starts_at,
        ends_at=ends_at,
        distance_m=distance_m,
        base_cents=base_cents,
        fee_cents=session_fee_cents(base_cents, distance_m),
    )
    archery_range = _range(store, range_id)
    row["capacity"] = int(archery_range["lanes"]) * ARCHERS_PER_LANE
    return row


def book_archer(
    store: Store,
    session_id: int,
    archer_name: str,
    archer_email: str,
    lane: int,
    bow_id: int | None,
) -> Record:
    """Book an archer onto a lane; fee, lane, and bow counted live."""
    session = store.get("archery_sessions", session_id)
    values: dict[str, object] = {
        "session_id": session_id,
        "archer_name": archer_name,
        "archer_email": archer_email,
        "lane": lane,
        "fee_cents": int(session["fee_cents"]),
    }
    if bow_id is not None:
        values["bow_id"] = bow_id
    row = store.create("archery_bookings", values)
    row["distance_m"] = session["distance_m"]
    return row


def cancel_archery_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("archery_bookings", booking_id, ("booked",), "archery booking")
    session = store.get("archery_sessions", int(booking["session_id"]))
    refund = archery_refund_cents(
        int(booking["paid_cents"]), str(session["starts_at"]), cancelled_at
    )
    row = store.transition("archery_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["paid_cents"]) - refund
    return row


def check_in_archer(store: Store, booking_id: int, at: str) -> Record:
    """Check an archer in; a hired bow moves with the booking."""
    booking = store.get_in("archery_bookings", booking_id, ("booked",), "archery booking")
    session = store.get("archery_sessions", int(booking["session_id"]))
    if parse_ts(at, "at") > parse_ts(str(session["ends_at"])):
        raise ValidationError("check-in lands before the session ends")
    with store.transaction():
        row = store.transition("archery_bookings", booking_id, "checked_in")
        if booking.get("bow_id"):
            bow = store.get("archery_bows", int(booking["bow_id"]))
            if bow["status"] == "available":
                store.transition("archery_bows", int(bow["id"]), "hired")
    row["lane"] = booking["lane"]
    return row


def record_end(
    store: Store,
    booking_id: int,
    shot_at: str,
    arrows: int,
    points: int,
    golds: int,
    misses: int,
) -> Record:
    """Record one end; class and share derive from the score."""
    row = store.add(
        "archery_ends",
        booking_id=booking_id,
        shot_at=shot_at,
        arrows=arrows,
        points=points,
        golds=golds,
        misses=misses,
    )
    row["score_basis_points"] = score_basis_points(points, arrows)
    row["score_class"] = score_class(points, arrows)
    return row


def record_inspection(
    store: Store,
    bow_id: int,
    inspected_at: str,
    inspector_name: str,
    string_wear_basis_points: int,
) -> Record:
    """Inspect a bow; worn string sidelines it, a pass restores it."""
    bow = store.get("archery_bows", bow_id)
    passed = string_wear_basis_points <= STRING_WEAR_LIMIT_BASIS_POINTS
    with store.transaction():
        row = store.add(
            "archery_inspections",
            bow_id=bow_id,
            inspected_at=inspected_at,
            inspector_name=inspector_name,
            string_wear_basis_points=string_wear_basis_points,
            passed=1 if passed else 0,
        )
        store.patch("archery_bows", bow_id, inspected_at=inspected_at)
        if not passed and bow["status"] in ("available", "hired"):
            store.transition("archery_bows", bow_id, "maintenance")
        elif passed and bow["status"] == "maintenance":
            store.transition("archery_bows", bow_id, "available")
    row["due_at"] = bow_inspection_due_at(inspected_at)
    return row
