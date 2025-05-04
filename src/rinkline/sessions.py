"""Public sessions: admissions, staffing ratios, and waitlists.

Rules unique to this slice:
- Capacity is derived from ice area (one skater per 8 m²) unless
  the manager pins a lower number; asking for more than the ice
  can hold is rejected, never silently clamped. Sessions on the
  same sheet may not overlap (back-to-back is fine), and a session
  lasts between 30 minutes and 4 hours.
- Admission price depends on category: child 60%, concession 75%
  of base, rounded to the nearest cent. Refunds only before the
  start, judged at the operator's explicit ``--at`` — never the
  wall clock.
- A session is only safely staffed with one ice marshal per 75
  places of capacity, rounded up, and a named first-aider once
  capacity passes 100. The staffing check counts confirmed roster
  rows covering the whole session window and names the shortfall,
  so a busy Saturday cannot quietly run on goodwill.
- The waitlist exists only for a full session. When a place frees,
  the longest-waiting skater is offered it for exactly 2 hours;
  accepting inside the offer converts to a priced admission in the
  same transaction, accepting after it lapses or into a session
  that filled again is refused. One live waitlist row per skater
  per session.
- Admissions and waitlist rows are named records: the session
  register itself is viewer-safe (counts and places left) while
  ``sessions show``, staffing names, and the waitlist need a
  manager or operator as marked.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts, require_order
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

__all__ = [
    "CATEGORY_FACTOR",
    "admission_price_cents",
    "admitted_count",
    "capacity_for_area",
    "refund",
]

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


# -- service layer ---------------------------------------------------
def roster_staff(
    store: Store, session_id: int, staff_name: str, role: str, starts_at: str, ends_at: str
) -> Record:
    """Roster a named person for a session role and window."""
    return store.create(
        "session_staffing",
        {
            "session_id": session_id,
            "staff_name": staff_name,
            "role": role,
            "starts_at": starts_at,
            "ends_at": ends_at,
        },
    )


def staffing_check(store: Store, session_id: int) -> Record:
    """Marshal and first-aid cover against capacity, shortfall named."""
    session = store.get("sessions", session_id)
    starts = parse_ts(str(session["starts_at"]))
    ends = parse_ts(str(session["ends_at"]))
    covering = [
        row
        for row in store.list("session_staffing", where={"session_id": session_id})
        if row["status"] == "confirmed"
        and parse_ts(str(row["starts_at"])) <= starts
        and ends <= parse_ts(str(row["ends_at"]))
    ]
    marshals = commands.count_where(covering, "role", "marshal")
    first_aiders = commands.count_where(covering, "role", "first_aid")
    needed = marshals_required(int(session["capacity"]))
    first_aid_needed = 1 if int(session["capacity"]) > FIRST_AID_CAPACITY else 0
    return {
        "session_id": session_id,
        "capacity": session["capacity"],
        "marshals_required": needed,
        "marshals_confirmed": marshals,
        "marshal_shortfall": max(0, needed - marshals),
        "first_aid_required": first_aid_needed,
        "first_aid_confirmed": first_aiders,
        "safely_staffed": marshals >= needed and first_aiders >= first_aid_needed,
    }


def join_waitlist(
    store: Store, session_id: int, skater_name: str, category: str, joined_at: str
) -> Record:
    """Join the waitlist of a full session, position named."""
    parse_ts(joined_at, "joined_at")
    entry = store.create(
        "session_waitlist",
        {
            "session_id": session_id,
            "skater_name": skater_name,
            "category": category,
            "joined_at": joined_at,
        },
    )
    waiting = store.list(
        "session_waitlist", where={"session_id": session_id, "status": "waiting"}, order="joined_at"
    )
    entry["position"] = [row["id"] for row in waiting].index(entry["id"]) + 1
    return entry


def promote_waitlist(store: Store, session_id: int, at: datetime) -> Record:
    """Offer a freed place to the longest-waiting skater for 2 hours."""
    session = store.get("sessions", session_id)
    if places_left(store, session) < 1:
        raise ConflictError(f"session #{session_id} is still full")
    waiting = store.list(
        "session_waitlist", where={"session_id": session_id, "status": "waiting"}, order="joined_at"
    )
    if not waiting:
        raise ConflictError(f"session #{session_id} waitlist is empty")
    offer_expires = at + timedelta(hours=WAITLIST_OFFER_HOURS)
    return store.transition(
        "session_waitlist",
        int(waiting[0]["id"]),
        "offered",
        {"offer_expires_at": format_ts(offer_expires)},
    )


def accept_waitlist_offer(store: Store, waitlist_id: int, at: datetime) -> Record:
    """Convert a live offer into a priced admission, one transaction."""
    entry = store.get("session_waitlist", waitlist_id)
    if entry["status"] != "offered":
        raise ConflictError(f"waitlist row #{waitlist_id} is {entry['status']}, not offered")
    if at >= parse_ts(str(entry["offer_expires_at"])):
        raise ConflictError(f"offer expired at {entry['offer_expires_at']}")
    with store.transaction():
        admission = store.create(
            "admissions",
            {
                "session_id": entry["session_id"],
                "skater_name": entry["skater_name"],
                "category": entry["category"],
            },
        )
        store.transition("session_waitlist", waitlist_id, "converted")
    admission["waitlist_id"] = waitlist_id
    return admission


def session_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Admissions, revenue, and waitlist pressure over a window.

    One bound-parameter join aggregate replaces the query per
    session: identifiers are literals here, the window bounds are
    bound, and no admission row is loaded to be summed in Python.
    """
    bounds = (format_ts(start), format_ts(end))
    session_totals = store.conn.execute(
        "SELECT COUNT(*) AS sessions, COALESCE(SUM(capacity), 0) AS capacity_places"
        " FROM sessions WHERE starts_at >= ? AND starts_at < ?",
        bounds,
    ).fetchone()
    admission_totals = store.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN a.status = 'admitted' THEN 1 ELSE 0 END), 0) AS admitted,"
        " COALESCE(SUM(CASE WHEN a.status = 'admitted' THEN a.price_cents ELSE 0 END), 0)"
        " AS revenue_cents,"
        " COALESCE(SUM(CASE WHEN a.status = 'refunded' THEN 1 ELSE 0 END), 0) AS refunded"
        " FROM admissions a JOIN sessions s ON s.id = a.session_id"
        " WHERE s.starts_at >= ? AND s.starts_at < ?",
        bounds,
    ).fetchone()
    return {
        "sessions": int(session_totals["sessions"]),
        "admissions": int(admission_totals["admitted"]),
        "revenue_cents": int(admission_totals["revenue_cents"]),
        "refunded": int(admission_totals["refunded"]),
        "waitlist_waiting": store.count("session_waitlist", {"status": "waiting"}),
        "waitlist_converted": store.count("session_waitlist", {"status": "converted"}),
        "capacity_places": int(session_totals["capacity_places"]),
    }


# -- CLI layer -------------------------------------------------------
def _enrich_session(ctx: commands.Context, session: Record) -> None:
    taken = admitted_count(ctx.store, int(session["id"]))
    session["admitted"] = taken
    session["places_left"] = int(session["capacity"]) - taken


def _enrich_show(ctx: commands.Context, session: Record) -> None:
    _enrich_session(ctx, session)
    session["admissions"] = ctx.store.list("admissions", where={"session_id": session["id"]})
    session["staffing"] = staffing_check(ctx.store, int(session["id"]))


add_session = commands.creator(
    "sessions", ("sheet_id", "title", "starts_at", "ends_at", "capacity", "base_price_cents")
)
list_sessions = commands.lister(
    "sessions", order="starts_at", int_filters=("sheet_id",), enrich=_enrich_session
)
show_session = commands.shower("sessions", enrich=_enrich_show)
cancel_session = commands.transitioner("sessions", "cancelled")
admit = commands.creator("admissions", ("session_id", "skater_name", "category"))
list_staffing = commands.lister(
    "session_staffing", order="starts_at", filters=("role", "status"), int_filters=("session_id",)
)
confirm_staffing = commands.transitioner("session_staffing", "confirmed")
list_waitlist = commands.lister(
    "session_waitlist", order="joined_at", filters=("status",), int_filters=("session_id",)
)


@commands.options("id", "at")
def refund(ctx: commands.Context, args: commands.Args) -> Record:
    """Refund before start, judged at the operator's explicit ``--at``.

    Nothing here reads the wall clock: a back-office refund run
    states the moment it is judged at, exactly like every other
    dated action in the building, so the decision is reproducible
    from the command line that made it.
    """
    at = commands.require_date(args, "at")
    admission = ctx.store.get("admissions", commands.require_int(args, "id"))
    session = ctx.store.get("sessions", int(admission["session_id"]))
    if parse_ts(str(session["starts_at"])) <= at:
        raise ConflictError("cannot refund after the session has started")
    return ctx.store.transition("admissions", int(admission["id"]), "refunded")


staffing_add = commands.delegate(
    roster_staff,
    "session_id:int",
    "staff_name",
    "role",
    "starts_at",
    "ends_at",
)


staffing = commands.delegate(staffing_check, "session_id:int")


waitlist_join = commands.delegate(
    join_waitlist,
    "session_id:int",
    "skater_name",
    "category?adult",
    "joined_at",
)


waitlist_promote = commands.delegate(promote_waitlist, "session_id:int", "at:date")


waitlist_accept = commands.delegate(accept_waitlist_offer, "id:int", "at:date")


summary = commands.delegate(session_summary, "window")


COMMANDS = commands.registry(
    "sessions",
    ("add", "Schedule a session on a sheet.", add_session),
    ("list", "List sessions with places left.", list_sessions),
    ("show", "Show a session and its admissions.", show_session),
    ("cancel", "Cancel a scheduled session.", cancel_session),
    ("admit", "Admit a skater (capacity-checked).", admit),
    ("refund", "Refund an admission before start.", refund),
    ("staffing-add", "Roster session staff.", staffing_add),
    ("staffing-list", "Session staffing register (manager).", list_staffing),
    ("staffing-confirm", "Confirm a rostered staff member.", confirm_staffing),
    ("staffing", "Staffing cover against capacity.", staffing),
    ("waitlist-join", "Join a full session's waitlist.", waitlist_join),
    ("waitlist", "Session waitlist (names sensitive).", list_waitlist),
    ("waitlist-promote", "Offer a freed place for 2 hours.", waitlist_promote),
    ("waitlist-accept", "Accept a waitlist offer.", waitlist_accept),
    ("summary", "Session summary over a window (manager).", summary),
)
