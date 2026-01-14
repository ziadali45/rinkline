"""Incidents domain: categories, escalation, and action specs.

Follow-up and escalation severities, action due limits, report/
witness/action validators, and specs, split from case handling.
"""

from __future__ import annotations

from datetime import timedelta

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
    # The duplicate-witness match folds case in SQL and narrows to
    # this incident there; only same-name rows reach Python.
    matches = store.list_lower(
        "incident_witnesses",
        "witness_name",
        str(values["witness_name"]),
        where={"incident_id": incident["id"]},
    )
    for other in matches:
        if other["status"] != "withdrawn" and other["id"] != values.get("id"):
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
