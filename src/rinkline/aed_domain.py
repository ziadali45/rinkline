"""AED domain: check cadence, oxygen floor, and unit specs.

Consumable kinds, the unit/check/deployment/cylinder validators,
and their table specs, split from readiness reporting and the
deploy/restock handlers that act on them.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

CHECK_INTERVAL_DAYS = 35
OXYGEN_SWAP_BAR = 50
CONSUMABLES = ("pads", "battery", "mask", "razor_kit")


def _validate_unit(_store: Store, values: Record) -> None:
    pads = parse_ts(str(values["pads_expire_at"]), "pads_expire_at")
    battery = parse_ts(str(values["battery_expires_at"]), "battery_expires_at")
    installed = parse_ts(str(values["installed_at"]), "installed_at")
    if pads <= installed or battery <= installed:
        raise ValidationError("pads and battery must expire after installation")


def _validate_check(store: Store, values: Record) -> None:
    unit = store.get("aed_units", int(values["unit_id"]))
    if values["status"] in ("passed", "failed") and unit["status"] == "retired":
        raise ConflictError(f"AED {unit['code']} is retired")
    if str(values["result_detail"]) == "pads_missing" and values["status"] == "passed":
        raise ValidationError("a check with pads missing cannot pass")


def _classify_check(store: Store, values: Record) -> None:
    # Classify first: the default status is "passed", so validating
    # before deriving the verdict would refuse every failed check
    # (pads missing) instead of recording it as failed.
    values["status"] = "passed" if str(values["result_detail"]) == "ready" else "failed"
    _validate_check(store, values)


UNIT_SPEC = Spec(
    table="aed_units",
    fields=(
        text("code", max_length=24),
        text("location", max_length=60),
        stamp("installed_at"),
        stamp("pads_expire_at"),
        stamp("battery_expires_at"),
        status("ready", ("ready", "out_of_service", "retired")),
    ),
    unique=("code",),
    transitions={
        "ready": ("out_of_service", "retired"),
        "out_of_service": ("ready", "retired"),
    },
    validate=_validate_unit,
)
CHECK_SPEC = Spec(
    table="aed_checks",
    fields=(
        ref("unit_id"),
        stamp("checked_at"),
        text(
            "result_detail",
            choices=("ready", "pads_missing", "battery_low", "cabinet_fault", "alarm_fault"),
        ),
        text("checker_name", max_length=60),
        status("passed", ("passed", "failed", "void")),
    ),
    transitions={"passed": ("void",), "failed": ("void",)},
    before_create=_classify_check,
    before_update=_validate_check,
)
DEPLOYMENT_SPEC = Spec(
    table="aed_deployments",
    fields=(
        ref("unit_id"),
        stamp("deployed_at"),
        text("incident_reference", max_length=40),
        count("shocks_delivered", maximum=100, default=0),
        stamp("pads_replaced_at", required=False),
        status("deployed", ("deployed", "restocked")),
    ),
    transitions={"deployed": ("restocked",)},
)
CYLINDER_SPEC = Spec(
    table="oxygen_cylinders",
    fields=(
        text("code", max_length=24),
        count("capacity_litres", minimum=1, maximum=100),
        count("pressure_bar", maximum=300, default=0),
        stamp("hydrostatic_test_due_at"),
        text("location", max_length=60),
        status("in_service", ("in_service", "quarantined", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("quarantined", "retired"),
        "quarantined": ("in_service", "retired"),
    },
)
SPECS = {spec.table: spec for spec in (UNIT_SPEC, CHECK_SPEC, DEPLOYMENT_SPEC, CYLINDER_SPEC)}
