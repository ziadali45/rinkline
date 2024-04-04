"""Refrigeration plant, energy readings, and alert handling.

Rules unique to this slice:
- Brine temperature is the plant's pulse: above -8 °C is a warning,
  above -5 °C is critical (the slab starts softening within hours).
  Ice surface above -2 °C is a warning, above 0 °C it is melting.
- Compressor load above 90% warns, above 98% is critical: a plant
  pinned at full load has nothing left for a warm day.
- The meter is cumulative kWh and only moves forward; a reading
  below the previous one is a swapped meter or a typo, and either
  way it is refused rather than averaged away. Energy rate between
  consecutive readings above 250 kW warns on its own.
- Readings for one sheet must arrive in time order so deltas and
  rates always mean something. Alert state is derived at record
  time and stored with its reasons, in plain words.
- An alert is handled, not just seen: an operator acknowledges a
  warning or critical reading (one open acknowledgement per
  reading, stamped with who and when), and a manager resolves it.
  The alerts list shows whether the latest bad reading is already
  acknowledged, so a known fault does not page twice.
- Energy money is exact about time: each interval's kWh is priced
  at the tariff for the hour the interval started, peak 07:00-22:00
  UTC at full rate and off-peak at half, so a night-heavy plant
  shows its saving. Forecasts extrapolate the observed kWh/day
  from first to last reading and say so; exposure integrates how
  far brine and ice sat above their warning lines, in degree-hours,
  which is the number that predicts a soft slab.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.refrigeration_energy import (
    classify,
    daily_summary,
    energy_rate_kw,
    exposure,
    forecast,
    tariff_split,
)
from rinkline.store import Field, Record, Spec, Store, ref, stamp, status, text

__all__ = [
    "ACK_SPEC",
    "COMMANDS",
    "READING_SPEC",
    "SPECS",
    "classify",
    "daily_summary",
    "energy_rate_kw",
    "exposure",
    "forecast",
    "tariff_split",
]


def _previous_reading(store: Store, sheet_id: int) -> Record | None:
    rows = store.list("energy_readings", where={"sheet_id": sheet_id}, order="recorded_at")
    return rows[-1] if rows else None


def _validate_reading(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    previous = _previous_reading(store, int(values["sheet_id"]))
    rate: float | None = None
    if previous is not None:
        if str(values["recorded_at"]) <= str(previous["recorded_at"]):
            raise ValidationError(
                f"recorded_at must be after the previous reading {previous['recorded_at']}"
            )
        if float(values["meter_kwh"]) < float(previous["meter_kwh"]):
            raise ValidationError(
                f"meter_kwh went backwards ({previous['meter_kwh']} -> {values['meter_kwh']})"
            )
        rate = energy_rate_kw(previous, values)
    level, reasons = classify(
        float(values["brine_temp_c"]),
        float(values["ice_temp_c"]),
        float(values["compressor_load_pct"]),
        rate,
    )
    values["status"] = level
    values["alert_reason"] = "; ".join(reasons)


READING_SPEC = Spec(
    table="energy_readings",
    fields=(
        ref("sheet_id"),
        stamp("recorded_at"),
        Field("brine_temp_c", "float", minimum=-30, maximum=10),
        Field("ice_temp_c", "float", minimum=-15, maximum=10),
        Field("ambient_temp_c", "float", minimum=-20, maximum=45),
        Field("compressor_load_pct", "float", minimum=0, maximum=100),
        Field("meter_kwh", "float", minimum=0),
        status("ok", ("ok", "warning", "critical")),
        text("alert_reason", 500, required=False, default=""),
    ),
    transitions={
        "ok": ("warning", "critical"),
        "warning": ("ok", "critical"),
        "critical": ("ok", "warning"),
    },
    before_create=_validate_reading,
)


def _validate_ack(store: Store, values: Record) -> None:
    reading = store.get("energy_readings", int(values["reading_id"]))
    if int(reading["sheet_id"]) != int(values["sheet_id"]):
        raise ValidationError("sheet_id does not match the reading's sheet")
    if reading["status"] == "ok":
        raise ConflictError(f"reading #{reading['id']} is ok; nothing to acknowledge")
    if parse_ts(str(values["acknowledged_at"]), "acknowledged_at") < parse_ts(
        str(reading["recorded_at"])
    ):
        raise ValidationError("acknowledged_at is before the reading was recorded")
    for other in store.list("alert_acknowledgements", where={"reading_id": reading["id"]}):
        if other["status"] in ("acknowledged", "escalated"):
            raise ConflictError(
                f"reading #{reading['id']} already acknowledged by {other['acknowledged_by']!r}"
            )


ACK_SPEC = Spec(
    table="alert_acknowledgements",
    fields=(
        ref("reading_id"),
        ref("sheet_id"),
        text("acknowledged_by"),
        stamp("acknowledged_at"),
        text("note", 300, required=False, default=""),
        status("acknowledged", ("acknowledged", "escalated", "resolved")),
        stamp("resolved_at", required=False),
    ),
    transitions={"acknowledged": ("escalated", "resolved"), "escalated": ("resolved",)},
    before_create=_validate_ack,
)

SPECS = {spec.table: spec for spec in (READING_SPEC, ACK_SPEC)}

record_reading = commands.creator(
    "energy_readings",
    (
        "sheet_id",
        "recorded_at",
        "brine_temp_c",
        "ice_temp_c",
        "ambient_temp_c",
        "compressor_load_pct",
        "meter_kwh",
    ),
)
list_readings = commands.lister(
    "energy_readings", order="recorded_at", filters=("status",), int_filters=("sheet_id",)
)
list_acks = commands.lister(
    "alert_acknowledgements",
    order="acknowledged_at",
    filters=("status",),
    int_filters=("sheet_id",),
)


def _window_rows(ctx: commands.Context, args: commands.Args) -> tuple[int, list[Record]]:
    sheet_id = commands.require_int(args, "sheet_id")
    ctx.store.get("ice_sheets", sheet_id)
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list(
            "energy_readings", where={"sheet_id": sheet_id}, order="recorded_at"
        )
        if start <= parse_ts(str(row["recorded_at"])) <= end
    ]
    return sheet_id, rows


@commands.options("sheet_id")
def alerts(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Latest reading per sheet that is not ok, worst first, ack-aware."""
    latest: dict[int, Record] = {}
    for row in ctx.store.list("energy_readings", order="recorded_at"):
        latest[int(row["sheet_id"])] = row
    rows = [row for row in latest.values() if row["status"] != "ok"]
    if "sheet_id" in args:
        rows = [row for row in rows if str(row["sheet_id"]) == args["sheet_id"]]
    open_acks = {
        int(ack["reading_id"]): ack
        for ack in ctx.store.list("alert_acknowledgements")
        if ack["status"] in ("acknowledged", "escalated")
    }
    for row in rows:
        ack = open_acks.get(int(row["id"]))
        row["acknowledged"] = ack is not None
        row["acknowledged_by"] = ack["acknowledged_by"] if ack else None
    rows.sort(key=lambda row: (0 if row["status"] == "critical" else 1, str(row["recorded_at"])))
    return rows


@commands.options("reading_id", "acknowledged_at", "note")
def acknowledge(ctx: commands.Context, args: commands.Args) -> Record:
    """Acknowledge a bad reading; who is stamped from the actor."""
    reading = ctx.store.get("energy_readings", commands.require_int(args, "reading_id"))
    return ctx.store.create(
        "alert_acknowledgements",
        {
            "reading_id": reading["id"],
            "sheet_id": reading["sheet_id"],
            "acknowledged_by": ctx.actor.name,
            "acknowledged_at": commands.require(args, "acknowledged_at"),
            "note": args.get("note", ""),
        },
    )


@commands.options("id", "resolved_at")
def resolve_alert(ctx: commands.Context, args: commands.Args) -> Record:
    ack = commands.get_guarded(
        ctx,
        "alert_acknowledgements",
        args,
        ("acknowledged", "escalated"),
        "acknowledgement #{id} is already {status}",
    )
    resolved_at = commands.require_date(args, "resolved_at")
    if resolved_at < parse_ts(str(ack["acknowledged_at"])):
        raise ValidationError("resolved_at is before the acknowledgement")
    updated = ctx.store.transition(
        "alert_acknowledgements",
        int(ack["id"]),
        "resolved",
        {"resolved_at": args["resolved_at"]},
    )
    updated["handling_minutes"] = minutes_between(
        parse_ts(str(ack["acknowledged_at"])), resolved_at
    )
    return updated


@commands.options("sheet_id", "from", "to")
def efficiency(ctx: commands.Context, args: commands.Args) -> Record:
    """Energy used between two explicit dates for one sheet."""
    sheet_id, rows = _window_rows(ctx, args)
    if len(rows) < 2:
        raise ValidationError("need at least two readings in the window")
    used_kwh = float(rows[-1]["meter_kwh"]) - float(rows[0]["meter_kwh"])
    hours = (
        minutes_between(
            parse_ts(str(rows[0]["recorded_at"])), parse_ts(str(rows[-1]["recorded_at"]))
        )
        / 60.0
    )
    loads = [float(row["compressor_load_pct"]) for row in rows]
    return {
        "sheet_id": sheet_id,
        "readings": len(rows),
        "energy_kwh": round(used_kwh, 3),
        "hours": round(hours, 3),
        "average_kw": round(used_kwh / hours, 3) if hours else 0.0,
        "average_load_pct": round(sum(loads) / len(loads), 2),
        "peak_load_pct": max(loads),
        "alert_readings": sum(1 for row in rows if row["status"] != "ok"),
    }


@commands.options("sheet_id", "from", "to", "cents_per_kwh")
def cost(ctx: commands.Context, args: commands.Args) -> Record:
    """Tariff cost of a window, peak and off-peak split by start hour."""
    sheet_id, rows = _window_rows(ctx, args)
    if len(rows) < 2:
        raise ValidationError("need at least two readings in the window")
    result = tariff_split(rows, commands.require_int(args, "cents_per_kwh"))
    result["sheet_id"] = sheet_id
    return result


@commands.options("sheet_id", "from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> list[Record]:
    sheet_id, rows = _window_rows(ctx, args)
    days = daily_summary(rows)
    for day in days:
        day["sheet_id"] = sheet_id
    return days


@commands.options("sheet_id", "from", "to")
def exposure_report(ctx: commands.Context, args: commands.Args) -> Record:
    sheet_id, rows = _window_rows(ctx, args)
    result = exposure(rows)
    result["sheet_id"] = sheet_id
    return result


@commands.options("sheet_id", "days", "cents_per_kwh")
def forecast_report(ctx: commands.Context, args: commands.Args) -> Record:
    sheet_id = commands.require_int(args, "sheet_id")
    ctx.store.get("ice_sheets", sheet_id)
    rows = ctx.store.list("energy_readings", where={"sheet_id": sheet_id}, order="recorded_at")
    result = forecast(
        rows, commands.require_int(args, "days"), commands.require_int(args, "cents_per_kwh")
    )
    result["sheet_id"] = sheet_id
    return result


COMMANDS = (
    commands.cmd("refrigeration record", "Record a plant reading; alerts derived.", record_reading),
    commands.cmd("refrigeration list", "List readings in time order.", list_readings),
    commands.cmd("refrigeration alerts", "Latest non-ok reading per sheet.", alerts),
    commands.cmd("refrigeration efficiency", "Energy use over an explicit window.", efficiency),
    commands.cmd(
        "refrigeration acknowledge", "Acknowledge a warning/critical reading.", acknowledge
    ),
    commands.cmd("refrigeration ack-list", "List alert acknowledgements.", list_acks),
    commands.cmd("refrigeration resolve-alert", "Resolve an acknowledged alert.", resolve_alert),
    commands.cmd("refrigeration cost", "Peak/off-peak energy cost of a window.", cost),
    commands.cmd("refrigeration summary", "Daily energy and alert summary.", summary),
    commands.cmd("refrigeration exposure", "Degree-hours above warning lines.", exposure_report),
    commands.cmd("refrigeration forecast", "Projected energy use and cost.", forecast_report),
)
