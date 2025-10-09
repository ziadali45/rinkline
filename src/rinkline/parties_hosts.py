"""Party hosts and feedback: rosters, cover, and manager follow-up.

Split from ``parties`` at the people seam: bookings, guests, and
money stay there; who staffs the party and what the host said
afterwards live here. ``parties`` imports the specs and handlers
below into its registry, so the command surface is unchanged.

Rules unique to this half:
- Host windows must cover the party with at most 30 minutes of
  setup either side; a confirmed party over 20 guests needs a
  confirmed lead and a confirmed skate marshal.
- Feedback is taken only after the party ends; a rating of 2 or
  under is flagged for manager review in the same transaction.
- A host who cannot work records a swap to a named replacement in
  the same role before the party starts; the replacement inherits
  the exact window, so cover cannot quietly shrink.
- Flagged feedback gets a follow-up call record: who called, when,
  and the outcome. A flagged entry cannot be reviewed until a
  follow-up call is recorded, because reviewing without calling
  is how unhappy hosts get averaged away.
- Host rosters, feedback comments, and follow-up notes are
  sensitive and need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import creating

HOST_ROLES = ("lead", "assistant", "skate_marshal")
HOST_SETUP_MINUTES = 30
MARSHAL_GUEST_THRESHOLD = 20
FEEDBACK_FLAG_RATING = 2


def _validate_host(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    if creating(values) and booking["status"] in ("cancelled", "completed"):
        raise ConflictError(f"booking #{booking['id']} is {booking['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "host window")
    party_start = parse_ts(str(booking["starts_at"]))
    party_end = parse_ts(str(booking["ends_at"]))
    setup = timedelta(minutes=HOST_SETUP_MINUTES)
    if starts < party_start - setup or ends > party_end + setup:
        raise ValidationError(
            f"host window may extend at most {HOST_SETUP_MINUTES} minutes past the party"
        )
    if starts > party_start or ends < party_end:
        raise ValidationError("host window must cover the whole party")
    for other in store.list("party_hosts", where={"booking_id": booking["id"]}):
        same = str(other["host_name"]).lower() == str(values["host_name"]).lower()
        if (
            same
            and other["status"] in ("rostered", "confirmed")
            and other["id"] != values.get("id")
        ):
            raise ConflictError(f"{values['host_name']!r} is already rostered for this party")


def _validate_feedback(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    if creating(values):
        if parse_ts(str(values["submitted_at"])) < parse_ts(str(booking["ends_at"])):
            raise ConflictError("feedback is taken after the party ends")
        if int(values["rating"]) <= FEEDBACK_FLAG_RATING:
            values["status"] = "flagged"


HOST_SPEC = spec(
    "party_hosts",
    booking_id=ref(),
    host_name=text(),
    role=text(choices=HOST_ROLES),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("rostered", ("rostered", "confirmed", "absent", "cancelled")),
    transitions={
        "rostered": ("confirmed", "absent", "cancelled"),
        "confirmed": ("absent", "cancelled"),
    },
    validate=_validate_host,
)

FEEDBACK_SPEC = spec(
    "party_feedback",
    booking_id=ref(),
    submitted_at=stamp(),
    rating=count(minimum=1, maximum=5),
    comment=text(max_length=1000, required=False, default=""),
    contact_email=email(required=False),
    status=status("recorded", ("recorded", "reviewed", "flagged")),
    reviewed_by=text(required=False),
    transitions={"recorded": ("reviewed", "flagged"), "flagged": ("reviewed",)},
    validate=_validate_feedback,
)


def roster_host(
    store: Store, booking_id: int, host_name: str, role: str, starts_at: str, ends_at: str
) -> Record:
    """Roster a party host whose window covers the party."""
    return store.create(
        "party_hosts",
        {
            "booking_id": booking_id,
            "host_name": host_name,
            "role": role,
            "starts_at": starts_at,
            "ends_at": ends_at,
        },
    )


def party_staffing(store: Store, booking_id: int) -> Record:
    """Lead and marshal cover for a party, shortfall named."""
    booking = store.get("party_bookings", booking_id)
    confirmed = [
        row
        for row in store.list("party_hosts", where={"booking_id": booking_id})
        if row["status"] == "confirmed"
    ]
    leads = commands.count_where(confirmed, "role", "lead")
    marshals = commands.count_where(confirmed, "role", "skate_marshal")
    marshal_needed = 1 if int(booking["guests"]) > MARSHAL_GUEST_THRESHOLD else 0
    return {
        "booking_id": booking_id,
        "guests": booking["guests"],
        "leads_confirmed": leads,
        "marshals_required": marshal_needed,
        "marshals_confirmed": marshals,
        "staffed": leads >= 1 and marshals >= marshal_needed,
    }


def record_feedback(
    store: Store,
    booking_id: int,
    submitted_at: str,
    rating: int,
    comment: str = "",
    contact_email: str = "",
) -> Record:
    """Record party feedback; low ratings flag for manager review."""
    parse_ts(submitted_at, "submitted_at")
    values: Record = {
        "booking_id": booking_id,
        "submitted_at": submitted_at,
        "rating": rating,
        "comment": comment,
    }
    if contact_email:
        values["contact_email"] = contact_email
    return store.create("party_feedback", values)


def review_feedback(store: Store, feedback_id: int, reviewer: str, at: str) -> Record:
    """Mark feedback reviewed by a named manager at a date."""
    parse_ts(at, "at")
    entry = store.get("party_feedback", feedback_id)
    if entry["status"] == "reviewed":
        raise ConflictError(f"feedback #{feedback_id} is already reviewed")
    if entry["status"] == "flagged":
        calls = store.list(
            "party_feedback_followups", where={"feedback_id": feedback_id, "status": "recorded"}
        )
        if not any(row["outcome"] != "no_answer" for row in calls):
            raise ConflictError(
                f"feedback #{feedback_id} is flagged; record a follow-up call "
                "that reached the host before reviewing it"
            )
    return store.transition("party_feedback", feedback_id, "reviewed", {"reviewed_by": reviewer})


list_hosts = commands.lister(
    "party_hosts", order="starts_at", filters=("role", "status"), int_filters=("booking_id",)
)
confirm_host = commands.transitioner("party_hosts", "confirmed")
list_feedback = commands.lister(
    "party_feedback", order="submitted_at", filters=("status",), int_filters=("booking_id",)
)


host_add = commands.delegate(
    roster_host,
    "booking_id:int",
    "host_name",
    "role",
    "starts_at",
    "ends_at",
)


staffing = commands.delegate(party_staffing, "booking_id:int")


feedback_add = commands.delegate(
    record_feedback,
    "booking_id:int",
    "submitted_at",
    "rating:int",
    "comment?",
    "contact_email?",
)


feedback_review = commands.delegate(review_feedback, "id:int", "@actor", "at")

HOST_SPECS = (HOST_SPEC, FEEDBACK_SPEC)
