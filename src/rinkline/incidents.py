"""Safety incidents.

Rules unique to this slice:
- Severity runs 1 (near miss) to 5 (ambulance). Severity 4+ always
  requires follow-up, whatever the reporter ticked.
- Escalation is reserved for severity 3+; minor incidents are handled
  at triage instead of paging a manager.
- Resolving demands a resolution note — "done" is not an audit trail —
  and triage stamps who picked the incident up.
"""

from __future__ import annotations

from rinkline.commands import (
    Args,
    Command,
    Context,
    creator,
    lister,
    require,
    require_int,
    transitioner,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, flag, ref, status, text

CATEGORIES = ("fall", "collision", "medical", "equipment", "other")
FOLLOW_UP_SEVERITY = 4
ESCALATION_SEVERITY = 3


def _validate_report(store: Store, values: Record) -> None:
    if values.get("sheet_id") is not None:
        store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    if int(values["severity"]) >= FOLLOW_UP_SEVERITY:
        values["follow_up_required"] = 1
    if len(str(values["description"]).strip()) < 10:
        raise ValidationError("description needs at least 10 characters of detail")


INCIDENT_SPEC = Spec(
    table="safety_incidents",
    fields=(
        ref("sheet_id", required=False),
        text("category", choices=CATEGORIES),
        count("severity", minimum=1, maximum=5),
        text("description", 1000),
        text("reported_by"),
        status("reported", ("reported", "triaged", "escalated", "resolved")),
        flag("follow_up_required"),
        text("triaged_by", required=False),
        text("resolution_note", 1000, required=False, default=""),
    ),
    status_field="status",
    transitions={
        "reported": ("triaged", "escalated"),
        "triaged": ("escalated", "resolved"),
        "escalated": ("resolved",),
        "resolved": (),
    },
    before_create=_validate_report,
)

SPECS = {INCIDENT_SPEC.table: INCIDENT_SPEC}

report = creator(
    "safety_incidents",
    ("sheet_id", "category", "severity", "description", "follow_up_required"),
    stamp_actor="reported_by",
)
triage = transitioner("safety_incidents", "triaged", stamp_actor="triaged_by")


def list_incidents(ctx: Context, args: Args) -> list[Record]:
    rows = lister("safety_incidents", filters=("status",))(ctx, args)
    if "min_severity" in args:
        floor = require_int(args, "min_severity")
        rows = [row for row in rows if int(row["severity"]) >= floor]
    return rows


def escalate(ctx: Context, args: Args) -> Record:
    incident = ctx.store.get("safety_incidents", require_int(args, "id"))
    if int(incident["severity"]) < ESCALATION_SEVERITY:
        raise ConflictError(
            f"severity {incident['severity']} incidents are handled at triage, not escalated"
        )
    return ctx.store.transition("safety_incidents", int(incident["id"]), "escalated")


def resolve(ctx: Context, args: Args) -> Record:
    note = require(args, "resolution_note")
    if len(note) < 10:
        raise ValidationError("resolution_note needs at least 10 characters")
    return ctx.store.transition(
        "safety_incidents", require_int(args, "id"), "resolved", {"resolution_note": note}
    )


COMMANDS = (
    Command(
        "incidents report",
        "Report a safety incident.",
        report,
        ("sheet_id", "category", "severity", "description"),
    ),
    Command("incidents list", "List incidents.", list_incidents, ("status", "min_severity")),
    Command("incidents triage", "Pick an incident up for triage.", triage, ("id",)),
    Command("incidents escalate", "Escalate a severity 3+ incident.", escalate, ("id",)),
    Command(
        "incidents resolve", "Resolve with a resolution note.", resolve, ("id", "resolution_note")
    ),
)
