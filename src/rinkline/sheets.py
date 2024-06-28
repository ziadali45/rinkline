"""Ice sheets and resurfacing logs.

Ice rules that belong to this slice alone:
- A sheet's surface must stay in the safe band of 20-60 mm. Below 20 mm
  the concrete shows through under a skate edge; above 60 mm the slab
  insulates itself from the refrigeration plant and goes soft.
- Resurfacing shaves then floods. It may never remove more than 3 mm in
  one pass (the blade chatters and leaves ridges), and a thin sheet
  (< 25 mm) must receive a real flood: at least 0.35 litres per m².
- A closed sheet cannot be resurfaced until it is reopened.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, now_text, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, flag, ref, stamp, status, text

MIN_THICKNESS_MM = 20.0
MAX_THICKNESS_MM = 60.0
THIN_ICE_MM = 25.0
MAX_SHAVE_MM = 3.0
FLOOD_LITRES_PER_M2 = 0.35


def _thickness(name: str) -> Field:
    return Field(name, "float", minimum=MIN_THICKNESS_MM, maximum=MAX_THICKNESS_MM)


SHEET_SPEC = Spec(
    table="ice_sheets",
    fields=(
        text("name"),
        Field("length_m", "float", minimum=10, maximum=120),
        Field("width_m", "float", minimum=8, maximum=60),
        _thickness("current_thickness_mm"),
        status("active", ("active", "resurfacing", "closed")),
        stamp("last_resurfaced_at", required=False),
    ),
    unique=("name",),
    transitions={
        "active": ("resurfacing", "closed"),
        "resurfacing": ("active", "closed"),
        "closed": ("active",),
    },
)


def open_sheet_window(
    store: Store, values: Record, what: str
) -> tuple[Record, datetime, datetime, float]:
    """The open sheet and window length for a sheet booking record.

    One place refuses a closed sheet and a backwards window, so
    camps, drop-ins, groups, parties, and sessions cannot drift
    apart on what booking closed ice means. Returns the sheet row
    and the exact window length in minutes.
    """
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, what)
    return sheet, starts, ends, minutes_between(starts, ends)


def sheet_area_m2(sheet: Record) -> float:
    return float(sheet["length_m"]) * float(sheet["width_m"])


def recommended_flood_litres(sheet: Record) -> float:
    """Water for a proper flood pass over the whole surface."""
    return round(sheet_area_m2(sheet) * FLOOD_LITRES_PER_M2, 1)


def ice_quality(thickness_mm: float) -> str:
    if thickness_mm < THIN_ICE_MM:
        return "thin"
    return "heavy" if thickness_mm > 50.0 else "good"


def _validate_resurfacing(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; reopen it before resurfacing")
    before, after = float(values["thickness_before_mm"]), float(values["thickness_after_mm"])
    if after < before - MAX_SHAVE_MM:
        raise ValidationError(
            f"one pass may shave at most {MAX_SHAVE_MM:g} mm ({before:g} -> {after:g})"
        )
    if before < THIN_ICE_MM:
        needed = recommended_flood_litres(sheet)
        if float(values["water_litres"]) < needed:
            raise ValidationError(
                f"thin ice ({before:g} mm) needs a flood of at least {needed:g} litres"
            )


LOG_SPEC = Spec(
    table="resurfacing_logs",
    fields=(
        ref("sheet_id"),
        text("operator"),
        _thickness("thickness_before_mm"),
        _thickness("thickness_after_mm"),
        Field("water_litres", "float", minimum=0, maximum=5000),
        flag("blade_changed"),
        text("notes", 500, required=False, default=""),
    ),
    before_create=_validate_resurfacing,
)

SPECS = {SHEET_SPEC.table: SHEET_SPEC, LOG_SPEC.table: LOG_SPEC}


def _enrich_sheet(_ctx: commands.Context, sheet: Record) -> None:
    sheet["area_m2"] = sheet_area_m2(sheet)
    sheet["ice_quality"] = ice_quality(float(sheet["current_thickness_mm"]))


def _enrich_show(ctx: commands.Context, sheet: Record) -> None:
    _enrich_sheet(ctx, sheet)
    sheet["recommended_flood_litres"] = recommended_flood_litres(sheet)
    sheet["recent_resurfacing"] = ctx.store.list(
        "resurfacing_logs", where={"sheet_id": sheet["id"]}
    )[-5:]


add_sheet = commands.creator("ice_sheets", ("name", "length_m", "width_m", "current_thickness_mm"))
list_sheets = commands.lister("ice_sheets", order="name", enrich=_enrich_sheet)
show_sheet = commands.shower("ice_sheets", enrich=_enrich_show)
close_sheet = commands.transitioner("ice_sheets", "closed")
reopen_sheet = commands.transitioner("ice_sheets", "active")


@commands.options(
    "sheet_id",
    "thickness_before_mm",
    "thickness_after_mm",
    "water_litres",
    "blade_changed",
    "notes",
)
def resurface(ctx: commands.Context, args: commands.Args) -> Record:
    """Log a pass and fold its result back onto the sheet atomically."""
    keys = (
        "sheet_id",
        "thickness_before_mm",
        "thickness_after_mm",
        "water_litres",
        "blade_changed",
        "notes",
    )
    with ctx.store.transaction():
        log = ctx.store.create(
            "resurfacing_logs", {**commands.pick(args, keys), "operator": ctx.actor.name}
        )
        ctx.store.update(
            "ice_sheets",
            int(log["sheet_id"]),
            {
                "current_thickness_mm": log["thickness_after_mm"],
                "last_resurfaced_at": now_text(),
            },
        )
    return log


COMMANDS = (
    commands.cmd("sheets add", "Register an ice sheet.", add_sheet),
    commands.cmd("sheets list", "List sheets with area and ice quality.", list_sheets),
    commands.cmd("sheets show", "Show one sheet and recent resurfacing.", show_sheet),
    commands.cmd("sheets resurface", "Log a resurfacing pass.", resurface),
    commands.cmd("sheets close", "Close a sheet.", close_sheet),
    commands.cmd("sheets reopen", "Reopen a closed sheet.", reopen_sheet),
)
