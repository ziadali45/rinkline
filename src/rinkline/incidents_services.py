"""Service layer for incidents: transactional logic over ``incidents_domain``.

Split from ``incidents`` so the declarative and transactional
half reads separately from the CLI wiring; ``incidents``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.incidents_domain import ACTION_DUE_DAYS as ACTION_DUE_DAYS
from rinkline.incidents_domain import ACTION_PRIORITIES as ACTION_PRIORITIES
from rinkline.incidents_domain import ACTION_SPEC as ACTION_SPEC
from rinkline.incidents_domain import CATEGORIES as CATEGORIES
from rinkline.incidents_domain import ESCALATION_SEVERITY as ESCALATION_SEVERITY
from rinkline.incidents_domain import FOLLOW_UP_SEVERITY as FOLLOW_UP_SEVERITY
from rinkline.incidents_domain import INCIDENT_SPEC as INCIDENT_SPEC
from rinkline.incidents_domain import MIN_EVIDENCE_CHARS as MIN_EVIDENCE_CHARS
from rinkline.incidents_domain import MIN_STATEMENT_CHARS as MIN_STATEMENT_CHARS
from rinkline.incidents_domain import SPECS as SPECS
from rinkline.incidents_domain import WITNESS_SPEC as WITNESS_SPEC
from rinkline.incidents_domain import _validate_action as _validate_action
from rinkline.incidents_domain import _validate_report as _validate_report
from rinkline.incidents_domain import _validate_witness as _validate_witness
from rinkline.incidents_domain import action_due_limit as action_due_limit
from rinkline.incidents_domain import severity_band as severity_band
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def unverified_actions(store: Store, incident_id: int) -> list[Record]:
    """Corrective actions still open or unverified for an incident.

    The status set is a bound ``IN`` filter in SQL, not a Python
    pass over every action the incident ever had.
    """
    return store.list(
        "incident_actions",
        where={"incident_id": incident_id, "status": ("open", "done")},
        order="due_at",
    )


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
    """Open actions past due at an explicit date, earliest first.

    The due-date comparison is a bound SQL predicate over the open
    actions; only rows already overdue leave the database, instead
    of every open action being loaded to compare dates in Python.
    """
    rows = store.list_compared(
        "incident_actions",
        "due_at",
        "<",
        format_ts(at),
        where={"status": "open"},
        order="due_at",
    )
    for row in rows:
        row["days_overdue"] = (at - parse_ts(str(row["due_at"]))).days
    return rows


def incident_summary(store: Store, start: datetime, end: datetime, at: datetime) -> Record:
    """Incidents and actions over a window, overdue named at a date.

    Every number is a bound-parameter SQL aggregate: the window
    rows and the whole actions table are no longer loaded to be
    counted in Python. Bands derive from the grouped severity
    counts through the same thresholds ``severity_band`` applies.
    """
    window = ("created_at", start, end)
    by_severity = store.group_counts("safety_incidents", "severity", window=window)
    bands = {"minor": 0, "serious": 0, "major": 0}
    for severity, n in by_severity.items():
        bands[severity_band(int(severity))] += n
    return {
        "incidents": store.count_between("safety_incidents", "created_at", start, end),
        "by_category": store.group_counts(
            "safety_incidents", "category", window=window, choices=CATEGORIES
        ),
        "by_band": bands,
        "follow_up_required": store.sum_between(
            "safety_incidents", "follow_up_required", "created_at", start, end
        ),
        "resolved": store.count_between(
            "safety_incidents", "created_at", start, end, {"status": "resolved"}
        ),
        "actions_open": store.count("incident_actions", {"status": "open"}),
        "actions_verified": store.count("incident_actions", {"status": "verified"}),
        "actions_overdue": store.count_compared(
            "incident_actions", "due_at", "<", format_ts(at), where={"status": "open"}
        ),
        "witness_statements": store.count("incident_witnesses"),
    }
