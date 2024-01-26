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

from rinkline.commands import Args, Command, Context, pick, require, require_int
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store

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
        Field("sheet_id", "int", required=False),
        Field("category", choices=CATEGORIES),
        Field("severity", "int", minimum=1, maximum=5),
        Field("description", max_length=1000),
        Field("reported_by", max_length=80),
        Field(
            "status", default="reported", choices=("reported", "triaged", "escalated", "resolved")
        ),
        Field("follow_up_required", "bool", default=0),
        Field("triaged_by", required=False, max_length=80),
        Field("resolution_note", required=False, default="", max_length=1000),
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


def report(ctx: Context, args: Args) -> Record:
    values = pick(args, ("sheet_id", "category", "severity", "description", "follow_up_required"))
    values["reported_by"] = ctx.actor.name
    return ctx.store.create("safety_incidents", values)


def list_incidents(ctx: Context, args: Args) -> list[Record]:
    where: dict[str, object] = {}
    if "status" in args:
        where["status"] = args["status"]
    if "min_severity" in args:
        floor = int(args["min_severity"])
        rows = ctx.store.list("safety_incidents", where=where, order="id")
        return [row for row in rows if int(row["severity"]) >= floor]
    return ctx.store.list("safety_incidents", where=where, order="id")


def triage(ctx: Context, args: Args) -> Record:
    return ctx.store.transition(
        "safety_incidents",
        require_int(args, "id"),
        "triaged",
        {"triaged_by": ctx.actor.name},
    )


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
        "safety_incidents",
        require_int(args, "id"),
        "resolved",
        {"resolution_note": note},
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
