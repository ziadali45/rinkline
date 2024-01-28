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

from rinkline.commands import Args, Command, Context, pick, require_int
from rinkline.dates import now_text
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store

MIN_THICKNESS_MM = 20.0
MAX_THICKNESS_MM = 60.0
THIN_ICE_MM = 25.0
MAX_SHAVE_MM = 3.0
FLOOD_LITRES_PER_M2 = 0.35

SHEET_SPEC = Spec(
    table="ice_sheets",
    fields=(
        Field("name", max_length=80),
        Field("length_m", "float", minimum=10, maximum=120),
        Field("width_m", "float", minimum=8, maximum=60),
        Field("current_thickness_mm", "float", minimum=MIN_THICKNESS_MM, maximum=MAX_THICKNESS_MM),
        Field("status", default="active", choices=("active", "resurfacing", "closed")),
        Field("last_resurfaced_at", "ts", required=False),
    ),
    unique=("name",),
    status_field="status",
    transitions={
        "active": ("resurfacing", "closed"),
        "resurfacing": ("active", "closed"),
        "closed": ("active",),
    },
)


def sheet_area_m2(sheet: Record) -> float:
    return float(sheet["length_m"]) * float(sheet["width_m"])


def recommended_flood_litres(sheet: Record) -> float:
    """Water for a proper flood pass over the whole surface."""
    return round(sheet_area_m2(sheet) * FLOOD_LITRES_PER_M2, 1)


def ice_quality(thickness_mm: float) -> str:
    if thickness_mm < THIN_ICE_MM:
        return "thin"
    if thickness_mm > 50.0:
        return "heavy"
    return "good"


def _validate_resurfacing(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; reopen it before resurfacing")
    before = float(values["thickness_before_mm"])
    after = float(values["thickness_after_mm"])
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
        Field("sheet_id", "int", immutable=True),
        Field("operator", max_length=80),
        Field("thickness_before_mm", "float", minimum=MIN_THICKNESS_MM, maximum=MAX_THICKNESS_MM),
        Field("thickness_after_mm", "float", minimum=MIN_THICKNESS_MM, maximum=MAX_THICKNESS_MM),
        Field("water_litres", "float", minimum=0, maximum=5000),
        Field("blade_changed", "bool", default=0),
        Field("notes", required=False, default="", max_length=500),
    ),
    before_create=_validate_resurfacing,
)

SPECS = {SHEET_SPEC.table: SHEET_SPEC, LOG_SPEC.table: LOG_SPEC}


def add_sheet(ctx: Context, args: Args) -> Record:
    return ctx.store.create(
        "ice_sheets",
        pick(args, ("name", "length_m", "width_m", "current_thickness_mm")),
    )


def list_sheets(ctx: Context, _args: Args) -> list[Record]:
    sheets = ctx.store.list("ice_sheets", order="name")
    for sheet in sheets:
        sheet["area_m2"] = sheet_area_m2(sheet)
        sheet["ice_quality"] = ice_quality(float(sheet["current_thickness_mm"]))
    return sheets


def show_sheet(ctx: Context, args: Args) -> Record:
    sheet = ctx.store.get("ice_sheets", require_int(args, "id"))
    sheet["area_m2"] = sheet_area_m2(sheet)
    sheet["ice_quality"] = ice_quality(float(sheet["current_thickness_mm"]))
    sheet["recommended_flood_litres"] = recommended_flood_litres(sheet)
    sheet["recent_resurfacing"] = ctx.store.list(
        "resurfacing_logs", where={"sheet_id": sheet["id"]}, order="id"
    )[-5:]
    return sheet


def resurface(ctx: Context, args: Args) -> Record:
    """Log a pass and fold its result back onto the sheet atomically."""
    values = pick(
        args,
        (
            "sheet_id",
            "thickness_before_mm",
            "thickness_after_mm",
            "water_litres",
            "blade_changed",
            "notes",
        ),
    )
    values["operator"] = ctx.actor.name
    log = ctx.store.create("resurfacing_logs", values)
    ctx.store.update(
        "ice_sheets",
        int(log["sheet_id"]),
        {
            "current_thickness_mm": log["thickness_after_mm"],
            "last_resurfaced_at": now_text(),
        },
    )
    return log


def close_sheet(ctx: Context, args: Args) -> Record:
    return ctx.store.transition("ice_sheets", require_int(args, "id"), "closed")


def reopen_sheet(ctx: Context, args: Args) -> Record:
    return ctx.store.transition("ice_sheets", require_int(args, "id"), "active")


COMMANDS = (
    Command(
        "sheets add",
        "Register an ice sheet.",
        add_sheet,
        ("name", "length_m", "width_m", "current_thickness_mm"),
    ),
    Command("sheets list", "List sheets with area and ice quality.", list_sheets),
    Command("sheets show", "Show one sheet and recent resurfacing.", show_sheet, ("id",)),
    Command(
        "sheets resurface",
        "Log a resurfacing pass.",
        resurface,
        ("sheet_id", "thickness_before_mm", "thickness_after_mm", "water_litres"),
    ),
    Command("sheets close", "Close a sheet.", close_sheet, ("id",)),
    Command("sheets reopen", "Reopen a closed sheet.", reopen_sheet, ("id",)),
)
