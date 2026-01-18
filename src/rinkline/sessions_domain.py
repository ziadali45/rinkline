"""Sessions domain: marshal ratios, places, and specs.

Staff roles, capacity arithmetic, admission/staffing/waitlist
validators, and table specs, split from rostering and promotion.
"""

from __future__ import annotations

import math

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.group_bookings import (
    CATEGORY_FACTOR,
    MAX_SESSION_MINUTES,
    MIN_SESSION_MINUTES,
    admission_price_cents,
    capacity_for_area,
)
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

STAFF_ROLES = ("marshal", "first_aid", "desk", "dj")
SKATERS_PER_MARSHAL = 75
FIRST_AID_CAPACITY = 100
WAITLIST_OFFER_HOURS = 2


def marshals_required(capacity: int) -> int:
    """Ice marshals for a capacity: one per 75 places, rounded up."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    return math.ceil(capacity / SKATERS_PER_MARSHAL)


def _validate_session(store: Store, values: Record) -> None:
    sheet, starts, ends, length = open_sheet_window(store, values, "session")
    if not MIN_SESSION_MINUTES <= length <= MAX_SESSION_MINUTES:
        raise ValidationError(
            f"session must last {MIN_SESSION_MINUTES:g}-{MAX_SESSION_MINUTES:g} minutes"
        )
    ceiling = capacity_for_area(sheet_area_m2(sheet))
    if int(values.get("capacity") or 0) == 0:
        values["capacity"] = ceiling
    elif int(values["capacity"]) > ceiling:
        raise ValidationError(
            f"capacity {values['capacity']} exceeds safe capacity {ceiling} for this sheet"
        )
    clash = store.overlapping(
        "sessions",
        starts,
        ends,
        where={"sheet_id": values["sheet_id"]},
        exclude_id=values.get("id"),
    )
    if clash is not None:
        raise ConflictError(f"overlaps session #{clash['id']} {clash['title']!r}")


def admitted_count(store: Store, session_id: int) -> int:
    return store.count("admissions", {"session_id": session_id, "status": "admitted"})


def places_left(store: Store, session: Record) -> int:
    """Exact places left: capacity less live admissions."""
    return int(session["capacity"]) - admitted_count(store, int(session["id"]))


def _validate_admission(store: Store, values: Record) -> None:
    session = store.get("sessions", int(values["session_id"]))
    if session["status"] != "scheduled":
        raise ConflictError(f"session #{session['id']} is {session['status']}")
    if admitted_count(store, int(session["id"])) >= int(session["capacity"]):
        raise ConflictError(f"session #{session['id']} is full ({session['capacity']} skaters)")
    values["price_cents"] = admission_price_cents(
        int(session["base_price_cents"]), str(values["category"])
    )


def _validate_staffing(store: Store, values: Record) -> None:
    session = store.get("sessions", int(values["session_id"]))
    if creating(values) and session["status"] != "scheduled":
        raise ConflictError(f"session #{session['id']} is {session['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "staffing window")
    for other in store.list("session_staffing", where={"session_id": session["id"]}):
        same = str(other["staff_name"]).lower() == str(values["staff_name"]).lower()
        if (
            same
            and other["status"] in ("rostered", "confirmed")
            and other["id"] != values.get("id")
        ):
            raise ConflictError(f"{values['staff_name']!r} is already rostered for this session")


def _validate_waitlist(store: Store, values: Record) -> None:
    session = store.get("sessions", int(values["session_id"]))
    if creating(values):
        if session["status"] != "scheduled":
            raise ConflictError(f"session #{session['id']} is {session['status']}")
        if places_left(store, session) > 0:
            raise ConflictError(f"session #{session['id']} still has places; admit directly")
        for other in store.list("session_waitlist", where={"session_id": session["id"]}):
            same = str(other["skater_name"]).lower() == str(values["skater_name"]).lower()
            if same and other["status"] in ("waiting", "offered"):
                raise ConflictError(f"{values['skater_name']!r} is already on the waitlist")


SESSION_SPEC = spec(
    "sessions",
    sheet_id=ref(),
    title=text(max_length=120),
    starts_at=stamp(),
    ends_at=stamp(),
    capacity=count(maximum=2000, default=0),
    base_price_cents=money(maximum=100_000),
    status=status("scheduled", ("scheduled", "cancelled", "finished")),
    transitions={"scheduled": ("cancelled", "finished")},
    validate=_validate_session,
)
ADMISSION_SPEC = spec(
    "admissions",
    session_id=ref(),
    skater_name=text(),
    category=text(default="adult", choices=tuple(CATEGORY_FACTOR)),
    price_cents=money(default=0),
    status=status("admitted", ("admitted", "refunded")),
    transitions={"admitted": ("refunded",)},
    before_create=_validate_admission,
)
STAFFING_SPEC = spec(
    "session_staffing",
    session_id=ref(),
    staff_name=text(),
    role=text(choices=STAFF_ROLES),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("rostered", ("rostered", "confirmed", "absent", "cancelled")),
    transitions={
        "rostered": ("confirmed", "absent", "cancelled"),
        "confirmed": ("absent", "cancelled"),
    },
    validate=_validate_staffing,
)
WAITLIST_SPEC = spec(
    "session_waitlist",
    session_id=ref(),
    skater_name=text(),
    category=text(default="adult", choices=tuple(CATEGORY_FACTOR)),
    joined_at=stamp(),
    status=status("waiting", ("waiting", "offered", "converted", "expired", "withdrawn")),
    offer_expires_at=stamp(required=False),
    transitions={
        "waiting": ("offered", "expired", "withdrawn"),
        "offered": ("converted", "expired", "withdrawn"),
    },
    validate=_validate_waitlist,
)
SPECS = {s.table: s for s in (SESSION_SPEC, ADMISSION_SPEC, STAFFING_SPEC, WAITLIST_SPEC)}
