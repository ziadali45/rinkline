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

from rinkline import commands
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
    transitions={
        "reported": ("triaged", "escalated"),
        "triaged": ("escalated", "resolved"),
        "escalated": ("resolved",),
    },
    before_create=_validate_report,
)

SPECS = {INCIDENT_SPEC.table: INCIDENT_SPEC}

report = commands.creator(
    "safety_incidents",
    ("sheet_id", "category", "severity", "description", "follow_up_required"),
    stamp_actor="reported_by",
)
triage = commands.transitioner("safety_incidents", "triaged", stamp_actor="triaged_by")


@commands.options("status", "min_severity")
def list_incidents(ctx: commands.Context, args: commands.Args) -> list[Record]:
    rows = commands.lister("safety_incidents", filters=("status",))(ctx, args)
    if "min_severity" in args:
        floor = commands.require_int(args, "min_severity")
        rows = [row for row in rows if int(row["severity"]) >= floor]
    return rows


@commands.options("id")
def escalate(ctx: commands.Context, args: commands.Args) -> Record:
    incident = ctx.store.get("safety_incidents", commands.require_int(args, "id"))
    if int(incident["severity"]) < ESCALATION_SEVERITY:
        raise ConflictError(
            f"severity {incident['severity']} incidents are handled at triage, not escalated"
        )
    return ctx.store.transition("safety_incidents", int(incident["id"]), "escalated")


@commands.options("id", "resolution_note")
def resolve(ctx: commands.Context, args: commands.Args) -> Record:
    note = commands.require(args, "resolution_note")
    if len(note) < 10:
        raise ValidationError("resolution_note needs at least 10 characters")
    return ctx.store.transition(
        "safety_incidents", commands.require_int(args, "id"), "resolved", {"resolution_note": note}
    )


COMMANDS = (
    # follow_up_required is derived from severity, never caller-set here.
    commands.cmd(
        "incidents report",
        "Report a safety incident.",
        report,
        ("sheet_id", "category", "severity", "description"),
    ),
    commands.cmd("incidents list", "List incidents.", list_incidents),
    commands.cmd("incidents triage", "Pick an incident up for triage.", triage),
    commands.cmd("incidents escalate", "Escalate a severity 3+ incident.", escalate),
    commands.cmd("incidents resolve", "Resolve with a resolution note.", resolve),
)
