"""Party host swaps and feedback follow-up.

Split from ``parties_hosts`` at the follow-up seam: rosters
and feedback stay there; swaps to a named replacement and the
manager follow-up call record live here. ``parties`` imports
the handlers below into its registry unchanged.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.parties_hosts import HOST_ROLES
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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

FOLLOWUP_SPECS = (SWAP_SPEC, FOLLOWUP_SPEC)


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


host_swap = commands.delegate(
    swap_host,
    "host_id:int",
    "replacement_name",
    "reason",
    "swapped_at",
    "@actor",
)


feedback_followup = commands.delegate(
    record_followup,
    "feedback_id:int",
    "called_at",
    "@actor",
    "outcome",
    "note?",
    "refund_offered_cents:int=0",
)


feedback_position = commands.delegate(followup_position, "feedback_id:int")
