"""Domain layer for archery: scoring, draw weights, validators, specs.

Split from ``archery_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``archery`` wires the CLI.
Scoring constants and arithmetic live in ``archery_scoring``.
"""

from __future__ import annotations

from rinkline.archery_scoring import ARCHERS_PER_LANE as ARCHERS_PER_LANE
from rinkline.archery_scoring import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.archery_scoring import BOW_INSPECTION_DAYS as BOW_INSPECTION_DAYS
from rinkline.archery_scoring import BOW_KINDS as BOW_KINDS
from rinkline.archery_scoring import BOW_STATUSES as BOW_STATUSES
from rinkline.archery_scoring import (
    DISTANCE_SURCHARGE_CENTS_PER_M as DISTANCE_SURCHARGE_CENTS_PER_M,
)
from rinkline.archery_scoring import HANDICAP_BASIS_POINTS as HANDICAP_BASIS_POINTS
from rinkline.archery_scoring import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.archery_scoring import SESSION_STATUSES as SESSION_STATUSES
from rinkline.archery_scoring import (
    STRING_WEAR_LIMIT_BASIS_POINTS as STRING_WEAR_LIMIT_BASIS_POINTS,
)
from rinkline.archery_scoring import archery_refund_cents as archery_refund_cents
from rinkline.archery_scoring import bow_inspection_due_at as bow_inspection_due_at
from rinkline.archery_scoring import end_max_points as end_max_points
from rinkline.archery_scoring import handicap_points as handicap_points
from rinkline.archery_scoring import score_basis_points as score_basis_points
from rinkline.archery_scoring import score_class as score_class
from rinkline.archery_scoring import session_fee_cents as session_fee_cents
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg


def _range(store: Store, range_id: int) -> Record:
    return store.get("archery_ranges", range_id)


def _check_session(store: Store, values: Record) -> None:
    archery_range = _range(store, int(values["range_id"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "archery session")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_SESSION_MINUTES:
        raise ValidationError(f"a session runs at most {MAX_SESSION_MINUTES} minutes: {minutes}")
    if int(values["distance_m"]) > int(archery_range["max_distance_m"]):
        raise ValidationError(
            f"distance_m passes the range maximum {archery_range['max_distance_m']}"
        )
    fee = session_fee_cents(int(values["base_cents"]), int(values["distance_m"]))
    if int(values["fee_cents"]) != fee:
        raise ValidationError(f"fee_cents must be the computed {fee}")
    if creating(values):
        clash = store.overlapping(
            "archery_sessions",
            starts,
            ends,
            where={"range_id": archery_range["id"]},
            skip_statuses=("cancelled", "completed"),
        )
        if clash is not None:
            raise ConflictError(f"range already hosts session #{clash['id']} then")


def _check_booking(store: Store, values: Record) -> None:
    session = store.get("archery_sessions", int(values["session_id"]))
    archery_range = _range(store, int(session["range_id"]))
    if int(values["fee_cents"]) != int(session["fee_cents"]):
        raise ValidationError(f"fee_cents must be the session fee {session['fee_cents']}")
    if int(values["paid_cents"]) > int(values["fee_cents"]):
        raise ValidationError("paid_cents must not pass the fee")
    if int(values["refunded_cents"]) > int(values["paid_cents"]):
        raise ValidationError("refunded_cents must not pass what was paid")
    if not 1 <= int(values["lane"]) <= int(archery_range["lanes"]):
        raise ValidationError(f"lane must sit 1-{archery_range['lanes']}")
    if values.get("bow_id"):
        bow = store.get("archery_bows", int(values["bow_id"]))
        if creating(values) and bow["status"] not in ("available", "hired"):
            raise ConflictError(f"bow {bow['code']!r} is {bow['status']}")
        if parse_ts(str(session["starts_at"])) > parse_ts(
            bow_inspection_due_at(str(bow["inspected_at"]))
        ):
            raise ConflictError(f"bow {bow['code']!r} inspection lapses before the session")
    if not creating(values):
        return
    if session["status"] not in ("scheduled", "open"):
        raise ConflictError(f"session is {session['status']}")
    live = store.list(
        "archery_bookings",
        where={"session_id": session["id"], "status": ("booked", "checked_in")},
    )
    capacity = int(archery_range["lanes"]) * ARCHERS_PER_LANE
    if len(live) >= capacity:
        raise ConflictError(f"session is full at {capacity} archers")
    lane_mates = [row for row in live if int(row["lane"]) == int(values["lane"])]
    if len(lane_mates) >= ARCHERS_PER_LANE:
        raise ConflictError(f"lane {values['lane']} already holds {ARCHERS_PER_LANE} archers")
    for row in live:
        if str(row["archer_email"]).lower() == str(values["archer_email"]).lower():
            raise ConflictError(f"{values['archer_email']!r} already shoots this session")
        if values.get("bow_id") and row.get("bow_id") == values["bow_id"]:
            raise ConflictError("that bow is already booked for this session")


def _check_end(store: Store, values: Record) -> None:
    booking = store.get("archery_bookings", int(values["booking_id"]))
    session = store.get("archery_sessions", int(booking["session_id"]))
    arrows = int(values["arrows"])
    if int(values["points"]) > end_max_points(arrows):
        raise ValidationError(f"points must not pass the end maximum {end_max_points(arrows)}")
    if int(values["golds"]) > arrows or int(values["misses"]) > arrows:
        raise ValidationError("golds and misses must sit inside the arrows shot")
    if int(values["points"]) > (arrows - int(values["misses"])) * 10:
        raise ValidationError("points must respect the misses recorded")
    shot = parse_ts(str(values["shot_at"]))
    if not parse_ts(str(session["starts_at"])) <= shot <= parse_ts(str(session["ends_at"])):
        raise ValidationError("shot_at sits inside the session window")
    if creating(values) and booking["status"] != "checked_in":
        raise ConflictError(f"booking is {booking['status']}; ends need a checked-in archer")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("archery_bows", int(values["bow_id"]))
    expected = 1 if int(values["string_wear_basis_points"]) <= STRING_WEAR_LIMIT_BASIS_POINTS else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; string wear limit is "
            f"{STRING_WEAR_LIMIT_BASIS_POINTS} basis points"
        )


RANGE_SPEC = spec(
    "archery_ranges",
    code=text(max_length=20),
    name=text(max_length=60),
    lanes=count(minimum=1, maximum=40),
    max_distance_m=count(minimum=10, maximum=120),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

BOW_SPEC = spec(
    "archery_bows",
    code=text(max_length=20),
    kind=text(choices=BOW_KINDS),
    draw_grams=count(minimum=1_000, maximum=40_000),
    length_cm=count(minimum=80, maximum=220),
    inspected_at=stamp(),
    status=status("available", BOW_STATUSES),
    unique=("code",),
    transitions={
        "available": ("hired", "maintenance", "retired"),
        "hired": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

SESSION_SPEC = spec(
    "archery_sessions",
    range_id=ref(),
    coach_name=text(),
    starts_at=stamp(),
    ends_at=stamp(),
    distance_m=count(minimum=10, maximum=120),
    base_cents=money(),
    fee_cents=money(),
    status=status("scheduled", SESSION_STATUSES),
    transitions={"scheduled": ("open", "cancelled"), "open": ("completed", "cancelled")},
    validate=_check_session,
)

BOOKING_SPEC = spec(
    "archery_bookings",
    session_id=ref(),
    archer_name=text(),
    archer_email=email("archer_email"),
    lane=count(minimum=1, maximum=40),
    bow_id=ref(required=False),
    status=status("booked", BOOKING_STATUSES),
    fee_cents=money(),
    paid_cents=money(default=0),
    refunded_cents=money(default=0),
    transitions={"booked": ("checked_in", "cancelled", "no_show"), "checked_in": ("completed",)},
    validate=_check_booking,
)

END_SPEC = recorded_spec(
    "archery_ends",
    booking_id=ref(),
    shot_at=stamp(),
    arrows=count(minimum=1, maximum=12),
    points=count(minimum=0, maximum=120),
    golds=count(minimum=0, maximum=12),
    misses=count(minimum=0, maximum=12),
    validate=_check_end,
)

INSPECTION_SPEC = recorded_spec(
    "archery_inspections",
    bow_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    string_wear_basis_points=count(minimum=0, maximum=10_000),
    passed=flag(),
    validate=_check_inspection,
)

SPECS = specs_of(RANGE_SPEC, BOW_SPEC, SESSION_SPEC, BOOKING_SPEC, END_SPEC, INSPECTION_SPEC)

__all__ = (
    "ARCHERS_PER_LANE",
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "BOW_INSPECTION_DAYS",
    "BOW_KINDS",
    "BOW_SPEC",
    "BOW_STATUSES",
    "DISTANCE_SURCHARGE_CENTS_PER_M",
    "END_SPEC",
    "HANDICAP_BASIS_POINTS",
    "INSPECTION_SPEC",
    "MAX_SESSION_MINUTES",
    "RANGE_SPEC",
    "SESSION_SPEC",
    "SESSION_STATUSES",
    "SPECS",
    "STRING_WEAR_LIMIT_BASIS_POINTS",
    "archery_refund_cents",
    "basis_points",
    "bow_inspection_due_at",
    "end_max_points",
    "grams_from_kg",
    "handicap_points",
    "score_basis_points",
    "score_class",
    "session_fee_cents",
)
