"""Safety incidents: reports, witnesses, and corrective actions.

Rules unique to this slice:
- Severity runs 1 (near miss) to 5 (ambulance). Severity 4+ always
  requires follow-up, whatever the reporter ticked, and escalation
  is reserved for severity 3+; minor incidents are handled at
  triage instead of paging a manager.
- Resolving demands a resolution note — "done" is not an audit
  trail — and triage stamps who picked the incident up. A severity
  4+ incident cannot resolve while a corrective action is still
  unverified, so the follow-up it forced cannot be waved away.
- Witness statements are taken by name with an explicit date and
  the taker stamped from the authenticated actor. A witness cannot
  be the reporter restating their own account, one live statement
  per witness per incident, and statements for a resolved incident
  are refused. Witness names and contact emails are sensitive, so
  the register needs a manager even though taking a statement is
  operator work.
- Corrective actions carry an owner, a priority, and a due date
  inside a window set by priority (critical 2 days, high 7,
  normal 30, low 90). Completion needs evidence text; verification
  is a second pair of eyes — the verifier may not be the owner.
- The summary counts by category and severity band over an
  explicit window and names overdue actions at an explicit date.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate. Validation that needs the
  database runs inside the store transaction.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, ref, spec, stamp, status, text
from rinkline.store_spec import creating

CATEGORIES = ("fall", "collision", "medical", "equipment", "other")
FOLLOW_UP_SEVERITY = 4
ESCALATION_SEVERITY = 3
ACTION_PRIORITIES = ("low", "normal", "high", "critical")
ACTION_DUE_DAYS = {"critical": 2, "high": 7, "normal": 30, "low": 90}
MIN_STATEMENT_CHARS = 20
MIN_EVIDENCE_CHARS = 10


def action_due_limit(priority: str, opened_at: str) -> str:
    """Latest honest due date for an action priority, exact days."""
    try:
        days = ACTION_DUE_DAYS[priority]
    except KeyError:
        raise ValidationError(f"unknown action priority {priority!r}") from None
    return format_ts(parse_ts(opened_at, "opened_at") + timedelta(days=days))


def severity_band(severity: int) -> str:
    """Reporting band for a severity: minor, serious, or major."""
    if not 1 <= severity <= 5:
        raise ValidationError(f"severity must be 1-5: {severity}")
    if severity >= FOLLOW_UP_SEVERITY:
        return "major"
    return "serious" if severity == ESCALATION_SEVERITY else "minor"


def _validate_report(store: Store, values: Record) -> None:
    if values.get("sheet_id") is not None:
        store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    if int(values["severity"]) >= FOLLOW_UP_SEVERITY:
        values["follow_up_required"] = 1
    if len(str(values["description"]).strip()) < 10:
        raise ValidationError("description needs at least 10 characters of detail")


def _validate_witness(store: Store, values: Record) -> None:
    incident = store.get("safety_incidents", int(values["incident_id"]))
    if creating(values) and incident["status"] == "resolved":
        raise ConflictError(f"incident #{incident['id']} is resolved; statements are closed")
    if str(values["witness_name"]).strip().lower() == str(incident["reported_by"]).lower():
        raise ValidationError("the reporter cannot witness their own report")
    if len(str(values["statement"]).strip()) < MIN_STATEMENT_CHARS:
        raise ValidationError(f"statement needs at least {MIN_STATEMENT_CHARS} characters")
    for other in store.list("incident_witnesses", where={"incident_id": incident["id"]}):
        same = str(other["witness_name"]).lower() == str(values["witness_name"]).lower()
        if same and other["status"] != "withdrawn" and other["id"] != values.get("id"):
            raise ConflictError(f"{values['witness_name']!r} already gave a statement")


def _validate_action(store: Store, values: Record) -> None:
    incident = store.get("safety_incidents", int(values["incident_id"]))
    if creating(values) and incident["status"] == "resolved":
        raise ConflictError(f"incident #{incident['id']} is resolved; actions are closed")
    if len(str(values["title"]).strip()) < 8:
        raise ValidationError("action title needs at least 8 characters")


INCIDENT_SPEC = spec(
    "safety_incidents",
    sheet_id=ref(required=False),
    category=text(choices=CATEGORIES),
    severity=count(minimum=1, maximum=5),
    description=text(max_length=1000),
    reported_by=text(),
    status=status("reported", ("reported", "triaged", "escalated", "resolved")),
    follow_up_required=flag(),
    triaged_by=text(required=False),
    resolution_note=text(max_length=1000, required=False, default=""),
    transitions={
        "reported": ("triaged", "escalated"),
        "triaged": ("escalated", "resolved"),
        "escalated": ("resolved",),
    },
    before_create=_validate_report,
)

WITNESS_SPEC = spec(
    "incident_witnesses",
    incident_id=ref(),
    witness_name=text(),
    contact_email=email(required=False),
    statement=text(max_length=1000),
    taken_at=stamp(),
    taken_by=text(),
    status=status("recorded", ("recorded", "verified", "withdrawn")),
    transitions={"recorded": ("verified", "withdrawn")},
    validate=_validate_witness,
)

ACTION_SPEC = spec(
    "incident_actions",
    incident_id=ref(),
    title=text(max_length=160),
    owner_name=text(),
    due_at=stamp(),
    priority=text(choices=ACTION_PRIORITIES, default="normal"),
    status=status("open", ("open", "done", "verified", "cancelled")),
    completed_at=stamp(required=False),
    verified_by=text(required=False),
    evidence=text(max_length=500, required=False, default=""),
    transitions={"open": ("done", "cancelled"), "done": ("verified", "open")},
    validate=_validate_action,
)

SPECS = {s.table: s for s in (INCIDENT_SPEC, WITNESS_SPEC, ACTION_SPEC)}


# -- service layer ---------------------------------------------------
def unverified_actions(store: Store, incident_id: int) -> list[Record]:
    """Corrective actions still open or unverified for an incident."""
    return [
        row
        for row in store.list("incident_actions", where={"incident_id": incident_id})
        if row["status"] in ("open", "done")
    ]


def escalate_incident(store: Store, incident_id: int) -> Record:
    """Escalate a severity 3+ incident; minor ones stay at triage."""
    incident = store.get("safety_incidents", incident_id)
    if int(incident["severity"]) < ESCALATION_SEVERITY:
        raise ConflictError(
            f"severity {incident['severity']} incidents are handled at triage, not escalated"
        )
    return store.transition("safety_incidents", incident_id, "escalated")


def resolve_incident(store: Store, incident_id: int, resolution_note: str) -> Record:
    """Resolve with a note; major incidents need actions verified."""
    note = resolution_note.strip()
    if len(note) < 10:
        raise ValidationError("resolution_note needs at least 10 characters")
    incident = store.get("safety_incidents", incident_id)
    if int(incident["severity"]) >= FOLLOW_UP_SEVERITY:
        pending = unverified_actions(store, incident_id)
        if pending:
            raise ConflictError(
                f"incident #{incident_id} has {len(pending)} unverified corrective "
                "action(s); verify them before resolving"
            )
    return store.transition("safety_incidents", incident_id, "resolved", {"resolution_note": note})


def take_statement(
    store: Store,
    incident_id: int,
    witness_name: str,
    statement: str,
    taken_at: str,
    taken_by: str,
    contact_email: str = "",
) -> Record:
    """Record a witness statement, taker stamped by the caller."""
    parse_ts(taken_at, "taken_at")
    values: Record = {
        "incident_id": incident_id,
        "witness_name": witness_name,
        "statement": statement,
        "taken_at": taken_at,
        "taken_by": taken_by,
    }
    if contact_email:
        values["contact_email"] = contact_email
    return store.create("incident_witnesses", values)


def open_action(
    store: Store,
    incident_id: int,
    title: str,
    owner_name: str,
    due_at: str,
    priority: str,
    opened_at: str,
) -> Record:
    """Open a corrective action inside its priority due window."""
    opened = parse_ts(opened_at, "opened_at")
    due = parse_ts(due_at, "due_at")
    if due <= opened:
        raise ValidationError("due_at must be after the action is opened")
    limit = action_due_limit(priority, opened_at)
    if due > parse_ts(limit):
        raise ValidationError(f"{priority} actions are due within {limit}")
    return store.create(
        "incident_actions",
        {
            "incident_id": incident_id,
            "title": title,
            "owner_name": owner_name,
            "due_at": due_at,
            "priority": priority,
        },
    )


def complete_action(store: Store, action_id: int, at: str, evidence: str) -> Record:
    """Complete an action with evidence at an explicit date."""
    parse_ts(at, "at")
    if len(evidence.strip()) < MIN_EVIDENCE_CHARS:
        raise ValidationError(f"evidence needs at least {MIN_EVIDENCE_CHARS} characters")
    action = store.get("incident_actions", action_id)
    if action["status"] != "open":
        raise ConflictError(f"action #{action_id} is {action['status']}")
    return store.transition(
        "incident_actions", action_id, "done", {"completed_at": at, "evidence": evidence.strip()}
    )


def verify_action(store: Store, action_id: int, verifier: str, at: str) -> Record:
    """Verify a completed action; never by its own owner."""
    parse_ts(at, "at")
    action = store.get("incident_actions", action_id)
    if action["status"] != "done":
        raise ConflictError(f"action #{action_id} is {action['status']}, not done")
    if verifier.strip().lower() == str(action["owner_name"]).lower():
        raise ValidationError("the action owner cannot verify their own work")
    return store.transition("incident_actions", action_id, "verified", {"verified_by": verifier})


def overdue_actions(store: Store, at: datetime) -> list[Record]:
    """Open actions past due at an explicit date, earliest first."""
    rows = [
        row
        for row in store.list("incident_actions", where={"status": "open"}, order="due_at")
        if parse_ts(str(row["due_at"])) < at
    ]
    for row in rows:
        row["days_overdue"] = (at - parse_ts(str(row["due_at"]))).days
    return rows


def incident_summary(store: Store, start: datetime, end: datetime, at: datetime) -> Record:
    """Incidents and actions over a window, overdue named at a date."""
    rows = store.list_between("safety_incidents", "created_at", format_ts(start), format_ts(end))
    actions = store.list("incident_actions")
    return {
        "incidents": len(rows),
        "by_category": commands.counts_by(rows, "category", CATEGORIES),
        "by_band": {
            band: sum(1 for row in rows if severity_band(int(row["severity"])) == band)
            for band in ("minor", "serious", "major")
        },
        "follow_up_required": sum(1 for row in rows if row["follow_up_required"]),
        "resolved": commands.count_where(rows, "status", "resolved"),
        "actions_open": commands.count_where(actions, "status", "open"),
        "actions_verified": commands.count_where(actions, "status", "verified"),
        "actions_overdue": len(overdue_actions(store, at)),
        "witness_statements": store.count("incident_witnesses"),
    }


# -- CLI layer -------------------------------------------------------
# follow_up_required is derived from severity, never caller-supplied:
# the creator only forwards the four named options.
report = commands.creator(
    "safety_incidents",
    ("sheet_id", "category", "severity", "description"),
    stamp_actor="reported_by",
)
triage = commands.transitioner("safety_incidents", "triaged", stamp_actor="triaged_by")
list_witnesses = commands.lister(
    "incident_witnesses", order="taken_at", filters=("status",), int_filters=("incident_id",)
)
list_actions = commands.lister(
    "incident_actions",
    order="due_at",
    filters=("status", "priority"),
    int_filters=("incident_id",),
)
verify_statement = commands.transitioner("incident_witnesses", "verified")
withdraw_statement = commands.transitioner("incident_witnesses", "withdrawn")
cancel_action = commands.transitioner("incident_actions", "cancelled")


@commands.options("status", "min_severity")
def list_incidents(ctx: commands.Context, args: commands.Args) -> list[Record]:
    rows = commands.lister("safety_incidents", filters=("status",))(ctx, args)
    if "min_severity" in args:
        floor = commands.require_int(args, "min_severity")
        rows = [row for row in rows if int(row["severity"]) >= floor]
    for row in rows:
        row["band"] = severity_band(int(row["severity"]))
    return rows


@commands.options("id")
def escalate(ctx: commands.Context, args: commands.Args) -> Record:
    return escalate_incident(ctx.store, commands.require_int(args, "id"))


@commands.options("id", "resolution_note")
def resolve(ctx: commands.Context, args: commands.Args) -> Record:
    return resolve_incident(
        ctx.store, commands.require_int(args, "id"), commands.require(args, "resolution_note")
    )


@commands.options("incident_id", "witness_name", "statement", "taken_at", "contact_email")
def witness_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Take a witness statement (register itself is manager-only)."""
    return take_statement(
        ctx.store,
        commands.require_int(args, "incident_id"),
        commands.require(args, "witness_name"),
        commands.require(args, "statement"),
        commands.require(args, "taken_at"),
        ctx.actor.name,
        args.get("contact_email", ""),
    )


@commands.options("incident_id", "title", "owner_name", "due_at", "priority", "opened_at")
def action_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Open a corrective action inside its priority window."""
    return open_action(
        ctx.store,
        commands.require_int(args, "incident_id"),
        commands.require(args, "title"),
        commands.require(args, "owner_name"),
        commands.require(args, "due_at"),
        args.get("priority", "normal"),
        commands.require(args, "opened_at"),
    )


@commands.options("id", "at", "evidence")
def action_complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a corrective action with evidence."""
    return complete_action(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "at"),
        commands.require(args, "evidence"),
    )


@commands.options("id", "at")
def action_verify(ctx: commands.Context, args: commands.Args) -> Record:
    """Verify a completed action (manager, never the owner)."""
    return verify_action(
        ctx.store, commands.require_int(args, "id"), ctx.actor.name, commands.require(args, "at")
    )


@commands.options("at")
def actions_overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open corrective actions past due (manager)."""
    return overdue_actions(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to", "at")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Incident and action summary over a window (manager)."""
    start, end = commands.date_window(args)
    return incident_summary(ctx.store, start, end, commands.require_date(args, "at"))


COMMANDS = commands.registry(
    "incidents",
    ("report", "Report a safety incident.", report),
    ("list", "List incidents.", list_incidents),
    ("triage", "Pick an incident up for triage.", triage),
    ("escalate", "Escalate a severity 3+ incident.", escalate),
    ("resolve", "Resolve with a resolution note.", resolve),
    ("witness-add", "Take a witness statement.", witness_add),
    ("witnesses", "Witness register (manager).", list_witnesses),
    ("witness-verify", "Verify a witness statement (manager).", verify_statement),
    ("witness-withdraw", "Withdraw a witness statement (manager).", withdraw_statement),
    ("action-add", "Open a corrective action.", action_add),
    ("actions", "Corrective actions (manager).", list_actions),
    ("action-complete", "Complete an action with evidence.", action_complete),
    ("action-verify", "Verify a completed action (manager).", action_verify),
    ("action-cancel", "Cancel a corrective action (manager).", cancel_action),
    ("actions-overdue", "Open actions past due (manager).", actions_overdue),
    ("summary", "Incident summary over a window (manager).", summary),
)
