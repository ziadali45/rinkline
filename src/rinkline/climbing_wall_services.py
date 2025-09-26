"""Service layer for the climbing wall: transactional domain logic.

Constants, pure rules, validators, and specs live in
``climbing_wall_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.climbing_wall_domain import ASCENT_SPEC as ASCENT_SPEC
from rinkline.climbing_wall_domain import BELAY_FRESH_MINUTES as BELAY_FRESH_MINUTES
from rinkline.climbing_wall_domain import BELAY_KNOTS as BELAY_KNOTS
from rinkline.climbing_wall_domain import BELAY_SPEC as BELAY_SPEC
from rinkline.climbing_wall_domain import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.climbing_wall_domain import BOOKING_SPEC as BOOKING_SPEC
from rinkline.climbing_wall_domain import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.climbing_wall_domain import FALL_REVIEW_CM as FALL_REVIEW_CM
from rinkline.climbing_wall_domain import FALL_SPEC as FALL_SPEC
from rinkline.climbing_wall_domain import HARNESS_DEPOSIT_CENTS as HARNESS_DEPOSIT_CENTS
from rinkline.climbing_wall_domain import HARNESS_FEE_CENTS as HARNESS_FEE_CENTS
from rinkline.climbing_wall_domain import HARNESS_INSPECTION_DAYS as HARNESS_INSPECTION_DAYS
from rinkline.climbing_wall_domain import HARNESS_SIZES as HARNESS_SIZES
from rinkline.climbing_wall_domain import HARNESS_SPEC as HARNESS_SPEC
from rinkline.climbing_wall_domain import HARNESS_STATUSES as HARNESS_STATUSES
from rinkline.climbing_wall_domain import HIRE_SPEC as HIRE_SPEC
from rinkline.climbing_wall_domain import HIRE_STATUSES as HIRE_STATUSES
from rinkline.climbing_wall_domain import LANE_CAPACITY as LANE_CAPACITY
from rinkline.climbing_wall_domain import MAX_CLIMB_MINUTES as MAX_CLIMB_MINUTES
from rinkline.climbing_wall_domain import PEAK_UPLIFT_BASIS_POINTS as PEAK_UPLIFT_BASIS_POINTS
from rinkline.climbing_wall_domain import ROUTE_GRADES as ROUTE_GRADES
from rinkline.climbing_wall_domain import ROUTE_LIFE_DAYS as ROUTE_LIFE_DAYS
from rinkline.climbing_wall_domain import ROUTE_SPEC as ROUTE_SPEC
from rinkline.climbing_wall_domain import ROUTE_STATUSES as ROUTE_STATUSES
from rinkline.climbing_wall_domain import SPECS as SPECS
from rinkline.climbing_wall_domain import WALL_KINDS as WALL_KINDS
from rinkline.climbing_wall_domain import WALL_SPEC as WALL_SPEC
from rinkline.climbing_wall_domain import _wall as _wall
from rinkline.climbing_wall_domain import ascent_points as ascent_points
from rinkline.climbing_wall_domain import basis_points as basis_points
from rinkline.climbing_wall_domain import belay_check_fresh as belay_check_fresh
from rinkline.climbing_wall_domain import climb_blocks as climb_blocks
from rinkline.climbing_wall_domain import climbing_fee_cents as climbing_fee_cents
from rinkline.climbing_wall_domain import climbing_refund_cents as climbing_refund_cents
from rinkline.climbing_wall_domain import fall_factor_basis_points as fall_factor_basis_points
from rinkline.climbing_wall_domain import grade_rank as grade_rank
from rinkline.climbing_wall_domain import grams_from_kg as grams_from_kg
from rinkline.climbing_wall_domain import harness_due_at as harness_due_at
from rinkline.climbing_wall_domain import route_retires_at as route_retires_at
from rinkline.climbing_wall_domain import wall_capacity as wall_capacity
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def book_climbing(
    store: Store,
    wall_id: int,
    climber_name: str,
    climber_email: str,
    starts_at: str,
    ends_at: str,
    party_size: int,
    peak: bool,
) -> Record:
    """Book a party onto a wall; fee and capacity counted live."""
    wall = _wall(store, wall_id)
    fee = climbing_fee_cents(int(wall["block_cents"]), starts_at, ends_at, party_size, peak)
    row = store.add(
        "climbing_bookings",
        wall_id=wall_id,
        climber_name=climber_name,
        climber_email=climber_email,
        starts_at=starts_at,
        ends_at=ends_at,
        party_size=party_size,
        peak=1 if peak else 0,
        fee_cents=fee,
    )
    row["wall_code"] = wall["code"]
    row["blocks"] = climb_blocks(starts_at, ends_at)
    return row


def cancel_climbing_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("climbing_bookings", booking_id, ("booked",), "climbing booking")
    refund = climbing_refund_cents(
        int(booking["paid_cents"]), str(booking["starts_at"]), cancelled_at
    )
    row = store.transition("climbing_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["paid_cents"]) - refund
    return row


def record_belay_check(
    store: Store,
    booking_id: int,
    checked_at: str,
    checker_name: str,
    knot: str,
    harness_fit: bool,
    device_locked: bool,
) -> Record:
    """Record a belay check; the verdict derives from fit and lock."""
    passed = harness_fit and device_locked
    row = store.add(
        "climbing_belay_checks",
        booking_id=booking_id,
        checked_at=checked_at,
        checker_name=checker_name,
        knot=knot,
        harness_fit=1 if harness_fit else 0,
        device_locked=1 if device_locked else 0,
        passed=1 if passed else 0,
    )
    row["rope_ready"] = passed
    return row


def check_in_climber(store: Store, booking_id: int, at: str) -> Record:
    """Check a party in; roped walls demand a fresh passed belay check."""
    booking = store.get_in("climbing_bookings", booking_id, ("booked",), "climbing booking")
    wall = _wall(store, int(booking["wall_id"]))
    moment = parse_ts(at, "at")
    if moment > parse_ts(str(booking["ends_at"])):
        raise ValidationError("check-in lands before the booking ends")
    if wall["kind"] in ("top_rope", "lead"):
        checks = store.list(
            "climbing_belay_checks",
            where={"booking_id": booking_id, "status": "recorded", "passed": 1},
            order="checked_at",
        )
        fresh = [
            row
            for row in checks
            if belay_check_fresh(str(row["checked_at"]), str(booking["starts_at"]))
        ]
        if not fresh:
            raise ConflictError("no fresh passed belay check for this booking")
    row = store.transition("climbing_bookings", booking_id, "checked_in")
    row["wall_kind"] = wall["kind"]
    return row


def hire_harness(store: Store, harness_id: int, booking_id: int, hired_at: str) -> Record:
    """Hire a harness out; the harness row moves in the same transaction."""
    harness = store.get("climbing_harnesses", harness_id)
    size = str(harness["size"])
    with store.transaction():
        row = store.add(
            "climbing_harness_hires",
            harness_id=harness_id,
            booking_id=booking_id,
            hired_at=hired_at,
            fee_cents=HARNESS_FEE_CENTS[size],
            deposit_cents=HARNESS_DEPOSIT_CENTS[size],
        )
        store.transition("climbing_harnesses", harness_id, "hired")
    row["harness_code"] = harness["code"]
    return row


def return_harness(store: Store, hire_id: int, returned_at: str, damaged: bool) -> Record:
    """Take a harness back; damage sidelines it for maintenance."""
    hire = store.get_in("climbing_harness_hires", hire_id, ("hired",), "harness hire")
    with store.transaction():
        row = store.transition(
            "climbing_harness_hires", hire_id, "returned", {"returned_at": returned_at}
        )
        store.transition(
            "climbing_harnesses",
            int(hire["harness_id"]),
            "maintenance" if damaged else "available",
        )
    row["deposit_back_cents"] = 0 if damaged else int(hire["deposit_cents"])
    return row


def record_ascent(
    store: Store,
    booking_id: int,
    route_id: int,
    climbed_at: str,
    topped: bool,
    attempts: int,
) -> Record:
    """Record an ascent; points derive from the route grade."""
    route = store.get("climbing_routes", route_id)
    points = ascent_points(str(route["grade"]), topped, attempts)
    row = store.add(
        "climbing_ascents",
        booking_id=booking_id,
        route_id=route_id,
        climbed_at=climbed_at,
        topped=1 if topped else 0,
        attempts=attempts,
        points=points,
    )
    row["grade"] = route["grade"]
    return row


def record_fall(
    store: Store,
    booking_id: int,
    route_id: int,
    fell_at: str,
    fall_cm: int,
    rope_cm: int,
    injury: bool,
    recorded_by: str,
) -> Record:
    """Record a fall; injury or a long fall closes the route at once."""
    route = store.get("climbing_routes", route_id)
    with store.transaction():
        row = store.add(
            "climbing_falls",
            booking_id=booking_id,
            route_id=route_id,
            fell_at=fell_at,
            fall_cm=fall_cm,
            rope_cm=rope_cm,
            injury=1 if injury else 0,
            recorded_by=recorded_by,
        )
        if (injury or fall_cm >= FALL_REVIEW_CM) and route["status"] == "open":
            store.transition("climbing_routes", route_id, "closed")
            row["route_closed"] = True
        else:
            row["route_closed"] = False
    row["fall_factor_basis_points"] = fall_factor_basis_points(fall_cm, rope_cm)
    return row


def routes_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Open routes retiring inside a stated horizon, in SQL."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    rows = store.list_between(
        "climbing_routes",
        "retires_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "open"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["retires_at"])) - at).days
    return rows


def wall_position(store: Store, wall_id: int) -> Record:
    """Routes, bookings, money, ascents, and falls for one wall."""
    wall = _wall(store, wall_id)
    bookings = store.list("climbing_bookings", where={"wall_id": wall_id})
    booking_ids = {int(row["id"]) for row in bookings}
    ascents = [
        row
        for row in store.list("climbing_ascents", where={"status": "recorded"})
        if int(row["booking_id"]) in booking_ids
    ]
    falls = [
        row
        for row in store.list("climbing_falls", where={"status": "recorded"})
        if int(row["booking_id"]) in booking_ids
    ]
    return {
        "wall_id": wall_id,
        "code": wall["code"],
        "kind": wall["kind"],
        "status": wall["status"],
        "capacity": wall_capacity(str(wall["kind"]), int(wall["lanes"])),
        "routes_open": store.count("climbing_routes", {"wall_id": wall_id, "status": "open"}),
        "bookings_by_status": store.group_counts(
            "climbing_bookings", "status", where={"wall_id": wall_id}, choices=BOOKING_STATUSES
        ),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "ascent_points": sum(int(row["points"]) for row in ascents),
        "tops": sum(1 for row in ascents if int(row["topped"])),
        "falls": len(falls),
        "injuries": sum(1 for row in falls if int(row["injury"])),
    }


def climbing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, climbers, money, and falls over a window."""
    window = store.window(start, end)
    bookings = window.rows("climbing_bookings", "starts_at")
    live = [row for row in bookings if row["status"] != "cancelled"]
    return {
        "bookings": len(bookings),
        "climbers": sum(int(row["party_size"]) for row in live),
        "fees_cents": sum(int(row["fee_cents"]) for row in live),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "ascents": window.count("climbing_ascents", "climbed_at", status="recorded"),
        "ascent_points": window.total(
            "climbing_ascents", "points", "climbed_at", status="recorded"
        ),
        "falls": window.count("climbing_falls", "fell_at", status="recorded"),
        "injuries": window.count("climbing_falls", "fell_at", status="recorded", injury=1),
        "belay_failures": window.count(
            "climbing_belay_checks", "checked_at", status="recorded", passed=0
        ),
        "routes_open": store.count("climbing_routes", {"status": "open"}),
        "harnesses_hired": store.count("climbing_harnesses", {"status": "hired"}),
    }


def quote_climbing(
    block_cents: int,
    starts_at: str,
    ends_at: str,
    party_size: int,
    peak: bool,
    kind: str,
    lanes: int,
) -> Record:
    """Fee, blocks, and capacity for a party shape (viewer-safe)."""
    return {
        "fee_cents": climbing_fee_cents(block_cents, starts_at, ends_at, party_size, peak),
        "blocks": climb_blocks(starts_at, ends_at),
        "block_minutes": BLOCK_MINUTES,
        "capacity": wall_capacity(kind, lanes),
        "party_fits": party_size <= wall_capacity(kind, lanes),
    }
