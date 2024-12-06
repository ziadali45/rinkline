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


@commands.options("booking_id", "host_name", "role", "starts_at", "ends_at")
def host_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Roster a party host."""
    return roster_host(
        ctx.store,
        commands.require_int(args, "booking_id"),
        commands.require(args, "host_name"),
        commands.require(args, "role"),
        commands.require(args, "starts_at"),
        commands.require(args, "ends_at"),
    )


@commands.options("booking_id")
def staffing(ctx: commands.Context, args: commands.Args) -> Record:
    """Host cover for a party, shortfall named."""
    return party_staffing(ctx.store, commands.require_int(args, "booking_id"))


@commands.options("booking_id", "submitted_at", "rating", "comment", "contact_email")
def feedback_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Record party feedback after the party ends."""
    return record_feedback(
        ctx.store,
        commands.require_int(args, "booking_id"),
        commands.require(args, "submitted_at"),
        commands.require_int(args, "rating"),
        args.get("comment", ""),
        args.get("contact_email", ""),
    )


@commands.options("id", "at")
def feedback_review(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark feedback reviewed (manager)."""
    return review_feedback(
        ctx.store, commands.require_int(args, "id"), ctx.actor.name, commands.require(args, "at")
    )


# -- host swaps and feedback follow-up (depth) -----------------------
FOLLOWUP_OUTCOMES = ("reached", "no_answer", "refund_offered", "rebooked", "closed_no_action")


def _validate_swap(store: Store, values: Record) -> None:
    host = store.get("party_hosts", int(values["host_id"]))
    if creating(values):
        if host["status"] not in ("rostered", "confirmed"):
            raise ConflictError(f"host #{host['id']} is {host['status']}; cannot swap")
        booking = store.get("party_bookings", int(host["booking_id"]))
        if parse_ts(str(values["swapped_at"]), "swapped_at") >= parse_ts(str(booking["starts_at"])):
            raise ConflictError("a host swap must be recorded before the party starts")
        replacement = str(values["replacement_name"]).strip()
        if replacement.lower() == str(host["host_name"]).lower():
            raise ValidationError("replacement_name must differ from the rostered host")
        for other in store.list("party_hosts", where={"booking_id": booking["id"]}):
            same = str(other["host_name"]).lower() == replacement.lower()
            if same and other["status"] in ("rostered", "confirmed"):
                raise ConflictError(f"{replacement!r} is already rostered for this party")


def _validate_followup(store: Store, values: Record) -> None:
    feedback = store.get("party_feedback", int(values["feedback_id"]))
    if creating(values):
        if feedback["status"] != "flagged":
            raise ConflictError(
                f"feedback #{feedback['id']} is {feedback['status']}; "
                "follow-up calls are for flagged feedback"
            )
        if parse_ts(str(values["called_at"]), "called_at") < parse_ts(
            str(feedback["submitted_at"])
        ):
            raise ValidationError("called_at cannot precede the feedback submission")


SWAP_SPEC = spec(
    "party_host_swaps",
    host_id=ref(),
    original_name=text(),
    replacement_name=text(),
    role=text(choices=HOST_ROLES),
    reason=text(max_length=300),
    swapped_at=stamp(),
    recorded_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_swap,
)

FOLLOWUP_SPEC = spec(
    "party_feedback_followups",
    feedback_id=ref(),
    called_at=stamp(),
    caller_name=text(),
    outcome=text(choices=FOLLOWUP_OUTCOMES),
    note=text(max_length=500, required=False, default=""),
    refund_offered_cents=count(minimum=0, maximum=1_000_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_followup,
)

HOST_SPECS = (HOST_SPEC, FEEDBACK_SPEC, SWAP_SPEC, FOLLOWUP_SPEC)


def swap_host(
    store: Store,
    host_id: int,
    replacement_name: str,
    reason: str,
    swapped_at: str,
    recorded_by: str,
) -> Record:
    """Swap a rostered host for a named replacement, same window/role.

    The swap row and the roster change commit together; the
    replacement inherits the exact window so cover cannot shrink.
    """
    parse_ts(swapped_at, "swapped_at")
    host = store.get("party_hosts", host_id)
    with store.transaction():
        swap = store.create(
            "party_host_swaps",
            {
                "host_id": host_id,
                "original_name": host["host_name"],
                "replacement_name": replacement_name,
                "role": host["role"],
                "reason": reason,
                "swapped_at": swapped_at,
                "recorded_by": recorded_by,
            },
        )
        updated = store.update("party_hosts", host_id, {"host_name": replacement_name})
    swap["booking_id"] = updated["booking_id"]
    swap["window_starts_at"] = updated["starts_at"]
    swap["window_ends_at"] = updated["ends_at"]
    return swap


def record_followup(
    store: Store,
    feedback_id: int,
    called_at: str,
    caller_name: str,
    outcome: str,
    note: str = "",
    refund_offered_cents: int = 0,
) -> Record:
    """Record the manager call that flagged feedback requires."""
    parse_ts(called_at, "called_at")
    if outcome == "refund_offered" and refund_offered_cents < 1:
        raise ValidationError("refund_offered outcome needs refund_offered_cents >= 1")
    if outcome != "refund_offered" and refund_offered_cents:
        raise ValidationError("refund_offered_cents only applies to a refund_offered outcome")
    return store.create(
        "party_feedback_followups",
        {
            "feedback_id": feedback_id,
            "called_at": called_at,
            "caller_name": caller_name,
            "outcome": outcome,
            "note": note,
            "refund_offered_cents": refund_offered_cents,
        },
    )


def followup_position(store: Store, feedback_id: int) -> Record:
    """Whether flagged feedback may be reviewed yet, and why not."""
    feedback = store.get("party_feedback", feedback_id)
    calls = [
        row
        for row in store.list("party_feedback_followups", where={"feedback_id": feedback_id})
        if row["status"] == "recorded"
    ]
    reached = [row for row in calls if row["outcome"] != "no_answer"]
    return {
        "feedback_id": feedback_id,
        "feedback_status": feedback["status"],
        "rating": feedback["rating"],
        "calls_recorded": len(calls),
        "calls_reached": len(reached),
        "refund_offered_cents": commands.total_cents(calls, "refund_offered_cents"),
        "reviewable": feedback["status"] != "flagged" or bool(reached),
    }


list_swaps = commands.lister("party_host_swaps", order="swapped_at", int_filters=("host_id",))
list_followups = commands.lister(
    "party_feedback_followups", order="called_at", int_filters=("feedback_id",)
)


@commands.options("host_id", "replacement_name", "reason", "swapped_at")
def host_swap(ctx: commands.Context, args: commands.Args) -> Record:
    """Swap a rostered host before the party starts (manager)."""
    return swap_host(
        ctx.store,
        commands.require_int(args, "host_id"),
        commands.require(args, "replacement_name"),
        commands.require(args, "reason"),
        commands.require(args, "swapped_at"),
        ctx.actor.name,
    )


@commands.options("feedback_id", "called_at", "outcome", "note", "refund_offered_cents")
def feedback_followup(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a follow-up call on flagged feedback (manager)."""
    return record_followup(
        ctx.store,
        commands.require_int(args, "feedback_id"),
        commands.require(args, "called_at"),
        ctx.actor.name,
        commands.require(args, "outcome"),
        args.get("note", ""),
        commands.optional_int(args, "refund_offered_cents", 0),
    )


@commands.options("feedback_id")
def feedback_position(ctx: commands.Context, args: commands.Args) -> Record:
    """Follow-up position on one feedback entry (manager)."""
    return followup_position(ctx.store, commands.require_int(args, "feedback_id"))
