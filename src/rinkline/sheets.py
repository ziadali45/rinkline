"""Ice sheets: thickness, resurfacing logs, surveys, and edge work.

Ice rules that belong to this slice alone:
- A sheet's surface must stay in the safe band of 20-60 mm. Below
  20 mm the concrete shows through under a skate edge; above
  60 mm the slab insulates itself from the refrigeration plant
  and goes soft.
- Resurfacing shaves then floods. It may never remove more than
  3 mm in one pass (the blade chatters and leaves ridges), and a
  thin sheet (< 25 mm) must receive a real flood: at least 0.35
  litres per m². A closed sheet cannot be resurfaced until it is
  reopened.
- Thickness surveys measure the sheet on a grid of at least nine
  points, in exact tenths of a millimetre: minimum, maximum, and
  mean. The three must agree (min <= mean <= max) inside the
  creating transaction, and the verdict is derived — thin when
  the minimum is under 25.0 mm, uneven when the spread passes
  10.0 mm, sound otherwise — so a sheet that is fine on average
  but thin at the crease is named as thin.
- Edge work is the hand work the resurfacer cannot reach: boards,
  goal creases, centre ice. It is logged with exact minutes and
  water in tenths of a litre, by the authenticated operator, and
  a closed sheet takes no edge work either.
- The thickness summary reads the latest survey per sheet and
  names sheets with no survey at all, because an unmeasured
  sheet is a finding, not a blank.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.sheets_services import (
    EDGE_KINDS,
    EDGE_WORK_SPEC,
    FLOOD_LITRES_PER_M2,
    LOG_SPEC,
    MAX_SHAVE_MM,
    MAX_THICKNESS_MM,
    MIN_GRID_POINTS,
    MIN_THICKNESS_MM,
    SHEET_SPEC,
    SPECS,
    SURVEY_SPEC,
    THIN_ICE_MM,
    THIN_TENTHS_MM,
    UNEVEN_SPREAD_TENTHS_MM,
    ice_quality,
    log_edge_work,
    open_sheet_window,
    recommended_flood_litres,
    record_survey,
    sheet_area_m2,
    survey_verdict,
    thickness_summary,
)
from rinkline.store import Record

__all__ = (
    "COMMANDS",
    "EDGE_KINDS",
    "EDGE_WORK_SPEC",
    "FLOOD_LITRES_PER_M2",
    "LOG_SPEC",
    "MAX_SHAVE_MM",
    "MAX_THICKNESS_MM",
    "MIN_GRID_POINTS",
    "MIN_THICKNESS_MM",
    "SHEET_SPEC",
    "SPECS",
    "SURVEY_SPEC",
    "THIN_ICE_MM",
    "THIN_TENTHS_MM",
    "UNEVEN_SPREAD_TENTHS_MM",
    "ice_quality",
    "log_edge_work",
    "open_sheet_window",
    "recommended_flood_litres",
    "record_survey",
    "sheet_area_m2",
    "survey_verdict",
    "thickness_summary",
)


# -- CLI layer -------------------------------------------------------
def _enrich_sheet(_ctx: commands.Context, sheet: Record) -> None:
    sheet["area_m2"] = sheet_area_m2(sheet)
    sheet["ice_quality"] = ice_quality(float(sheet["current_thickness_mm"]))


def _enrich_show(ctx: commands.Context, sheet: Record) -> None:
    _enrich_sheet(ctx, sheet)
    sheet["recommended_flood_litres"] = recommended_flood_litres(sheet)
    sheet["recent_resurfacing"] = list(
        reversed(
            ctx.store.list(
                "resurfacing_logs",
                where={"sheet_id": sheet["id"]},
                order="id",
                limit=5,
                descending=True,
            )
        )
    )


add_sheet = commands.creator("ice_sheets", ("name", "length_m", "width_m", "current_thickness_mm"))
list_sheets = commands.lister("ice_sheets", order="name", enrich=_enrich_sheet)
show_sheet = commands.shower("ice_sheets", enrich=_enrich_show)
close_sheet = commands.transitioner("ice_sheets", "closed")
reopen_sheet = commands.transitioner("ice_sheets", "active")
list_surveys = commands.lister(
    "thickness_surveys", order="surveyed_at", filters=("status",), int_filters=("sheet_id",)
)
list_edge_work = commands.lister(
    "edge_work_logs", order="worked_at", filters=("edge",), int_filters=("sheet_id",)
)


@commands.options(
    "sheet_id",
    "at",
    "thickness_before_mm",
    "thickness_after_mm",
    "water_litres",
    "blade_changed",
    "notes",
)
def resurface(ctx: commands.Context, args: commands.Args) -> Record:
    """Log a pass at explicit ``--at`` and fold it onto the sheet.

    The sheet's ``last_resurfaced_at`` is the operator's stated
    moment, never the wall clock, so a back-logged pass says when
    it actually happened.
    """
    at = commands.require(args, "at")
    parse_ts(at, "at")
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
                "last_resurfaced_at": at,
            },
        )
    return log


survey_add = commands.delegate(
    record_survey,
    "sheet_id:int",
    "surveyed_at",
    "@actor",
    "grid_points:int",
    "min_thickness_tenths_mm:int",
    "max_thickness_tenths_mm:int",
    "mean_thickness_tenths_mm:int",
)


edge_work = commands.delegate(
    log_edge_work,
    "sheet_id:int",
    "worked_at",
    "@actor",
    "edge",
    "minutes:int",
    "water_litres_tenths:int=0",
)


thickness = commands.delegate(thickness_summary)


COMMANDS = commands.registry(
    "sheets",
    ("add", "Register an ice sheet.", add_sheet),
    ("list", "List sheets with area and ice quality.", list_sheets),
    ("show", "Show one sheet and recent resurfacing.", show_sheet),
    ("resurface", "Log a resurfacing pass.", resurface),
    ("close", "Close a sheet.", close_sheet),
    ("reopen", "Reopen a closed sheet.", reopen_sheet),
    ("survey-add", "Record a thickness grid survey.", survey_add),
    ("surveys", "Thickness surveys.", list_surveys),
    ("edge-work", "Log hand edge work.", edge_work),
    ("edge-log", "Edge work log.", list_edge_work),
    ("thickness-summary", "Latest survey verdict per sheet.", thickness),
)
