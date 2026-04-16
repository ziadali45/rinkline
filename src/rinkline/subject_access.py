"""Subject access requests: data rights with a hard deadline.

Rules unique to this slice:
- A request states when it was received; the response deadline
  is exactly 30 calendar days later, derived once and stored,
  so nobody re-derives it differently in a hurry. An extension
  is a recorded decision with a new explicit date and a reason,
  never a quiet edit of the deadline.
- Identity must be verified before disclosure: fulfilling a
  request whose identity check is not recorded is refused in
  its transaction. The requester name is sensitive and the
  whole register is admin-only past the catalogue.
- Refusal needs a stated exemption ground from the closed list;
  "refused" with no ground is not a lawful answer and the
  register refuses to record it.
- Overdue is judged against a stated ``--at`` date, and the
  summary counts late fulfilments separately from on-time ones.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

REQUEST_KINDS = ("access", "erasure", "rectification", "portability", "restriction")
EXEMPTIONS = ("legal_hold", "third_party_rights", "crime_prevention", "manifestly_unfounded")
DEADLINE_DAYS = 30
MAX_EXTENSION_DAYS = 60


def deadline_for(received_at: str) -> str:
    """Response deadline exactly 30 calendar days after receipt."""
    return format_ts(parse_ts(received_at, "received_at") + timedelta(days=DEADLINE_DAYS))


def days_left(deadline_at: str, at: str) -> int:
    """Whole days to the deadline at the stated moment."""
    deadline = parse_ts(deadline_at, "deadline_at")
    judged = parse_ts(at, "at")
    return (deadline - judged).days


REQUEST_SPEC = spec(
    "subject_requests",
    requester_name=text(max_length=80),
    kind=text(choices=REQUEST_KINDS),
    received_at=stamp(),
    deadline_at=stamp(),
    identity_verified_at=stamp(required=False),
    fulfilled_at=stamp(required=False),
    exemption=text(choices=EXEMPTIONS, required=False),
    status=status("received", ("received", "in_progress", "fulfilled", "refused", "withdrawn")),
    transitions={
        "received": ("in_progress", "fulfilled", "refused", "withdrawn"),
        "in_progress": ("fulfilled", "refused", "withdrawn"),
    },
)

EXTENSION_SPEC = recorded_spec(
    "subject_request_extensions",
    request_id=ref(),
    decided_at=stamp(),
    new_deadline_at=stamp(),
    reason=text(max_length=200),
)

DISCLOSURE_SPEC = recorded_spec(
    "subject_disclosures",
    request_id=ref(),
    disclosed_at=stamp(),
    records_sent=count(maximum=10_000_000),
    channel=text(choices=("secure_link", "post", "in_person", "email")),
    operator_name=text(max_length=80),
)

SPECS = specs_of(REQUEST_SPEC, EXTENSION_SPEC, DISCLOSURE_SPEC)


# -- service layer ---------------------------------------------------
def lodge_request(store: Store, requester_name: str, kind: str, received_at: str) -> Record:
    """Lodge a request; the 30-day deadline is derived once."""
    parse_ts(received_at, "received_at")
    entry = store.add(
        "subject_requests",
        requester_name=requester_name,
        kind=kind,
        received_at=received_at,
        deadline_at=deadline_for(received_at),
    )
    return entry


def verify_identity(store: Store, request_id: int, verified_at: str) -> Record:
    """Record the identity check disclosure depends on."""
    parse_ts(verified_at, "verified_at")
    with store.transaction():
        request = store.get_in(
            "subject_requests", request_id, ("received", "in_progress"), "subject request"
        )
        if parse_ts(verified_at, "verified_at") < parse_ts(str(request["received_at"])):
            raise ValidationError("verified_at cannot sit before received_at")
        entry = store.update("subject_requests", request_id, {"identity_verified_at": verified_at})
        if request["status"] == "received":
            entry = store.transition("subject_requests", request_id, "in_progress")
    return entry


def extend_deadline(
    store: Store, request_id: int, decided_at: str, new_deadline_at: str, reason: str
) -> Record:
    """Extend by recorded decision, at most 60 days past receipt."""
    parse_ts(decided_at, "decided_at")
    new_deadline = parse_ts(new_deadline_at, "new_deadline_at")
    with store.transaction():
        request = store.get_in(
            "subject_requests", request_id, ("received", "in_progress"), "subject request"
        )
        ceiling = parse_ts(str(request["received_at"])) + timedelta(
            days=DEADLINE_DAYS + MAX_EXTENSION_DAYS
        )
        if new_deadline <= parse_ts(str(request["deadline_at"])):
            raise ValidationError("new_deadline_at must sit after the current deadline")
        if new_deadline > ceiling:
            raise ValidationError(
                f"extension passes the {DEADLINE_DAYS + MAX_EXTENSION_DAYS}-day ceiling"
            )
        entry = store.add(
            "subject_request_extensions",
            request_id=request_id,
            decided_at=decided_at,
            new_deadline_at=new_deadline_at,
            reason=reason,
        )
        store.update("subject_requests", request_id, {"deadline_at": new_deadline_at})
    entry["deadline_at"] = new_deadline_at
    return entry


def fulfil_request(
    store: Store,
    request_id: int,
    fulfilled_at: str,
    records_sent: int,
    channel: str,
    operator_name: str,
) -> Record:
    """Fulfil a verified request and record the disclosure."""
    fulfilled = parse_ts(fulfilled_at, "fulfilled_at")
    with store.transaction():
        request = store.get_in(
            "subject_requests", request_id, ("received", "in_progress"), "subject request"
        )
        if not request["identity_verified_at"]:
            raise ConflictError("identity is not verified; disclosure is refused")
        entry = store.add(
            "subject_disclosures",
            request_id=request_id,
            disclosed_at=fulfilled_at,
            records_sent=records_sent,
            channel=channel,
            operator_name=operator_name,
        )
        store.transition(
            "subject_requests", request_id, "fulfilled", {"fulfilled_at": fulfilled_at}
        )
    entry["late"] = fulfilled > parse_ts(str(request["deadline_at"]))
    entry["days_left"] = days_left(str(request["deadline_at"]), fulfilled_at)
    return entry


def refuse_request(store: Store, request_id: int, exemption: str, decided_at: str) -> Record:
    """Refuse only on a stated exemption ground."""
    parse_ts(decided_at, "decided_at")
    if exemption not in EXEMPTIONS:
        raise ValidationError(f"exemption must be one of {', '.join(EXEMPTIONS)}: {exemption!r}")
    with store.transaction():
        store.get_in("subject_requests", request_id, ("received", "in_progress"), "subject request")
        return store.transition(
            "subject_requests",
            request_id,
            "refused",
            {"exemption": exemption, "fulfilled_at": decided_at},
        )


def overdue_requests(store: Store, at: datetime) -> list[Record]:
    """Open requests past deadline at the stated moment.

    One bound query: open statuses in an ``IN`` set and the
    deadline compared in SQL, so only overdue rows leave the
    database. ``deadline_at < at`` is exactly the old
    ``days_left(...) < 0`` test (a deadline one second past is
    already a whole day overdue by floor division). The stable
    re-sort keeps the old received-then-in-progress grouping,
    each group in deadline order.
    """
    open_rows = store.list_compared(
        "subject_requests",
        "deadline_at",
        "<",
        format_ts(at),
        where={"status": ("received", "in_progress")},
        order="deadline_at",
    )
    rank = {"received": 0, "in_progress": 1}
    open_rows.sort(key=lambda request: rank[str(request["status"])])
    return [
        {
            "request_id": request["id"],
            "kind": request["kind"],
            "deadline_at": request["deadline_at"],
            "days_overdue": -days_left(str(request["deadline_at"]), format_ts(at)),
        }
        for request in open_rows
    ]


def request_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Requests by kind and outcome, disclosures, extensions."""
    w = store.window(start, end)
    return {
        "received": w.count("subject_requests", "received_at"),
        "fulfilled": w.count("subject_requests", "received_at", status="fulfilled"),
        "refused": w.count("subject_requests", "received_at", status="refused"),
        "withdrawn": w.count("subject_requests", "received_at", status="withdrawn"),
        "extensions": w.count("subject_request_extensions", "decided_at"),
        "disclosures": w.count("subject_disclosures", "disclosed_at"),
        "records_sent": w.total("subject_disclosures", "records_sent", "disclosed_at"),
        "by_kind": w.groups("subject_requests", "kind", REQUEST_KINDS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    request_kinds=REQUEST_KINDS,
    exemptions=EXEMPTIONS,
    deadline_days=DEADLINE_DAYS,
    max_extension_days=MAX_EXTENSION_DAYS,
)
list_requests = commands.lister("subject_requests", order="deadline_at", filters=("kind", "status"))
lodge = commands.delegate(lodge_request, "requester_name", "kind", "received_at")
verify = commands.delegate(verify_identity, "id:int", "verified_at")
extend = commands.delegate(extend_deadline, "id:int", "decided_at", "new_deadline_at", "reason")
fulfil = commands.delegate(
    fulfil_request,
    "id:int",
    "fulfilled_at",
    "records_sent:int",
    "channel",
    "operator_name",
)
refuse = commands.delegate(refuse_request, "id:int", "exemption", "decided_at")
overdue = commands.delegate(overdue_requests, "at:date")
withdraw = commands.dated_transitioner("subject_requests", "withdrawn")
summary = commands.delegate(request_summary, "window")

COMMANDS = commands.registry(
    "subjectaccess",
    ("catalogue", "Request kinds, exemptions, deadlines.", catalogue),
    ("requests", "Subject request register (admin).", list_requests),
    ("lodge", "Lodge a subject request (admin).", lodge),
    ("verify", "Verify requester identity (admin).", verify),
    ("extend", "Extend a deadline (admin).", extend),
    ("fulfil", "Fulfil a verified request (admin).", fulfil),
    ("refuse", "Refuse on an exemption ground (admin).", refuse),
    ("overdue", "Open requests past deadline (admin).", overdue),
    ("withdraw", "Withdraw a request (admin).", withdraw),
    ("summary", "Subject access summary (admin).", summary),
)
