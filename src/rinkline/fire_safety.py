"""Fire safety assets and checks: derived results, quarantine, due dates.

Rules unique to this slice:
- Three asset kinds, each with its own reading and pass band.
  Extinguishers read pressure in bar and pass at 10.0-15.0 bar;
  alarms read sounder output in decibels and pass at 65 dB or
  more; emergency lights read battery duration in minutes and
  pass at 180 minutes or more. The result is derived from the
  reading, never typed, so a check cannot claim a pass its own
  numbers contradict.
- A failing check quarantines the asset at once, in the same
  transaction. It returns to service only when a later check
  passes and a manager clears the finding, so a failed
  extinguisher cannot quietly drift back onto the wall.
- Service falls due one interval after the last service, or after
  installation when never serviced. Recording a service stamps
  the explicit service date; a service date before installation
  or before the previous service is refused.
- Checks cannot predate installation, and retired assets are not
  checked. The checker is the authenticated actor, never typed.
- Safety data is not sensitive: asset lists, checks, due lists,
  and alerts are viewer-safe. Recording checks and services needs
  an operator; adding, retiring, clearing, and the summary need
  a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, stamp, status, text

KINDS = ("extinguisher", "alarm", "emergency_light")
# kind -> (reading unit, pass minimum, pass maximum or None)
PASS_BANDS: dict[str, tuple[str, float, float | None]] = {
    "extinguisher": ("bar", 10.0, 15.0),
    "alarm": ("decibels", 65.0, None),
    "emergency_light": ("minutes", 180.0, None),
}
MAX_READING = {"extinguisher": 30.0, "alarm": 140.0, "emergency_light": 600.0}
MIN_INTERVAL_DAYS = 30
MAX_INTERVAL_DAYS = 730


def result_for(kind: str, reading_value: float) -> str:
    """Pass or fail for one reading against its kind's exact band."""
    if kind not in PASS_BANDS:
        raise ValidationError(f"kind must be one of {', '.join(KINDS)}: {kind!r}")
    if reading_value < 0 or reading_value > MAX_READING[kind]:
        raise ValidationError(
            f"reading_value for {kind} must be 0-{MAX_READING[kind]:g}: {reading_value:g}"
        )
    _unit, low, high = PASS_BANDS[kind]
    if reading_value < low or (high is not None and reading_value > high):
        return "fail"
    return "pass"


def service_due_at(asset: Record) -> str:
    """Next service date: last service (or installation) plus interval."""
    base = asset["last_service_at"] or asset["installed_at"]
    due = parse_ts(str(base)) + timedelta(days=int(asset["service_interval_days"]))
    return format_ts(due)


def _validate_asset(_store: Store, values: Record) -> None:
    interval = int(values["service_interval_days"])
    if not MIN_INTERVAL_DAYS <= interval <= MAX_INTERVAL_DAYS:
        raise ValidationError(
            f"service_interval_days must be {MIN_INTERVAL_DAYS}-{MAX_INTERVAL_DAYS}: {interval}"
        )
    if values["last_service_at"] is not None and parse_ts(
        str(values["last_service_at"])
    ) < parse_ts(str(values["installed_at"])):
        raise ValidationError("last_service_at is before installation")


def _validate_check(store: Store, values: Record) -> None:
    asset = store.get("fire_assets", int(values["asset_id"]))
    if asset["status"] == "retired":
        raise ConflictError(f"asset {asset['code']!r} is retired and is not checked")
    if parse_ts(str(values["checked_at"])) < parse_ts(str(asset["installed_at"])):
        raise ValidationError("checked_at is before the asset was installed")
    result = result_for(str(asset["kind"]), float(values["reading_value"]))
    values["result"] = result
    if values["status"] == "recorded" and result == "fail":
        values["status"] = "action_required"


ASSET_SPEC = Spec(
    table="fire_assets",
    fields=(
        text("code", 40),
        text("kind", choices=KINDS),
        text("location"),
        stamp("installed_at"),
        count("service_interval_days", minimum=1, maximum=MAX_INTERVAL_DAYS),
        stamp("last_service_at", required=False),
        status("in_service", ("in_service", "quarantined", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("quarantined", "retired"),
        "quarantined": ("in_service", "retired"),
    },
    validate=_validate_asset,
)

CHECK_SPEC = Spec(
    table="fire_checks",
    fields=(
        Field("asset_id", "int", immutable=True),
        stamp("checked_at"),
        Field("reading_value", "float", minimum=0, maximum=600),
        text("result", choices=("pass", "fail"), default="pass"),
        text("checker_name"),
        status("recorded", ("recorded", "action_required", "cleared")),
    ),
    transitions={"action_required": ("cleared",), "recorded": ("cleared",)},
    validate=_validate_check,
)

SPECS = {spec.table: spec for spec in (ASSET_SPEC, CHECK_SPEC)}


def _enrich_asset(_ctx: commands.Context, asset: Record) -> None:
    asset["service_due_at"] = service_due_at(asset)
    unit, low, high = PASS_BANDS[str(asset["kind"])]
    asset["reading_unit"] = unit
    asset["pass_minimum"] = low
    asset["pass_maximum"] = high


add_asset = commands.creator(
    "fire_assets", ("code", "kind", "location", "installed_at", "service_interval_days")
)
list_assets = commands.lister(
    "fire_assets", order="code", filters=("kind", "status"), enrich=_enrich_asset
)
show_asset = commands.shower("fire_assets", enrich=_enrich_asset)
list_checks = commands.lister(
    "fire_checks", order="checked_at", filters=("result", "status"), int_filters=("asset_id",)
)
retire_asset = commands.transitioner("fire_assets", "retired")


@commands.options("asset_id", "checked_at", "reading_value")
def check(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a check; a failure quarantines the asset atomically."""
    with ctx.store.transaction():
        entry = ctx.store.create(
            "fire_checks",
            {
                "asset_id": commands.require_int(args, "asset_id"),
                "checked_at": commands.require(args, "checked_at"),
                "reading_value": commands.require_float(args, "reading_value"),
                "checker_name": ctx.actor.name,
            },
        )
        if entry["result"] == "fail":
            asset = ctx.store.get("fire_assets", int(entry["asset_id"]))
            if asset["status"] == "in_service":
                ctx.store.transition("fire_assets", int(asset["id"]), "quarantined")
            entry["asset_status"] = "quarantined"
    return entry


@commands.options("id", "at")
def clear(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a finding after a later passing check (manager)."""
    entry = commands.get_guarded(
        ctx, "fire_checks", args, ("action_required",), "check #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["checked_at"])):
        raise ValidationError("clear date is before the failing check")
    later_pass = [
        row
        for row in ctx.store.list("fire_checks", where={"asset_id": entry["asset_id"]})
        if row["result"] == "pass" and str(row["checked_at"]) > str(entry["checked_at"])
    ]
    if not later_pass:
        raise ConflictError("no passing check after the failure; the asset stays quarantined")
    with ctx.store.transaction():
        done = ctx.store.transition("fire_checks", int(entry["id"]), "cleared")
        asset = ctx.store.get("fire_assets", int(entry["asset_id"]))
        if asset["status"] == "quarantined":
            ctx.store.transition("fire_assets", int(asset["id"]), "in_service")
        done["asset_status"] = "in_service"
    return done


@commands.options("id", "at")
def record_service(ctx: commands.Context, args: commands.Args) -> Record:
    asset = commands.get_guarded(
        ctx, "fire_assets", args, ("in_service", "quarantined"), "asset #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(asset["installed_at"])):
        raise ValidationError("service date is before installation")
    if asset["last_service_at"] and at < parse_ts(str(asset["last_service_at"])):
        raise ValidationError("service date is before the previous service")
    updated = ctx.store.update("fire_assets", int(asset["id"]), {"last_service_at": format_ts(at)})
    updated["service_due_at"] = service_due_at(updated)
    return updated


@commands.options("at", "days")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Assets due service within N days of an explicit date."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    for asset in ctx.store.list("fire_assets", order="code"):
        if asset["status"] == "retired":
            continue
        due_at = parse_ts(service_due_at(asset))
        if due_at <= horizon:
            asset["service_due_at"] = format_ts(due_at)
            asset["overdue"] = due_at < at
            rows.append(asset)
    return rows


@commands.options()
def alerts(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Uncleared failing checks, oldest first, viewer-safe."""
    return ctx.store.list("fire_checks", where={"status": "action_required"}, order="checked_at")


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "fire_checks", "checked_at", args)
    assets = ctx.store.list("fire_assets")
    by_kind: dict[str, Record] = {}
    kinds = {int(asset["id"]): str(asset["kind"]) for asset in assets}
    for row in rows:
        bucket = by_kind.setdefault(kinds[int(row["asset_id"])], {"checks": 0, "fails": 0})
        bucket["checks"] += 1
        if row["result"] == "fail":
            bucket["fails"] += 1
    return {
        "checks": len(rows),
        "fails": sum(1 for row in rows if row["result"] == "fail"),
        "pass_rate": (
            round(sum(1 for row in rows if row["result"] == "pass") / len(rows), 4)
            if rows
            else None
        ),
        "assets_by_status": commands.by_status(assets),
        "by_kind": by_kind,
    }


COMMANDS = (
    commands.cmd("fire add", "Add a fire safety asset (manager).", add_asset),
    commands.cmd("fire list", "List fire assets with due dates.", list_assets),
    commands.cmd("fire show", "Show one fire asset.", show_asset),
    commands.cmd("fire check", "Record a check; failure quarantines.", check),
    commands.cmd("fire checks", "List fire checks.", list_checks),
    commands.cmd("fire clear", "Clear a finding after a pass (manager).", clear),
    commands.cmd("fire service", "Record a service visit.", record_service),
    commands.cmd("fire due", "Assets due service within N days.", due),
    commands.cmd("fire alerts", "Uncleared failing checks.", alerts),
    commands.cmd("fire retire", "Retire an asset (manager).", retire_asset),
    commands.cmd("fire summary", "Check outcomes over a window (manager).", summary),
)
