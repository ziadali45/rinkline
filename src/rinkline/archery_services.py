"""Service layer for archery: transactional domain logic.

Constants, pure rules, validators, and specs live in
``archery_domain``; this module keeps the functions that read and
write through the store and re-exports the domain names existing
callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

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
from rinkline.dates import format_ts, parse_ts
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


def leaderboard(store: Store, session_id: int) -> list[Record]:
    """Session standings: points, golds, and handicap per archer."""
    session = store.get("archery_sessions", session_id)
    bookings = store.list(
        "archery_bookings",
        where={"session_id": session_id, "status": ("checked_in", "completed")},
    )
    rows: list[Record] = []
    for booking in bookings:
        ends = store.list("archery_ends", where={"booking_id": booking["id"], "status": "recorded"})
        points = sum(int(end["points"]) for end in ends)
        arrows = sum(int(end["arrows"]) for end in ends)
        bow_kind = "recurve"
        if booking.get("bow_id"):
            bow_kind = str(store.get("archery_bows", int(booking["bow_id"]))["kind"])
        rows.append(
            {
                "booking_id": booking["id"],
                "archer_name": booking["archer_name"],
                "lane": booking["lane"],
                "ends": len(ends),
                "arrows": arrows,
                "points": points,
                "golds": sum(int(end["golds"]) for end in ends),
                "misses": sum(int(end["misses"]) for end in ends),
                "score_basis_points": score_basis_points(points, arrows) if arrows else 0,
                "handicap_points": handicap_points(points, bow_kind, int(session["distance_m"])),
            }
        )
    return sorted(rows, key=lambda row: (-int(row["points"]), -int(row["golds"])))


def bows_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Bows whose inspection lapses inside a stated horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for bow in store.list("archery_bows", where={"status": ("available", "hired")}):
        due = parse_ts(bow_inspection_due_at(str(bow["inspected_at"])))
        if at <= due <= horizon:
            bow["due_at"] = format_ts(due)
            bow["days_left"] = (due - at).days
            rows.append(bow)
    return sorted(rows, key=lambda row: str(row["due_at"]))


def range_position(store: Store, range_id: int) -> Record:
    """Sessions, archers, money, and arrows for one range.

    Bookings and ends are aggregated through bound-parameter
    joins on the session's range, so another range's register is
    never loaded to be filtered by id sets in Python; the only
    rows that leave the database are the two aggregate rows.
    """
    archery_range = _range(store, range_id)
    booking_totals = store.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN b.status != 'cancelled' THEN 1 ELSE 0 END), 0)"
        " AS archers,"
        " COALESCE(SUM(b.paid_cents), 0) AS paid_cents,"
        " COALESCE(SUM(b.refunded_cents), 0) AS refunded_cents"
        " FROM archery_bookings b"
        " JOIN archery_sessions s ON s.id = b.session_id"
        " WHERE s.range_id = ?",
        (range_id,),
    ).fetchone()
    end_totals = store.conn.execute(
        "SELECT"
        " COALESCE(SUM(e.arrows), 0) AS arrows_shot,"
        " COALESCE(SUM(e.points), 0) AS points,"
        " COALESCE(SUM(e.golds), 0) AS golds"
        " FROM archery_ends e"
        " JOIN archery_bookings b ON b.id = e.booking_id"
        " JOIN archery_sessions s ON s.id = b.session_id"
        " WHERE s.range_id = ? AND e.status = ?",
        (range_id, "recorded"),
    ).fetchone()
    return {
        "range_id": range_id,
        "code": archery_range["code"],
        "status": archery_range["status"],
        "lanes": archery_range["lanes"],
        "capacity": int(archery_range["lanes"]) * ARCHERS_PER_LANE,
        "sessions_by_status": store.group_counts(
            "archery_sessions", "status", where={"range_id": range_id}, choices=SESSION_STATUSES
        ),
        "archers": int(booking_totals["archers"]),
        "paid_cents": int(booking_totals["paid_cents"]),
        "refunded_cents": int(booking_totals["refunded_cents"]),
        "arrows_shot": int(end_totals["arrows_shot"]),
        "points": int(end_totals["points"]),
        "golds": int(end_totals["golds"]),
    }


def archery_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, archers, money, and scoring over a window."""
    window = store.window(start, end)
    arrows = window.total("archery_ends", "arrows", "shot_at", status="recorded")
    points = window.total("archery_ends", "points", "shot_at", status="recorded")
    return {
        "sessions": window.count("archery_sessions", "starts_at"),
        "bookings_by_status": store.group_counts(
            "archery_bookings", "status", choices=BOOKING_STATUSES
        ),
        "paid_cents": store.sum_field("archery_bookings", "paid_cents"),
        "refunded_cents": store.sum_field("archery_bookings", "refunded_cents"),
        "ends": window.count("archery_ends", "shot_at", status="recorded"),
        "arrows_shot": arrows,
        "points": points,
        "golds": window.total("archery_ends", "golds", "shot_at", status="recorded"),
        "score_basis_points": score_basis_points(points, arrows) if arrows else 0,
        "bows_available": store.count("archery_bows", {"status": "available"}),
        "inspection_failures": window.count(
            "archery_inspections", "inspected_at", status="recorded", passed=0
        ),
    }


def quote_archery(base_cents: int, distance_m: int, lanes: int, arrows: int) -> Record:
    """Fee, capacity, and end maximum for a session shape (viewer-safe)."""
    if lanes < 1:
        raise ValidationError("lanes must be positive")
    return {
        "fee_cents": session_fee_cents(base_cents, distance_m),
        "capacity": lanes * ARCHERS_PER_LANE,
        "archers_per_lane": ARCHERS_PER_LANE,
        "end_max_points": end_max_points(arrows),
        "distance_m": distance_m,
    }
