"""Floor conversion: ice to event floor and back again.

Rules unique to this slice:
- Covering a sheet takes insulated floor panels of exactly
  2 m2 each; a 60 m by 30 m sheet needs 900 panels, and the
  panel count is computed from the sheet, not estimated.
- Conversion labour is crew-hours in tenths: laying panels runs
  at 60 panels per crew-hour, so the plan states crew and hours
  and refuses a window too short for the arithmetic.
- The ice under the floor keeps melting at a stated rate; a
  conversion longer than 72 hours needs a thickness check before
  the floor comes up, recorded against the conversion.
- Refreezing after an event is logged in millimetres rebuilt per
  flood; the sheet returns to skating only at 30 mm or better.
- Conversion costs and crew names are manager-only; the panel
  arithmetic is public.
"""

from __future__ import annotations

import math
from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import sheet_area_m2
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

PANEL_AREA_M2 = 2
PANELS_PER_CREW_HOUR = 60
MAX_COVER_HOURS = 72
SKATING_MIN_THICKNESS_MM = 30
EVENT_KINDS = ("concert", "exhibition", "banquet", "conference", "other")


def panels_needed(area_m2: float) -> int:
    if area_m2 <= 0:
        raise ValidationError("area_m2 must be positive")
    return math.ceil(area_m2 / PANEL_AREA_M2)


def crew_hours_tenths(panels: int) -> int:
    if panels < 1:
        raise ValidationError("panels must be at least 1")
    return math.ceil(panels * 10 / PANELS_PER_CREW_HOUR)


def _conversion(store: Store, conversion_id: int) -> Record:
    return store.get("floor_conversions", conversion_id)


def _validate_conversion(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    panels = panels_needed(sheet_area_m2(sheet))
    values["panels"] = panels
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts:
        raise ValidationError("conversion ends_at must be after starts_at")
    window_hours = (ends - starts).total_seconds() / 3600
    needed_hours = crew_hours_tenths(panels) / 10 / int(values["crew_size"])
    if window_hours < needed_hours:
        raise ValidationError(
            f"laying {panels} panels needs {needed_hours:.1f} hours with "
            f"{values['crew_size']} crew; the window is {window_hours:.1f}"
        )
    if creating(values):
        for row in store.list("floor_conversions", where={"sheet_id": sheet["id"]}):
            if row["status"] in ("planned", "covered"):
                raise ConflictError(f"sheet already has conversion #{row['id']} {row['status']}")


def _validate_check(store: Store, values: Record) -> None:
    conversion = _conversion(store, int(values["conversion_id"]))
    if parse_ts(str(values["checked_at"])) < parse_ts(str(conversion["starts_at"])):
        raise ValidationError("checked_at cannot precede the conversion start")


def _validate_refreeze(store: Store, values: Record) -> None:
    conversion = _conversion(store, int(values["conversion_id"]))
    if conversion["status"] not in ("uncovered", "refreezing"):
        raise ConflictError(
            f"conversion #{conversion['id']} is {conversion['status']}, not refreezing"
        )
    if int(values["thickness_mm"]) < 1:
        raise ValidationError("thickness_mm must be at least 1")


CONVERSION_SPEC = spec(
    "floor_conversions",
    sheet_id=ref(),
    event_kind=text(choices=EVENT_KINDS),
    starts_at=stamp(),
    ends_at=stamp(),
    crew_size=count(minimum=2, maximum=40),
    panels=count(minimum=0, maximum=100_000, default=0),
    cost_cents=money(default=0),
    status=status(
        "planned", ("planned", "covered", "uncovered", "refreezing", "complete", "cancelled")
    ),
    transitions={
        "planned": ("covered", "cancelled"),
        "covered": ("uncovered",),
        "uncovered": ("refreezing",),
        "refreezing": ("complete",),
    },
    validate=_validate_conversion,
)

CHECK_SPEC = spec(
    "conversion_thickness_checks",
    conversion_id=ref(),
    checked_at=stamp(),
    thickness_mm=count(minimum=0, maximum=200),
    checked_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_check,
)

REFREEZE_SPEC = spec(
    "conversion_refreezes",
    conversion_id=ref(),
    flooded_at=stamp(),
    thickness_mm=count(minimum=1, maximum=200),
    water_litres=count(minimum=0, maximum=1_000_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_refreeze,
)

SPECS = {s.table: s for s in (CONVERSION_SPEC, CHECK_SPEC, REFREEZE_SPEC)}


# -- service layer ---------------------------------------------------
def conversion_position(store: Store, conversion_id: int, at: datetime) -> Record:
    """Panels, cover duration, checks, and refreeze state."""
    conversion = _conversion(store, conversion_id)
    starts = parse_ts(str(conversion["starts_at"]))
    ends = parse_ts(str(conversion["ends_at"]))
    cover_hours = (ends - starts).total_seconds() / 3600
    checks = [
        row
        for row in store.list("conversion_thickness_checks", where={"conversion_id": conversion_id})
        if row["status"] == "recorded"
    ]
    refreezes = [
        row
        for row in store.list("conversion_refreezes", where={"conversion_id": conversion_id})
        if row["status"] == "recorded"
    ]
    latest_thickness = int(refreezes[-1]["thickness_mm"]) if refreezes else None
    return {
        "conversion_id": conversion_id,
        "status": conversion["status"],
        "panels": conversion["panels"],
        "crew_hours_tenths": crew_hours_tenths(int(conversion["panels"])),
        "cover_hours_tenths": int(cover_hours * 10),
        "thickness_check_required": cover_hours > MAX_COVER_HOURS,
        "thickness_checks": len(checks),
        "latest_thickness_mm": latest_thickness,
        "skating_ready": (
            latest_thickness is not None and latest_thickness >= SKATING_MIN_THICKNESS_MM
        ),
    }


def complete_conversion(store: Store, conversion_id: int, at: str) -> Record:
    """Complete only when refrozen ice is skating thickness."""
    parse_ts(at, "at")
    position = conversion_position(store, conversion_id, parse_ts(at))
    if not position["skating_ready"]:
        raise ConflictError(
            f"ice is {position['latest_thickness_mm']} mm; skating needs "
            f"{SKATING_MIN_THICKNESS_MM} mm"
        )
    if position["thickness_check_required"] and not position["thickness_checks"]:
        raise ConflictError("a cover over 72 hours needs a thickness check first")
    return store.transition("floor_conversions", conversion_id, "complete")


def conversion_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Conversions and costs over a window (manager)."""
    rows = store.list_between("floor_conversions", "starts_at", format_ts(start), format_ts(end))
    return {
        "conversions": len(rows),
        "by_event_kind": commands.counts_by(rows, "event_kind", EVENT_KINDS),
        "panels_laid": commands.total_cents(rows, "panels"),
        "cost_cents": commands.total_cents(rows, "cost_cents"),
        "complete": commands.count_where(rows, "status", "complete"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    event_kinds=EVENT_KINDS,
    panel_area_m2=PANEL_AREA_M2,
    panels_per_crew_hour=PANELS_PER_CREW_HOUR,
    max_cover_hours=MAX_COVER_HOURS,
    skating_min_thickness_mm=SKATING_MIN_THICKNESS_MM,
)
list_conversions = commands.lister(
    "floor_conversions",
    order="starts_at",
    filters=("event_kind", "status"),
    int_filters=("sheet_id",),
)
plan = commands.creator(
    "floor_conversions",
    ("sheet_id", "event_kind", "starts_at", "ends_at", "crew_size", "cost_cents"),
)
cover = commands.dated_transitioner("floor_conversions", "covered")
uncover = commands.dated_transitioner("floor_conversions", "uncovered")
begin_refreeze = commands.dated_transitioner("floor_conversions", "refreezing")
check = commands.creator(
    "conversion_thickness_checks",
    ("conversion_id", "checked_at", "thickness_mm", "checked_by"),
)
list_checks = commands.lister(
    "conversion_thickness_checks", order="checked_at", int_filters=("conversion_id",)
)
refreeze = commands.creator(
    "conversion_refreezes",
    ("conversion_id", "flooded_at", "thickness_mm", "water_litres"),
)
list_refreezes = commands.lister(
    "conversion_refreezes", order="flooded_at", int_filters=("conversion_id",)
)


@commands.options("area_m2")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    area = commands.require_int(args, "area_m2")
    panels = panels_needed(float(area))
    return {
        "area_m2": area,
        "panels": panels,
        "crew_hours_tenths": crew_hours_tenths(panels),
    }


@commands.options("conversion_id", "at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Position of one floor conversion (manager)."""
    return conversion_position(
        ctx.store,
        commands.require_int(args, "conversion_id"),
        commands.require_date(args, "at"),
    )


@commands.options("id", "at")
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a conversion at skating thickness (manager)."""
    return complete_conversion(
        ctx.store, commands.require_int(args, "id"), commands.require(args, "at")
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Conversion summary over a window (manager)."""
    start, end = commands.date_window(args)
    return conversion_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "conversion",
    ("catalogue", "Panel size, laying rate, cover limit.", catalogue),
    ("quote", "Panels and crew hours for an area.", quote),
    ("plan", "Plan a floor conversion (manager).", plan),
    ("list", "Conversion register (manager).", list_conversions),
    ("position", "Conversion position (manager).", position),
    ("cover", "Mark the floor covered (manager).", cover),
    ("uncover", "Mark the floor uncovered (manager).", uncover),
    ("check", "Record a thickness check.", check),
    ("checks", "Thickness check register (manager).", list_checks),
    ("refreeze-begin", "Begin refreezing (manager).", begin_refreeze),
    ("refreeze", "Record a refreeze flood.", refreeze),
    ("refreezes", "Refreeze register (manager).", list_refreezes),
    ("complete", "Complete at skating thickness (manager).", complete),
    ("summary", "Conversion summary over a window (manager).", summary),
)
