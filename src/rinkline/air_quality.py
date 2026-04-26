"""Rink air quality: resurfacer emissions and ventilation discipline.

Ice resurfacers burn fuel indoors, so carbon monoxide and nitrogen
dioxide over the sheet are measured, not assumed away.

Rules unique to this slice:
- Each gas classifies against fixed lines. CO: under 10 ppm ok,
  10-29 warning, 30+ alarm. NO2: under 0.5 ppm ok, 0.5-0.99
  warning, 1.0+ alarm. CO2 is a ventilation proxy: under 1000 ppm
  fresh, 1000-1499 stuffy, 1500+ poor. The reading's level is the
  worst of the three, derived on the record, never typed.
- A warning-or-worse reading recorded with ventilation off opens
  as ``alert``; with ventilation running it is ``recorded`` but
  still counts in exposure. Clearing an alert needs a manager.
- Exposure over a window is time-weighted: each reading covers
  the interval until the next reading on the same sheet, capped
  at 60 minutes so a lone reading cannot claim a whole day. The
  report gives minutes at warning-or-worse per gas and the
  time-weighted average CO, with the arithmetic stated.
- Safety data is not sensitive: reads are viewer-safe, recording
  needs an operator, clearing needs a manager.
"""

from __future__ import annotations

from datetime import timedelta
from itertools import pairwise

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Field, Record, Spec, Store, count, flag, ref, stamp, status, text
from rinkline.store_spec import specs_of

CO_WARNING_PPM = 10.0
CO_ALARM_PPM = 30.0
NO2_WARNING_PPM = 0.5
NO2_ALARM_PPM = 1.0
CO2_STUFFY_PPM = 1_000
CO2_POOR_PPM = 1_500
MAX_COVER_MINUTES = 60.0
LEVEL_RANK = {"ok": 0, "warning": 1, "alarm": 2}


def _band(value: float, warning: float, alarm: float) -> str:
    if value >= alarm:
        return "alarm"
    if value >= warning:
        return "warning"
    return "ok"


def classify(co_ppm: float, no2_ppm: float, co2_ppm: int) -> Record:
    """Per-gas bands and the worst-of-three level for one reading."""
    if co_ppm < 0 or no2_ppm < 0 or co2_ppm < 0:
        raise ValidationError("gas readings must be >= 0")
    co_band = _band(co_ppm, CO_WARNING_PPM, CO_ALARM_PPM)
    no2_band = _band(no2_ppm, NO2_WARNING_PPM, NO2_ALARM_PPM)
    if co2_ppm >= CO2_POOR_PPM:
        co2_band = "alarm"
    elif co2_ppm >= CO2_STUFFY_PPM:
        co2_band = "warning"
    else:
        co2_band = "ok"
    level = max((co_band, no2_band, co2_band), key=lambda band: LEVEL_RANK[band])
    return {"co_band": co_band, "no2_band": no2_band, "co2_band": co2_band, "level": level}


def _validate_reading(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))
    bands = classify(float(values["co_ppm"]), float(values["no2_ppm"]), int(values["co2_ppm"]))
    values["level"] = bands["level"]
    if (
        values["status"] == "recorded"
        and bands["level"] != "ok"
        and not int(values["ventilation_on"])
    ):
        values["status"] = "alert"


READING_SPEC = Spec(
    table="air_readings",
    fields=(
        ref("sheet_id"),
        stamp("measured_at"),
        Field("co_ppm", "float", minimum=0, maximum=500),
        Field("no2_ppm", "float", minimum=0, maximum=50),
        count("co2_ppm", maximum=10_000),
        flag("ventilation_on"),
        text("level", choices=("ok", "warning", "alarm"), default="ok"),
        status("recorded", ("recorded", "alert", "cleared")),
    ),
    transitions={"alert": ("cleared",), "recorded": ("cleared",)},
    before_create=_validate_reading,
)

SPECS = specs_of(READING_SPEC)

list_readings = commands.lister(
    "air_readings", order="measured_at", filters=("level", "status"), int_filters=("sheet_id",)
)


@commands.options("sheet_id", "measured_at", "co_ppm", "no2_ppm", "co2_ppm", "ventilation_on")
def record_reading(ctx: commands.Context, args: commands.Args) -> Record:
    entry = ctx.store.create(
        "air_readings",
        {
            "sheet_id": commands.require_int(args, "sheet_id"),
            "measured_at": commands.require(args, "measured_at"),
            "co_ppm": commands.require_float(args, "co_ppm"),
            "no2_ppm": commands.require_float(args, "no2_ppm"),
            "co2_ppm": commands.require_int(args, "co2_ppm"),
            "ventilation_on": args.get("ventilation_on", "false"),
        },
    )
    entry.update(classify(float(entry["co_ppm"]), float(entry["no2_ppm"]), int(entry["co2_ppm"])))
    return entry


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest reading per sheet, oldest sheet first.

    The winner per sheet is picked in SQL (``latest_by`` ranks by
    measured_at, id breaking ties); only one row per sheet leaves
    the database instead of the whole reading history.
    """
    by_sheet = ctx.store.latest_by("air_readings", "sheet_id", "measured_at")
    return [by_sheet[sheet_id] for sheet_id in sorted(by_sheet, key=int)]


@commands.options()
def alerts(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Uncleared alert readings, oldest first."""
    return ctx.store.list("air_readings", where={"status": "alert"}, order="measured_at")


@commands.options("id", "at")
def clear_alert(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "air_readings", args, ("alert", "recorded"), "reading #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["measured_at"])):
        raise ValidationError("clear date is before the reading")
    return ctx.store.transition("air_readings", int(entry["id"]), "cleared")


def exposure_minutes(rows: list[Record]) -> Record:
    """Time-weighted exposure from one sheet's ordered readings.

    Each reading covers until the next, capped at 60 minutes; the
    last reading covers nothing. Minutes at warning-or-worse are
    reported per gas beside the time-weighted average CO.
    """
    ordered = sorted(rows, key=lambda row: str(row["measured_at"]))
    covered = 0.0
    co_weighted = 0.0
    warning_minutes = {"co": 0.0, "no2": 0.0, "co2": 0.0}
    alarm_minutes = 0.0
    for current, following in pairwise(ordered):
        span = minutes_between(
            parse_ts(str(current["measured_at"])), parse_ts(str(following["measured_at"]))
        )
        span = min(max(span, 0.0), MAX_COVER_MINUTES)
        bands = classify(
            float(current["co_ppm"]), float(current["no2_ppm"]), int(current["co2_ppm"])
        )
        covered += span
        co_weighted += float(current["co_ppm"]) * span
        for gas, band_key in (("co", "co_band"), ("no2", "no2_band"), ("co2", "co2_band")):
            if bands[band_key] != "ok":
                warning_minutes[gas] += span
        if bands["level"] == "alarm":
            alarm_minutes += span
    return {
        "readings": len(ordered),
        "covered_minutes": round(covered, 1),
        "co_twa_ppm": round(co_weighted / covered, 2) if covered else None,
        "warning_minutes": {gas: round(value, 1) for gas, value in warning_minutes.items()},
        "alarm_minutes": round(alarm_minutes, 1),
    }


@commands.options("sheet_id", "from", "to")
def exposure(ctx: commands.Context, args: commands.Args) -> Record:
    sheet = ctx.store.get("ice_sheets", commands.require_int(args, "sheet_id"))
    start, end = commands.date_window(args)
    # Half-open [from, to) window and sheet filter are bound SQL
    # parameters; only the window's readings leave the database.
    # Stored stamps are whole seconds; ceil fractional bounds so
    # the SQL window matches the parsed comparison exactly.
    start = start.replace(microsecond=0) + timedelta(seconds=1) if start.microsecond else start
    end = end.replace(microsecond=0) + timedelta(seconds=1) if end.microsecond else end
    rows = ctx.store.between(
        "air_readings", "measured_at", start, end, where={"sheet_id": sheet["id"]}
    )
    report = exposure_minutes(rows)
    report["sheet_id"] = sheet["id"]
    report["peak_co_ppm"] = max((float(row["co_ppm"]) for row in rows), default=None)
    report["peak_no2_ppm"] = max((float(row["no2_ppm"]) for row in rows), default=None)
    report["peak_co2_ppm"] = max((int(row["co2_ppm"]) for row in rows), default=None)
    return report


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Levels across all sheets over an explicit window.

    Counts and grouping run in SQL over the bound window; no
    reading row leaves the database for a summary figure.
    """
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    readings = window.count("air_readings", "measured_at")
    grouped = ctx.store.group_counts("air_readings", "level", window=("measured_at", start, end))
    by_level = {level: n for level, n in grouped.items() if n}
    ventilation_off = window.count("air_readings", "measured_at", ventilation_on=0)
    return {
        "readings": readings,
        "by_level": by_level,
        "alerts_open": window.count("air_readings", "measured_at", status="alert"),
        "ventilation_off_share": (round(ventilation_off / readings, 4) if readings else None),
    }


COMMANDS = (
    commands.cmd("air record", "Record an air reading; level derived.", record_reading),
    commands.cmd("air list", "List air readings.", list_readings),
    commands.cmd("air latest", "Latest reading per sheet.", latest),
    commands.cmd("air alerts", "Uncleared alert readings.", alerts),
    commands.cmd("air clear", "Clear an alert reading (manager).", clear_alert),
    commands.cmd("air exposure", "Time-weighted exposure for a sheet.", exposure),
    commands.cmd("air summary", "Levels over a window.", summary),
)
