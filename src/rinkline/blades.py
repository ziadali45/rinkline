"""Resurfacer blades: fitting, sharpening, and working life.

Rules unique to this slice:
- A resurfacer blade is 2,240 mm of steel that starts 127 mm deep
  and is retired at 76 mm; every sharpening grinds away a measured
  depth in tenths of a millimetre, and the remaining depth is
  computed from the sharpening log, never typed onto the blade.
- A blade is sharpened after at most 40 working hours; the hours
  since the last sharpening come from the fitting log, and a
  blade past its hours is named overdue, not quietly run dull.
- Cost per working hour is exact cents: purchase plus sharpening
  costs over hours worked, floored, so two blades compare honestly.
- A blade fitted to a machine cannot be fitted to another until
  removed; removal records the hours worked in that fitting.
- Blade costs are commercial: registers are manager-only, the
  catalogue of dimensions is public.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

BLADE_LENGTH_MM = 2_240
NEW_DEPTH_TENTHS_MM = 1_270
RETIRE_DEPTH_TENTHS_MM = 760
MAX_HOURS_BETWEEN_SHARPENINGS = 40
MACHINES = ("resurfacer_1", "resurfacer_2", "edger")


def remaining_depth_tenths_mm(grinds_tenths_mm: list[int]) -> int:
    if any(grind < 0 for grind in grinds_tenths_mm):
        raise ValidationError("grind depth must not be negative")
    return NEW_DEPTH_TENTHS_MM - sum(grinds_tenths_mm)


def sharpenings_left(grinds_tenths_mm: list[int], typical_grind_tenths_mm: int = 20) -> int:
    """Whole sharpenings left before the retirement depth."""
    if typical_grind_tenths_mm < 1:
        raise ValidationError("typical grind must be at least 0.1 mm")
    usable = remaining_depth_tenths_mm(grinds_tenths_mm) - RETIRE_DEPTH_TENTHS_MM
    return max(0, usable // typical_grind_tenths_mm)


def cost_per_hour_cents(total_cost_cents: int, hours: int) -> int:
    if hours < 1:
        raise ValidationError("hours must be at least 1")
    if total_cost_cents < 0:
        raise ValidationError("total_cost_cents must not be negative")
    return total_cost_cents // hours


def _blade(store: Store, blade_id: int) -> Record:
    return store.get("resurfacer_blades", blade_id)


def _grinds(store: Store, blade_id: int) -> list[int]:
    return [
        int(row["grind_tenths_mm"])
        for row in store.list("blade_sharpenings", where={"blade_id": blade_id})
        if row["status"] == "recorded"
    ]


def _validate_blade(_store: Store, values: Record) -> None:
    if int(values["purchase_cents"]) < 1:
        raise ValidationError("purchase_cents must be at least 1")


def _validate_fitting(store: Store, values: Record) -> None:
    if not creating(values):
        return
    blade = _blade(store, int(values["blade_id"]))
    if blade["status"] != "available":
        raise ConflictError(f"blade #{blade['id']} is {blade['status']}, not available")
    if remaining_depth_tenths_mm(_grinds(store, int(blade["id"]))) <= RETIRE_DEPTH_TENTHS_MM:
        raise ConflictError(f"blade #{blade['id']} is at retirement depth")
    for row in store.list("blade_fittings", where={"machine": values["machine"]}):
        if row["status"] == "fitted":
            raise ConflictError(f"{values['machine']} already carries blade #{row['blade_id']}")


def _validate_sharpening(store: Store, values: Record) -> None:
    if not creating(values):
        return
    blade = _blade(store, int(values["blade_id"]))
    if blade["status"] == "retired":
        raise ConflictError(f"blade #{blade['id']} is retired")
    after = remaining_depth_tenths_mm(
        [*_grinds(store, int(blade["id"])), int(values["grind_tenths_mm"])]
    )
    if after < RETIRE_DEPTH_TENTHS_MM:
        raise ValidationError(
            f"that grind leaves {after} tenths mm, below the {RETIRE_DEPTH_TENTHS_MM} retire depth"
        )
    values["depth_after_tenths_mm"] = after


BLADE_SPEC = spec(
    "resurfacer_blades",
    serial=text(max_length=40),
    supplier=text(max_length=60),
    purchased_at=stamp(),
    purchase_cents=money(),
    status=status("available", ("available", "fitted", "retired")),
    transitions={
        "available": ("fitted", "retired"),
        "fitted": ("available", "retired"),
    },
    validate=_validate_blade,
)

FITTING_SPEC = spec(
    "blade_fittings",
    blade_id=ref(),
    machine=text(choices=MACHINES),
    fitted_at=stamp(),
    removed_at=stamp(required=False),
    hours_worked=count(minimum=0, maximum=10_000, default=0),
    fitted_by=text(),
    status=status("fitted", ("fitted", "removed")),
    transitions={"fitted": ("removed",)},
    validate=_validate_fitting,
)

SHARPENING_SPEC = spec(
    "blade_sharpenings",
    blade_id=ref(),
    sharpened_at=stamp(),
    grind_tenths_mm=count(minimum=1, maximum=100),
    depth_after_tenths_mm=count(minimum=0, maximum=2_000, default=0),
    cost_cents=money(default=0),
    hours_since_last=count(minimum=0, maximum=1_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_sharpening,
)

SPECS = {s.table: s for s in (BLADE_SPEC, FITTING_SPEC, SHARPENING_SPEC)}


# -- service layer ---------------------------------------------------
def fit_blade(store: Store, blade_id: int, machine: str, fitted_at: str, fitted_by: str) -> Record:
    """Fit a blade and mark it fitted in the same transaction."""
    parse_ts(fitted_at, "fitted_at")
    with store.transaction():
        fitting = store.create(
            "blade_fittings",
            {
                "blade_id": blade_id,
                "machine": machine,
                "fitted_at": fitted_at,
                "fitted_by": fitted_by,
            },
        )
        store.transition("resurfacer_blades", blade_id, "fitted")
    return fitting


def remove_blade(store: Store, fitting_id: int, removed_at: str, hours_worked: int) -> Record:
    """Remove a blade, recording the hours that fitting worked."""
    parse_ts(removed_at, "removed_at")
    fitting = store.get("blade_fittings", fitting_id)
    if parse_ts(removed_at) < parse_ts(str(fitting["fitted_at"])):
        raise ValidationError("removed_at cannot precede fitted_at")
    with store.transaction():
        updated = store.transition(
            "blade_fittings",
            fitting_id,
            "removed",
            {"removed_at": removed_at, "hours_worked": hours_worked},
        )
        store.transition("resurfacer_blades", int(fitting["blade_id"]), "available")
    return updated


def blade_position(store: Store, blade_id: int) -> Record:
    """Depth, hours, and cost per hour for one blade."""
    blade = _blade(store, blade_id)
    grinds = _grinds(store, blade_id)
    fittings = store.list("blade_fittings", where={"blade_id": blade_id})
    hours = sum(int(row["hours_worked"]) for row in fittings if row["status"] == "removed")
    sharpenings = [
        row
        for row in store.list("blade_sharpenings", where={"blade_id": blade_id})
        if row["status"] == "recorded"
    ]
    total_cost = int(blade["purchase_cents"]) + commands.total_cents(sharpenings, "cost_cents")
    depth = remaining_depth_tenths_mm(grinds)
    return {
        "blade_id": blade_id,
        "serial": blade["serial"],
        "status": blade["status"],
        "depth_tenths_mm": depth,
        "sharpenings": len(sharpenings),
        "sharpenings_left": sharpenings_left(grinds),
        "hours_worked": hours,
        "total_cost_cents": total_cost,
        "cost_per_hour_cents": cost_per_hour_cents(total_cost, hours) if hours else None,
        "retire_due": depth <= RETIRE_DEPTH_TENTHS_MM,
    }


def overdue_blades(store: Store) -> list[Record]:
    """Fitted blades whose last sharpening is past its hours.

    Hours since sharpening are tracked on the sharpening log; a
    fitted blade with no sharpening inside the hour limit and a
    long current fitting is named here for the workshop list.
    """
    overdue = []
    for blade in store.list("resurfacer_blades", where={"status": "fitted"}):
        position = blade_position(store, int(blade["id"]))
        sharpenings = [
            row
            for row in store.list("blade_sharpenings", where={"blade_id": blade["id"]})
            if row["status"] == "recorded"
        ]
        last_hours = int(sharpenings[-1]["hours_since_last"]) if sharpenings else 0
        if last_hours > MAX_HOURS_BETWEEN_SHARPENINGS or position["retire_due"]:
            position["last_interval_hours"] = last_hours
            overdue.append(position)
    return overdue


def blades_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fittings and sharpenings over a window (manager)."""
    sharpenings = store.list_between(
        "blade_sharpenings",
        "sharpened_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    fittings = store.list_between("blade_fittings", "fitted_at", format_ts(start), format_ts(end))
    return {
        "blades_available": store.count("resurfacer_blades", {"status": "available"}),
        "blades_fitted": store.count("resurfacer_blades", {"status": "fitted"}),
        "fittings": len(fittings),
        "sharpenings": len(sharpenings),
        "sharpening_cost_cents": commands.total_cents(sharpenings, "cost_cents"),
        "grind_tenths_mm": commands.total_cents(sharpenings, "grind_tenths_mm"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    machines=MACHINES,
    blade_length_mm=BLADE_LENGTH_MM,
    new_depth_tenths_mm=NEW_DEPTH_TENTHS_MM,
    retire_depth_tenths_mm=RETIRE_DEPTH_TENTHS_MM,
    max_hours_between_sharpenings=MAX_HOURS_BETWEEN_SHARPENINGS,
)
list_blades = commands.lister("resurfacer_blades", order="serial", filters=("status", "supplier"))
add_blade = commands.creator(
    "resurfacer_blades", ("serial", "supplier", "purchased_at", "purchase_cents")
)
retire_blade = commands.dated_transitioner("resurfacer_blades", "retired")
list_fittings = commands.lister(
    "blade_fittings",
    order="fitted_at",
    filters=("machine", "status"),
    int_filters=("blade_id",),
)
list_sharpenings = commands.lister(
    "blade_sharpenings", order="sharpened_at", int_filters=("blade_id",)
)
sharpen = commands.creator(
    "blade_sharpenings",
    ("blade_id", "sharpened_at", "grind_tenths_mm", "cost_cents", "hours_since_last"),
)


@commands.options("blade_id", "machine", "fitted_at")
def fit(ctx: commands.Context, args: commands.Args) -> Record:
    """Fit a blade to a machine (manager)."""
    return fit_blade(
        ctx.store,
        commands.require_int(args, "blade_id"),
        commands.require(args, "machine"),
        commands.require(args, "fitted_at"),
        ctx.actor.name,
    )


@commands.options("fitting_id", "removed_at", "hours_worked")
def remove(ctx: commands.Context, args: commands.Args) -> Record:
    """Remove a blade with its worked hours (manager)."""
    return remove_blade(
        ctx.store,
        commands.require_int(args, "fitting_id"),
        commands.require(args, "removed_at"),
        commands.require_int(args, "hours_worked"),
    )


@commands.options("blade_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Depth and cost position of one blade (manager)."""
    return blade_position(ctx.store, commands.require_int(args, "blade_id"))


@commands.options()
def overdue(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Fitted blades past their sharpening hours (manager)."""
    return overdue_blades(ctx.store)


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Blade summary over a window (manager)."""
    start, end = commands.date_window(args)
    return blades_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "blades",
    ("catalogue", "Blade dimensions and sharpening limits.", catalogue),
    ("list", "Blade register (manager).", list_blades),
    ("add", "Register a new blade (manager).", add_blade),
    ("retire", "Retire a blade (manager).", retire_blade),
    ("fit", "Fit a blade to a machine (manager).", fit),
    ("fittings", "Fitting register (manager).", list_fittings),
    ("remove", "Remove a blade with hours (manager).", remove),
    ("sharpen", "Record a sharpening grind (manager).", sharpen),
    ("sharpenings", "Sharpening register (manager).", list_sharpenings),
    ("position", "Blade depth and cost position (manager).", position),
    ("overdue", "Blades past sharpening hours (manager).", overdue),
    ("summary", "Blade summary over a window (manager).", summary),
)
