"""Defibrillators and oxygen: readiness checks and consumables.

Rules unique to this slice:
- An AED is ready only when all three clocks are green: pads in
  date, battery in date, and a readiness check inside the last
  thirty-five days that passed. The readiness report derives
  that from the records, so a green sticker cannot outlive the
  pads it was stuck on.
- After any deployment the unit is out of service until pads are
  replaced and a passing check is recorded; deployment records
  the incident reference, never the patient's name.
- Oxygen cylinders meter by pressure in whole bar and are swapped
  below fifty bar; a cylinder past its hydrostatic test date is
  quarantined automatically in the report, whatever its pressure.
- Consumable expiries (pads, batteries, masks) are listed by days
  left so replacements are ordered before, not after, the date.
- Readiness by location is viewer-safe — the public should know
  where a working AED hangs. Deployment history and consumable
  ordering need a manager; checks need an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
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
    _validate_check(store, values)
    values["status"] = "passed" if str(values["result_detail"]) == "ready" else "failed"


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


@commands.options()
def policy(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Readiness clocks and swap thresholds; viewer-safe."""
    return {
        "check_interval_days": CHECK_INTERVAL_DAYS,
        "oxygen_swap_bar": OXYGEN_SWAP_BAR,
        "consumables": list(CONSUMABLES),
    }


add_unit = commands.creator(
    "aed_units", ("code", "location", "installed_at", "pads_expire_at", "battery_expires_at")
)
list_units = commands.lister("aed_units", order="code", filters=("status",))
add_cylinder = commands.creator(
    "oxygen_cylinders",
    ("code", "capacity_litres", "pressure_bar", "hydrostatic_test_due_at", "location"),
)


def _checks(store: Store, unit_id: int) -> list[Record]:
    return [
        row
        for row in store.list("aed_checks", where={"unit_id": unit_id}, order="checked_at")
        if row["status"] != "void"
    ]


def _readiness(store: Store, unit: Record, at: object) -> Record:
    from datetime import datetime

    assert isinstance(at, datetime)
    checks = _checks(store, int(unit["id"]))
    last = checks[-1] if checks else None
    reasons: list[str] = []
    if unit["status"] != "ready":
        reasons.append(f"unit_{unit['status']}")
    if parse_ts(str(unit["pads_expire_at"])) <= at:
        reasons.append("pads_expired")
    if parse_ts(str(unit["battery_expires_at"])) <= at:
        reasons.append("battery_expired")
    if last is None:
        reasons.append("never_checked")
    elif last["status"] != "passed":
        reasons.append("last_check_failed")
    elif at > parse_ts(str(last["checked_at"])) + timedelta(days=CHECK_INTERVAL_DAYS):
        reasons.append("check_overdue")
    return {
        "code": unit["code"],
        "location": unit["location"],
        "ready": not reasons,
        "reasons": reasons,
        "last_checked_at": last["checked_at"] if last else None,
    }


@commands.options("at")
def readiness(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Which AEDs are actually ready, and why not (viewer)."""
    at = commands.require_date(args, "at")
    return [
        _readiness(ctx.store, unit, at)
        for unit in ctx.store.list("aed_units", order="code")
        if unit["status"] != "retired"
    ]


@commands.options("unit_id", "checked_at", "result_detail", "checker_name")
def check(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "unit_id": commands.require_int(args, "unit_id"),
        "checked_at": commands.require(args, "checked_at"),
        "result_detail": commands.require(args, "result_detail"),
        "checker_name": commands.require(args, "checker_name"),
    }
    with ctx.store.transaction():
        entry = ctx.store.create("aed_checks", values)
        unit = ctx.store.get("aed_units", int(values["unit_id"]))
        if entry["status"] == "failed" and unit["status"] == "ready":
            ctx.store.transition("aed_units", int(unit["id"]), "out_of_service")
        return entry


@commands.options("unit_id", "deployed_at", "incident_reference", "shocks_delivered")
def deploy(ctx: commands.Context, args: commands.Args) -> Record:
    with ctx.store.transaction():
        unit = ctx.store.get("aed_units", commands.require_int(args, "unit_id"))
        if unit["status"] != "ready":
            raise ConflictError(f"AED {unit['code']} is {unit['status']}, not ready")
        entry = ctx.store.create(
            "aed_deployments",
            {
                "unit_id": int(unit["id"]),
                "deployed_at": commands.require(args, "deployed_at"),
                "incident_reference": commands.require(args, "incident_reference"),
                "shocks_delivered": commands.optional_int(args, "shocks_delivered", 0),
            },
        )
        ctx.store.transition("aed_units", int(unit["id"]), "out_of_service")
        return entry


@commands.options("id", "at", "pads_expire_at")
def restock(ctx: commands.Context, args: commands.Args) -> Record:
    """Pads replaced and a new expiry; unit still needs a check."""
    entry = commands.get_guarded(
        ctx, "aed_deployments", args, ("deployed",), "deployment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    pads_expire = commands.require_date(args, "pads_expire_at")
    if pads_expire <= at:
        raise ValidationError("replacement pads must expire in the future")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "aed_deployments", int(entry["id"]), "restocked", {"pads_replaced_at": args["at"]}
        )
        ctx.store.update(
            "aed_units", int(entry["unit_id"]), {"pads_expire_at": args["pads_expire_at"]}
        )
        return done


@commands.options("id", "at")
def return_ready(ctx: commands.Context, args: commands.Args) -> Record:
    unit = commands.get_guarded(
        ctx, "aed_units", args, ("out_of_service",), "AED #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    open_deployments = [
        row
        for row in ctx.store.list("aed_deployments", where={"unit_id": unit["id"]})
        if row["status"] == "deployed"
    ]
    if open_deployments:
        raise ConflictError("deployment not restocked yet")
    checks = _checks(ctx.store, int(unit["id"]))
    fresh_pass = [
        row
        for row in checks
        if row["status"] == "passed"
        and at - timedelta(days=CHECK_INTERVAL_DAYS) <= parse_ts(str(row["checked_at"])) <= at
    ]
    if not fresh_pass:
        raise ConflictError("return needs a passing check inside the interval")
    return ctx.store.transition("aed_units", int(unit["id"]), "ready")


@commands.options("at", "days")
def consumables(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Pads and batteries expiring within N days (manager)."""
    at, _days, horizon = commands.horizon(args, default_days=90)
    rows: list[Record] = []
    for unit in ctx.store.list("aed_units", order="code"):
        if unit["status"] == "retired":
            continue
        for label, field_name in (("pads", "pads_expire_at"), ("battery", "battery_expires_at")):
            expires = parse_ts(str(unit[field_name]))
            if at <= expires <= horizon:
                rows.append(
                    {
                        "code": unit["code"],
                        "consumable": label,
                        "expires_at": unit[field_name],
                        "days_left": (expires - at).days,
                    }
                )
    return sorted(rows, key=lambda row: int(row["days_left"]))


@commands.options("at")
def oxygen(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Cylinders needing swap or quarantine at an instant."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for cylinder in ctx.store.list("oxygen_cylinders", order="code"):
        if cylinder["status"] == "retired":
            continue
        reasons: list[str] = []
        if int(cylinder["pressure_bar"]) < OXYGEN_SWAP_BAR:
            reasons.append("low_pressure")
        if parse_ts(str(cylinder["hydrostatic_test_due_at"])) <= at:
            reasons.append("hydrostatic_overdue")
        if cylinder["status"] == "quarantined":
            reasons.append("quarantined")
        if reasons:
            rows.append(
                {
                    "code": cylinder["code"],
                    "location": cylinder["location"],
                    "pressure_bar": cylinder["pressure_bar"],
                    "reasons": reasons,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    checks = [
        row
        for row in commands.window_rows(ctx.store, "aed_checks", "checked_at", args)
        if row["status"] != "void"
    ]
    deployments = commands.window_rows(ctx.store, "aed_deployments", "deployed_at", args)
    return {
        "checks": len(checks),
        "checks_failed": sum(1 for row in checks if row["status"] == "failed"),
        "deployments": len(deployments),
        "shocks_delivered": sum(int(row["shocks_delivered"]) for row in deployments),
        "units_ready": ctx.store.count("aed_units", where={"status": "ready"}),
        "units_out_of_service": ctx.store.count("aed_units", where={"status": "out_of_service"}),
    }


COMMANDS = (
    commands.cmd("aed policy", "Readiness clocks and thresholds.", policy),
    commands.cmd("aed unit-add", "Add an AED unit (manager).", add_unit),
    commands.cmd("aed units", "List AED units.", list_units),
    commands.cmd("aed readiness", "Which AEDs are ready and why not.", readiness),
    commands.cmd("aed check", "Record a readiness check.", check),
    commands.cmd("aed deploy", "Record a deployment.", deploy),
    commands.cmd("aed restock", "Replace pads after deployment.", restock),
    commands.cmd("aed return", "Return a unit to ready (manager).", return_ready),
    commands.cmd("aed consumables", "Expiring pads/batteries (manager).", consumables),
    commands.cmd("aed cylinder-add", "Add an oxygen cylinder (manager).", add_cylinder),
    commands.cmd("aed oxygen", "Cylinders needing attention.", oxygen),
    commands.cmd("aed summary", "Check and deployment totals (manager).", summary),
)
