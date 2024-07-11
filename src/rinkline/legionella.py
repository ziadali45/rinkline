"""Water outlets and legionella flushing: little-used outlets first.

Rules unique to this slice:
- Every outlet declares a flush interval in days; an outlet with
  no flush inside its interval is overdue, and the overdue list
  sorts by days overdue so the worst outlet is worked first.
- A flush records duration in whole seconds and the outlet
  temperature in integer tenths of a degree. Hot outlets must
  reach at least 500 tenths (50.0 C) and cold outlets at most
  200 tenths (20.0 C) by the end of the flush; a flush that
  misses its temperature is recorded as failed, not hidden.
- A failed flush, or two consecutive overdue cycles, puts the
  outlet into remedial status: it needs a manager to return it
  to service after a passing flush, so a lukewarm shower cannot
  drift back into use on a tick-box.
- Sentinel outlets (nearest and furthest from the calorifier)
  are flagged and reported separately, because their temperatures
  are the ones that prove the whole loop.
- Outlet codes and overdue state are viewer-safe. Recording a
  flush needs an operator; remedial release needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, flag, ref, stamp, status, text

OUTLET_KINDS = ("shower", "tap", "drinking_fountain", "hose_point")
SUPPLIES = ("hot", "cold")
HOT_MIN_TENTHS_C = 500
COLD_MAX_TENTHS_C = 200
MIN_FLUSH_SECONDS = 60


def temperature_passes(supply: str, tenths_c: int) -> bool:
    if supply == "hot":
        return tenths_c >= HOT_MIN_TENTHS_C
    if supply == "cold":
        return tenths_c <= COLD_MAX_TENTHS_C
    raise ValidationError(f"unknown water supply {supply!r}")


def _validate_outlet(_store: Store, values: Record) -> None:
    if int(values["flush_interval_days"]) > 31:
        raise ValidationError("no outlet waits more than 31 days between flushes")


def _validate_flush(store: Store, values: Record) -> None:
    outlet = store.get("water_outlets", int(values["outlet_id"]))
    if values["status"] in ("passed", "failed") and outlet["status"] == "retired":
        raise ConflictError(f"outlet {outlet['code']} is retired")
    if int(values["duration_seconds"]) < MIN_FLUSH_SECONDS:
        raise ValidationError(f"a flush runs at least {MIN_FLUSH_SECONDS} seconds")


def _classify_flush(store: Store, values: Record) -> None:
    _validate_flush(store, values)
    outlet = store.get("water_outlets", int(values["outlet_id"]))
    passed = temperature_passes(str(outlet["supply"]), int(values["temp_tenths_c"]))
    values["status"] = "passed" if passed else "failed"


OUTLET_SPEC = Spec(
    table="water_outlets",
    fields=(
        text("code", max_length=24),
        text("kind", choices=OUTLET_KINDS),
        text("supply", choices=SUPPLIES),
        text("location", max_length=60),
        count("flush_interval_days", minimum=1, maximum=90),
        flag("sentinel"),
        status("in_service", ("in_service", "remedial", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("remedial", "retired"),
        "remedial": ("in_service", "retired"),
    },
    validate=_validate_outlet,
)

FLUSH_SPEC = Spec(
    table="outlet_flushes",
    fields=(
        ref("outlet_id"),
        stamp("flushed_at"),
        count("duration_seconds", minimum=1, maximum=86_400),
        Field("temp_tenths_c", "int", minimum=-100, maximum=1_000),
        text("flushed_by", max_length=60),
        status("passed", ("passed", "failed", "void")),
    ),
    transitions={"passed": ("void",), "failed": ("void",)},
    before_create=_classify_flush,
    before_update=_validate_flush,
)

SPECS = {spec.table: spec for spec in (OUTLET_SPEC, FLUSH_SPEC)}


@commands.options()
def policy(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Temperature thresholds and flush rules; viewer-safe."""
    return {
        "outlet_kinds": list(OUTLET_KINDS),
        "hot_min_tenths_c": HOT_MIN_TENTHS_C,
        "cold_max_tenths_c": COLD_MAX_TENTHS_C,
        "min_flush_seconds": MIN_FLUSH_SECONDS,
        "max_interval_days": 31,
    }


add_outlet = commands.creator(
    "water_outlets", ("code", "kind", "supply", "location", "flush_interval_days", "sentinel")
)
list_outlets = commands.lister("water_outlets", order="code", filters=("kind", "supply", "status"))


def _flushes(store: Store, outlet_id: int) -> list[Record]:
    return [
        row
        for row in store.list("outlet_flushes", where={"outlet_id": outlet_id}, order="flushed_at")
        if row["status"] != "void"
    ]


@commands.options("outlet_id", "flushed_at", "duration_seconds", "temp_tenths_c", "flushed_by")
def flush(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "outlet_id": commands.require_int(args, "outlet_id"),
        "flushed_at": commands.require(args, "flushed_at"),
        "duration_seconds": commands.require_int(args, "duration_seconds"),
        "temp_tenths_c": commands.require_int(args, "temp_tenths_c"),
        "flushed_by": commands.require(args, "flushed_by"),
    }
    with ctx.store.transaction():
        entry = ctx.store.create("outlet_flushes", values)
        outlet = ctx.store.get("water_outlets", int(values["outlet_id"]))
        if entry["status"] == "failed" and outlet["status"] == "in_service":
            ctx.store.transition("water_outlets", int(outlet["id"]), "remedial")
        return entry


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Outlets past their flush interval, worst first (viewer)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for outlet in ctx.store.list("water_outlets", order="code"):
        if outlet["status"] == "retired":
            continue
        history = _flushes(ctx.store, int(outlet["id"]))
        passed = [row for row in history if row["status"] == "passed"]
        last = parse_ts(str(passed[-1]["flushed_at"])) if passed else None
        due = last + timedelta(days=int(outlet["flush_interval_days"])) if last else None
        if due is None or at > due:
            rows.append(
                {
                    "code": outlet["code"],
                    "kind": outlet["kind"],
                    "supply": outlet["supply"],
                    "sentinel": bool(int(outlet["sentinel"])),
                    "status": outlet["status"],
                    "days_overdue": (at - due).days if due else None,
                }
            )
    return sorted(
        rows,
        key=lambda row: (
            row["days_overdue"] is not None,
            -(row["days_overdue"] or 0),
            str(row["code"]),
        ),
    )


@commands.options("id", "at")
def release(ctx: commands.Context, args: commands.Args) -> Record:
    """Manager returns a remedial outlet after a passing flush."""
    outlet = commands.get_guarded(
        ctx, "water_outlets", args, ("remedial",), "outlet #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    history = _flushes(ctx.store, int(outlet["id"]))
    recent_pass = [
        row
        for row in history
        if row["status"] == "passed" and parse_ts(str(row["flushed_at"])) >= at - timedelta(days=7)
    ]
    if not recent_pass:
        raise ConflictError("release needs a passing flush inside the last 7 days")
    return ctx.store.transition("water_outlets", int(outlet["id"]), "in_service")


@commands.options("id", "at")
def retire(ctx: commands.Context, args: commands.Args) -> Record:
    outlet = commands.get_guarded(
        ctx, "water_outlets", args, ("in_service", "remedial"), "outlet #{id} is {status}"
    )
    commands.require_date(args, "at")
    return ctx.store.transition("water_outlets", int(outlet["id"]), "retired")


@commands.options("at")
def sentinels(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Latest flush result for sentinel outlets (viewer)."""
    commands.require_date(args, "at")
    rows: list[Record] = []
    for outlet in ctx.store.list("water_outlets", order="code"):
        if not int(outlet["sentinel"]) or outlet["status"] == "retired":
            continue
        history = _flushes(ctx.store, int(outlet["id"]))
        last = history[-1] if history else None
        rows.append(
            {
                "code": outlet["code"],
                "supply": outlet["supply"],
                "status": outlet["status"],
                "last_result": last["status"] if last else None,
                "last_temp_tenths_c": last["temp_tenths_c"] if last else None,
                "last_flushed_at": last["flushed_at"] if last else None,
            }
        )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = [
        row
        for row in commands.window_rows(ctx.store, "outlet_flushes", "flushed_at", args)
        if row["status"] != "void"
    ]
    return {
        "flushes": len(rows),
        "passed": sum(1 for row in rows if row["status"] == "passed"),
        "failed": sum(1 for row in rows if row["status"] == "failed"),
        "flush_seconds": sum(int(row["duration_seconds"]) for row in rows),
        "outlets_remedial": ctx.store.count("water_outlets", where={"status": "remedial"}),
        "outlets_in_service": ctx.store.count("water_outlets", where={"status": "in_service"}),
    }


COMMANDS = (
    commands.cmd("water policy", "Flush thresholds and rules.", policy),
    commands.cmd("water outlet-add", "Add a water outlet (manager).", add_outlet),
    commands.cmd("water outlets", "List water outlets.", list_outlets),
    commands.cmd("water flush", "Record an outlet flush.", flush),
    commands.cmd("water overdue", "Outlets past their interval.", overdue),
    commands.cmd("water release", "Release a remedial outlet (manager).", release),
    commands.cmd("water retire", "Retire an outlet (manager).", retire),
    commands.cmd("water sentinels", "Sentinel outlet results.", sentinels),
    commands.cmd("water summary", "Flush totals (manager).", summary),
)
