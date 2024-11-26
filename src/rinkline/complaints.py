"""Complaints: acknowledgement, investigation, resolution.

Rules unique to this slice:
- Every complaint is acknowledged within one working day and
  answered within a severity clock: safety complaints in 48
  hours, service in five days, minor in ten. The deadlines are
  computed from the received timestamp and stored, so an overdue
  complaint is a query, not an opinion.
- A complaint about a named staff member cannot be investigated
  by that member or their recorded line manager; the investigator
  is named on the investigation row and the conflict is refused.
- Compensation is exact cents capped by severity (safety 50,000,
  service 20,000, minor 5,000); a goodwill gesture above the cap
  needs a new policy, not a bigger number typed here.
- Closing a complaint requires a resolution outcome and the
  complainant told: the told-at timestamp is part of the close,
  and closing before telling is refused.
- Complainant names, contact details, and staff named are
  sensitive: manager-only throughout.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SEVERITIES = ("safety", "service", "minor")
RESPONSE_HOURS = {"safety": 48, "service": 120, "minor": 240}
COMPENSATION_CAP_CENTS = {"safety": 50_000, "service": 20_000, "minor": 5_000}
ACK_HOURS = 24
OUTCOMES = ("upheld", "partly_upheld", "not_upheld", "withdrawn")
CATEGORIES = ("ice_quality", "staff", "pricing", "cleanliness", "safety", "other")


def response_deadline(severity: str, received_at: str) -> str:
    try:
        hours = RESPONSE_HOURS[severity]
    except KeyError:
        raise ValidationError(f"unknown severity {severity!r}") from None
    return format_ts(parse_ts(received_at, "received_at") + timedelta(hours=hours))


def compensation_cap(severity: str) -> int:
    try:
        return COMPENSATION_CAP_CENTS[severity]
    except KeyError:
        raise ValidationError(f"unknown severity {severity!r}") from None


def _complaint(store: Store, complaint_id: int) -> Record:
    return store.get("complaints", complaint_id)


def _validate_complaint(_store: Store, values: Record) -> None:
    values["response_due_at"] = response_deadline(
        str(values["severity"]), str(values["received_at"])
    )
    values["ack_due_at"] = format_ts(
        parse_ts(str(values["received_at"])) + timedelta(hours=ACK_HOURS)
    )


def _validate_investigation(store: Store, values: Record) -> None:
    if not creating(values):
        return
    complaint = _complaint(store, int(values["complaint_id"]))
    if complaint["status"] in ("closed", "withdrawn"):
        raise ConflictError(f"complaint #{complaint['id']} is {complaint['status']}")
    investigator = str(values["investigator_name"]).lower()
    if investigator == str(complaint["staff_named"]).lower() and complaint["staff_named"]:
        raise ConflictError("the staff member named cannot investigate the complaint")
    if investigator == str(values["line_manager_name"]).lower() and values["line_manager_name"]:
        raise ConflictError("the named member's line manager cannot investigate either")


def _validate_resolution(store: Store, values: Record) -> None:
    if not creating(values):
        return
    complaint = _complaint(store, int(values["complaint_id"]))
    if complaint["status"] != "investigating":
        raise ConflictError(
            f"complaint #{complaint['id']} is {complaint['status']}, not investigating"
        )
    cap = compensation_cap(str(complaint["severity"]))
    if int(values["compensation_cents"]) > cap:
        raise ValidationError(
            f"compensation for a {complaint['severity']} complaint caps at {cap} cents"
        )
    if parse_ts(str(values["complainant_told_at"])) < parse_ts(str(values["resolved_at"])):
        raise ValidationError("the complainant is told after resolution, not before")


COMPLAINT_SPEC = spec(
    "complaints",
    complainant_name=text(),
    contact_email=email(),
    received_at=stamp(),
    category=text(choices=CATEGORIES),
    severity=text(choices=SEVERITIES),
    summary=text(max_length=500),
    staff_named=text(required=False, default=""),
    ack_due_at=stamp(required=False),
    response_due_at=stamp(required=False),
    acknowledged_at=stamp(required=False),
    status=status("received", ("received", "acknowledged", "investigating", "closed", "withdrawn")),
    transitions={
        "received": ("acknowledged", "withdrawn"),
        "acknowledged": ("investigating", "withdrawn"),
        "investigating": ("closed", "withdrawn"),
    },
    validate=_validate_complaint,
)

INVESTIGATION_SPEC = spec(
    "complaint_investigations",
    complaint_id=ref(),
    investigator_name=text(),
    line_manager_name=text(required=False, default=""),
    started_at=stamp(),
    findings=text(max_length=1000, required=False, default=""),
    status=status("open", ("open", "complete")),
    transitions={"open": ("complete",)},
    validate=_validate_investigation,
)

RESOLUTION_SPEC = spec(
    "complaint_resolutions",
    complaint_id=ref(),
    resolved_at=stamp(),
    outcome=text(choices=OUTCOMES),
    compensation_cents=money(default=0),
    complainant_told_at=stamp(),
    resolved_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_resolution,
)

SPECS = {s.table: s for s in (COMPLAINT_SPEC, INVESTIGATION_SPEC, RESOLUTION_SPEC)}


# -- service layer ---------------------------------------------------
def acknowledge(store: Store, complaint_id: int, acknowledged_at: str) -> Record:
    """Acknowledge a complaint; lateness against the clock is shown."""
    moment = parse_ts(acknowledged_at, "acknowledged_at")
    complaint = _complaint(store, complaint_id)
    updated = store.transition(
        "complaints",
        complaint_id,
        "acknowledged",
        {"acknowledged_at": acknowledged_at},
    )
    updated["ack_late"] = moment > parse_ts(str(complaint["ack_due_at"]))
    return updated


def investigate(
    store: Store,
    complaint_id: int,
    investigator_name: str,
    line_manager_name: str,
    started_at: str,
) -> Record:
    """Open an investigation and move the complaint, atomically."""
    parse_ts(started_at, "started_at")
    with store.transaction():
        row = store.create(
            "complaint_investigations",
            {
                "complaint_id": complaint_id,
                "investigator_name": investigator_name,
                "line_manager_name": line_manager_name,
                "started_at": started_at,
            },
        )
        store.transition("complaints", complaint_id, "investigating")
    return row


def resolve(
    store: Store,
    complaint_id: int,
    resolved_at: str,
    outcome: str,
    compensation_cents: int,
    complainant_told_at: str,
    resolved_by: str,
) -> Record:
    """Record the resolution and close the complaint together."""
    parse_ts(resolved_at, "resolved_at")
    parse_ts(complainant_told_at, "complainant_told_at")
    with store.transaction():
        row = store.create(
            "complaint_resolutions",
            {
                "complaint_id": complaint_id,
                "resolved_at": resolved_at,
                "outcome": outcome,
                "compensation_cents": compensation_cents,
                "complainant_told_at": complainant_told_at,
                "resolved_by": resolved_by,
            },
        )
        store.transition("complaints", complaint_id, "closed")
    complaint = _complaint(store, complaint_id)
    row["response_late"] = parse_ts(resolved_at) > parse_ts(str(complaint["response_due_at"]))
    return row


def overdue_complaints(store: Store, at: datetime) -> list[Record]:
    """Open complaints past their response deadline at a date."""
    rows = []
    for row in store.list("complaints", order="response_due_at"):
        if row["status"] in ("closed", "withdrawn"):
            continue
        if parse_ts(str(row["response_due_at"])) < at:
            row = dict(row)
            row["hours_overdue"] = int(
                (at - parse_ts(str(row["response_due_at"]))).total_seconds() // 3600
            )
            rows.append(row)
    return rows


def complaints_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Complaint volume, outcomes, and compensation (manager)."""
    received = store.list_between("complaints", "received_at", format_ts(start), format_ts(end))
    resolutions = store.list_between(
        "complaint_resolutions",
        "resolved_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    return {
        "received": len(received),
        "by_severity": commands.counts_by(received, "severity", SEVERITIES),
        "by_category": commands.counts_by(received, "category", CATEGORIES),
        "closed": commands.count_where(received, "status", "closed"),
        "upheld": commands.count_where(resolutions, "outcome", "upheld"),
        "compensation_cents": commands.total_cents(resolutions, "compensation_cents"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    severities=SEVERITIES,
    categories=CATEGORIES,
    response_hours=RESPONSE_HOURS,
    compensation_cap_cents=COMPENSATION_CAP_CENTS,
    ack_hours=ACK_HOURS,
)
list_complaints = commands.lister(
    "complaints", order="received_at", filters=("status", "severity", "category")
)
show_complaint = commands.shower("complaints")
record = commands.creator(
    "complaints",
    (
        "complainant_name",
        "contact_email",
        "received_at",
        "category",
        "severity",
        "summary",
        "staff_named",
    ),
)
list_investigations = commands.lister(
    "complaint_investigations", order="started_at", int_filters=("complaint_id",)
)
list_resolutions = commands.lister(
    "complaint_resolutions", order="resolved_at", int_filters=("complaint_id",)
)


@commands.options("id", "acknowledged_at")
def ack(ctx: commands.Context, args: commands.Args) -> Record:
    """Acknowledge a complaint against its clock (manager)."""
    return acknowledge(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "acknowledged_at"),
    )


@commands.options("complaint_id", "investigator_name", "line_manager_name", "started_at")
def investigate_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Open an investigation (manager)."""
    return investigate(
        ctx.store,
        commands.require_int(args, "complaint_id"),
        commands.require(args, "investigator_name"),
        args.get("line_manager_name", ""),
        commands.require(args, "started_at"),
    )


@commands.options(
    "complaint_id", "resolved_at", "outcome", "compensation_cents", "complainant_told_at"
)
def resolve_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Resolve and close a complaint (manager)."""
    return resolve(
        ctx.store,
        commands.require_int(args, "complaint_id"),
        commands.require(args, "resolved_at"),
        commands.require(args, "outcome"),
        commands.optional_int(args, "compensation_cents", 0),
        commands.require(args, "complainant_told_at"),
        ctx.actor.name,
    )


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Complaints past their response deadline (manager)."""
    return overdue_complaints(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Complaint summary over a window (manager)."""
    start, end = commands.date_window(args)
    return complaints_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "complaints",
    ("catalogue", "Severities, clocks, compensation caps.", catalogue),
    ("record", "Record a complaint (manager).", record),
    ("list", "Complaint register (manager).", list_complaints),
    ("show", "Show one complaint (manager).", show_complaint),
    ("ack", "Acknowledge a complaint (manager).", ack),
    ("investigate", "Open an investigation (manager).", investigate_cmd),
    ("investigations", "Investigation register (manager).", list_investigations),
    ("resolve", "Resolve and close (manager).", resolve_cmd),
    ("resolutions", "Resolution register (manager).", list_resolutions),
    ("overdue", "Complaints past deadline (manager).", overdue),
    ("summary", "Complaint summary over a window (manager).", summary),
)
