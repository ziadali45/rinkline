"""Domain layer for complaints: constants, pure rules, validators, specs.

Split from ``complaints`` so the declarative half reads separately
from the transactional service functions; ``complaints`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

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
