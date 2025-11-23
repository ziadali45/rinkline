"""Domain layer for security: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, flag, ref, stamp, status, text

ZONES = ("entrance", "concourse", "rink_side", "car_park", "plant_room", "box_office")
CRITICAL_ZONES = ("entrance", "plant_room", "box_office")
LEGAL_BASES = ("police_request", "insurance_claim", "safeguarding", "court_order", "subject_access")
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 90
MAX_FOOTAGE_MINUTES = 4 * 60


def _validate_camera(_store: Store, values: Record) -> None:
    retention = int(values["retention_days"])
    if not MIN_RETENTION_DAYS <= retention <= MAX_RETENTION_DAYS:
        raise ValidationError(
            f"retention_days must be {MIN_RETENTION_DAYS}-{MAX_RETENTION_DAYS}: {retention}"
        )
    if int(values["privacy_masked"]) and not str(values.get("mask_note") or "").strip():
        raise ValidationError("a privacy-masked camera must declare its mask_note")


def _validate_request(store: Store, values: Record) -> None:
    camera = store.get("cameras", int(values["camera_id"]))
    starts = parse_ts(str(values["footage_from"]), "footage_from")
    ends = parse_ts(str(values["footage_to"]), "footage_to")
    require_order(starts, ends, "footage window")
    span = minutes_between(starts, ends)
    if span > MAX_FOOTAGE_MINUTES:
        raise ValidationError(
            f"one request covers at most {MAX_FOOTAGE_MINUTES} minutes of footage"
        )
    if values["status"] == "requested" and camera["status"] == "retired":
        raise ConflictError(f"camera {camera['code']} is retired")
    if (
        str(values["legal_basis"]) == "subject_access"
        and not str(values.get("subject_name") or "").strip()
    ):
        raise ValidationError("subject_access requests must name the subject")


CAMERA_SPEC = Spec(
    table="cameras",
    fields=(
        text("code", max_length=20),
        text("zone", choices=ZONES),
        count("retention_days", minimum=1, maximum=365),
        flag("privacy_masked"),
        text("mask_note", max_length=120, required=False),
        stamp("installed_at"),
        status("online", ("online", "offline", "retired")),
    ),
    unique=("code",),
    transitions={"online": ("offline", "retired"), "offline": ("online", "retired")},
    validate=_validate_camera,
)

REQUEST_SPEC = Spec(
    table="footage_requests",
    fields=(
        ref("camera_id"),
        text("requester_name", max_length=60),
        email("requester_email"),
        text("organisation", max_length=80),
        text("legal_basis", choices=LEGAL_BASES),
        text("subject_name", max_length=60, required=False),
        stamp("footage_from"),
        stamp("footage_to"),
        stamp("requested_at"),
        text("decision_note", max_length=200, required=False),
        stamp("disclosed_at", required=False),
        status(
            "requested",
            ("requested", "approved", "refused", "disclosed", "withdrawn"),
        ),
    ),
    transitions={
        "requested": ("approved", "refused", "withdrawn"),
        "approved": ("disclosed", "withdrawn"),
    },
    validate=_validate_request,
)

FAULT_SPEC = Spec(
    table="camera_faults",
    fields=(
        ref("camera_id"),
        stamp("reported_at"),
        text("symptom", max_length=120),
        text("severity", choices=("minor", "major", "critical")),
        stamp("restored_at", required=False),
        status("open", ("open", "restored", "written_off")),
    ),
    transitions={"open": ("restored", "written_off")},
)

SPECS = {spec.table: spec for spec in (CAMERA_SPEC, REQUEST_SPEC, FAULT_SPEC)}
