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

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.group_bookings import (
    CATEGORY_FACTOR,
    admission_price_cents,
    capacity_for_area,
)
from rinkline.sessions_services import (
    ADMISSION_SPEC,
    FIRST_AID_CAPACITY,
    SESSION_SPEC,
    SKATERS_PER_MARSHAL,
    SPECS,
    STAFF_ROLES,
    STAFFING_SPEC,
    WAITLIST_OFFER_HOURS,
    WAITLIST_SPEC,
    accept_waitlist_offer,
    admitted_count,
    join_waitlist,
    marshals_required,
    places_left,
    promote_waitlist,
    roster_staff,
    session_summary,
    staffing_check,
)
from rinkline.store import Record

__all__ = (
    "ADMISSION_SPEC",
    "CATEGORY_FACTOR",
    "COMMANDS",
    "FIRST_AID_CAPACITY",
    "SESSION_SPEC",
    "SKATERS_PER_MARSHAL",
    "SPECS",
    "STAFFING_SPEC",
    "STAFF_ROLES",
    "WAITLIST_OFFER_HOURS",
    "WAITLIST_SPEC",
    "accept_waitlist_offer",
    "admission_price_cents",
    "admitted_count",
    "capacity_for_area",
    "join_waitlist",
    "marshals_required",
    "places_left",
    "promote_waitlist",
    "roster_staff",
    "session_summary",
    "staffing_check",
)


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
