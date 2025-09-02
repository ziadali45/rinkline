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

from rinkline import commands
from rinkline.incidents_services import (
    ACTION_DUE_DAYS,
    ACTION_PRIORITIES,
    ACTION_SPEC,
    CATEGORIES,
    ESCALATION_SEVERITY,
    FOLLOW_UP_SEVERITY,
    INCIDENT_SPEC,
    MIN_EVIDENCE_CHARS,
    MIN_STATEMENT_CHARS,
    SPECS,
    WITNESS_SPEC,
    action_due_limit,
    complete_action,
    escalate_incident,
    incident_summary,
    open_action,
    overdue_actions,
    resolve_incident,
    severity_band,
    take_statement,
    unverified_actions,
    verify_action,
)
from rinkline.store import Record

__all__ = (
    "ACTION_DUE_DAYS",
    "ACTION_PRIORITIES",
    "ACTION_SPEC",
    "CATEGORIES",
    "COMMANDS",
    "ESCALATION_SEVERITY",
    "FOLLOW_UP_SEVERITY",
    "INCIDENT_SPEC",
    "MIN_EVIDENCE_CHARS",
    "MIN_STATEMENT_CHARS",
    "SPECS",
    "WITNESS_SPEC",
    "action_due_limit",
    "complete_action",
    "escalate_incident",
    "incident_summary",
    "open_action",
    "overdue_actions",
    "resolve_incident",
    "severity_band",
    "take_statement",
    "unverified_actions",
    "verify_action",
)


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


@commands.options("status", "min_severity", "limit")
def list_incidents(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Incidents page; the severity floor filters in SQL, before LIMIT.

    Filtering the lister's page in Python afterwards under-reported
    whenever the first page filled with minor incidents and the
    severe ones sat past it, so the floor is a bound comparison in
    the query and the page is cut from matching rows only.
    """
    where = commands.filters_from(args, ("status",))
    limit = commands.page_limit(args)
    if "min_severity" in args:
        floor = commands.require_int(args, "min_severity")
        severity_band(floor)  # a floor outside 1-5 is a typed refusal
        rows = ctx.store.list_compared(
            "safety_incidents", "severity", ">=", floor, where=where, limit=limit
        )
    else:
        rows = ctx.store.list("safety_incidents", where=where, limit=limit)
    for row in rows:
        row["band"] = severity_band(int(row["severity"]))
    return rows


escalate = commands.delegate(escalate_incident, "id:int")


resolve = commands.delegate(resolve_incident, "id:int", "resolution_note")


witness_add = commands.delegate(
    take_statement,
    "incident_id:int",
    "witness_name",
    "statement",
    "taken_at",
    "@actor",
    "contact_email?",
)


action_add = commands.delegate(
    open_action,
    "incident_id:int",
    "title",
    "owner_name",
    "due_at",
    "priority?normal",
    "opened_at",
)


action_complete = commands.delegate(complete_action, "id:int", "at", "evidence")


action_verify = commands.delegate(verify_action, "id:int", "@actor", "at")


actions_overdue = commands.delegate(overdue_actions, "at:date")


summary = commands.delegate(incident_summary, "window", "at:date")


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
