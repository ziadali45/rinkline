"""Service layer for sessions: transactional logic over ``sessions_domain``.

Split from ``sessions`` so the declarative and transactional
half reads separately from the CLI wiring; ``sessions``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.sessions_domain import ADMISSION_SPEC as ADMISSION_SPEC
from rinkline.sessions_domain import FIRST_AID_CAPACITY as FIRST_AID_CAPACITY
from rinkline.sessions_domain import SESSION_SPEC as SESSION_SPEC
from rinkline.sessions_domain import SKATERS_PER_MARSHAL as SKATERS_PER_MARSHAL
from rinkline.sessions_domain import SPECS as SPECS
from rinkline.sessions_domain import STAFF_ROLES as STAFF_ROLES
from rinkline.sessions_domain import STAFFING_SPEC as STAFFING_SPEC
from rinkline.sessions_domain import WAITLIST_OFFER_HOURS as WAITLIST_OFFER_HOURS
from rinkline.sessions_domain import WAITLIST_SPEC as WAITLIST_SPEC
from rinkline.sessions_domain import _validate_admission as _validate_admission
from rinkline.sessions_domain import _validate_session as _validate_session
from rinkline.sessions_domain import _validate_staffing as _validate_staffing
from rinkline.sessions_domain import _validate_waitlist as _validate_waitlist
from rinkline.sessions_domain import admitted_count as admitted_count
from rinkline.sessions_domain import marshals_required as marshals_required
from rinkline.sessions_domain import places_left as places_left
from rinkline.store import Record, Store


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
    covering = store.group_counts_compared(
        "session_staffing",
        "role",
        (
            ("starts_at", "<=", str(session["starts_at"])),
            ("ends_at", ">=", str(session["ends_at"])),
        ),
        where={"session_id": session_id, "status": "confirmed"},
        choices=STAFF_ROLES,
    )
    marshals = covering["marshal"]
    first_aiders = covering["first_aid"]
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
    # Position is one bound aggregate, not the whole waiting list
    # loaded to find this row in Python: rows ahead are those that
    # joined earlier, ties broken by id (the FIFO order the list
    # read returned), plus this row itself.
    ahead = store.conn.execute(
        "SELECT COUNT(*) FROM session_waitlist"
        " WHERE session_id = ? AND status = 'waiting'"
        " AND (joined_at < ? OR (joined_at = ? AND id < ?))",
        (session_id, entry["joined_at"], entry["joined_at"], entry["id"]),
    ).fetchone()[0]
    entry["position"] = int(ahead) + 1
    return entry


def promote_waitlist(store: Store, session_id: int, at: datetime) -> Record:
    """Offer a freed place to the longest-waiting skater for 2 hours."""
    session = store.get("sessions", session_id)
    if places_left(store, session) < 1:
        raise ConflictError(f"session #{session_id} is still full")
    waiting = store.list(
        "session_waitlist",
        where={"session_id": session_id, "status": "waiting"},
        order="joined_at",
        limit=1,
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
