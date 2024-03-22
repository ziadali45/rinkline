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

from collections.abc import Iterator
from datetime import datetime
from itertools import pairwise

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, ref, stamp, status, text

BRINE_WARN_C = -8.0
BRINE_CRITICAL_C = -5.0
ICE_WARN_C = -2.0
ICE_CRITICAL_C = 0.0
LOAD_WARN_PCT = 90.0
LOAD_CRITICAL_PCT = 98.0
RATE_WARN_KW = 250.0
PEAK_START_HOUR = 7
PEAK_END_HOUR = 22
OFFPEAK_FRACTION = 0.5
MAX_FORECAST_DAYS = 90


def classify(
    brine_temp_c: float, ice_temp_c: float, load_pct: float, rate_kw: float | None
) -> tuple[str, list[str]]:
    """Alert state and reasons for one reading; critical beats warning."""
    reasons: list[str] = []
    level = "ok"
    checks = (
        (
            brine_temp_c > BRINE_CRITICAL_C,
            "critical",
            f"brine {brine_temp_c:g} C above {BRINE_CRITICAL_C:g} C",
        ),
        (
            brine_temp_c > BRINE_WARN_C,
            "warning",
            f"brine {brine_temp_c:g} C above {BRINE_WARN_C:g} C",
        ),
        (ice_temp_c > ICE_CRITICAL_C, "critical", f"ice {ice_temp_c:g} C is melting"),
        (ice_temp_c > ICE_WARN_C, "warning", f"ice {ice_temp_c:g} C above {ICE_WARN_C:g} C"),
        (load_pct > LOAD_CRITICAL_PCT, "critical", f"load {load_pct:g}% near maximum"),
        (load_pct > LOAD_WARN_PCT, "warning", f"load {load_pct:g}% above {LOAD_WARN_PCT:g}%"),
        (
            rate_kw is not None and rate_kw > RATE_WARN_KW,
            "warning",
            f"energy rate {rate_kw:g} kW above {RATE_WARN_KW:g} kW" if rate_kw else "",
        ),
    )
    for tripped, severity, reason in checks:
        if not tripped:
            continue
        reasons.append(reason)
        if severity == "critical":
            level = "critical"
        elif level == "ok":
            level = "warning"
    return level, reasons


def energy_rate_kw(previous: Record, current: Record) -> float:
    hours = (
        minutes_between(
            parse_ts(str(previous["recorded_at"])), parse_ts(str(current["recorded_at"]))
        )
        / 60.0
    )
    if hours <= 0:
        raise ValidationError("readings must be in time order")
    return (float(current["meter_kwh"]) - float(previous["meter_kwh"])) / hours


def intervals(rows: list[Record]) -> Iterator[tuple[Record, Record, float, float]]:
    """Consecutive (previous, current, hours, kwh) spans, in order."""
    ordered = sorted(rows, key=lambda row: str(row["recorded_at"]))
    for previous, current in pairwise(ordered):
        hours = (
            minutes_between(
                parse_ts(str(previous["recorded_at"])), parse_ts(str(current["recorded_at"]))
            )
            / 60.0
        )
        yield previous, current, hours, float(current["meter_kwh"]) - float(previous["meter_kwh"])


def is_peak(moment: datetime) -> bool:
    return PEAK_START_HOUR <= moment.hour < PEAK_END_HOUR


def tariff_split(rows: list[Record], cents_per_kwh: int) -> Record:
    """Peak/off-peak kWh and cost; interval priced by its start hour."""
    if cents_per_kwh < 1:
        raise ValidationError("cents_per_kwh must be at least 1")
    peak_kwh = 0.0
    offpeak_kwh = 0.0
    for previous, _current, _hours, kwh in intervals(rows):
        if is_peak(parse_ts(str(previous["recorded_at"]))):
            peak_kwh += kwh
        else:
            offpeak_kwh += kwh
    cost = peak_kwh * cents_per_kwh + offpeak_kwh * cents_per_kwh * OFFPEAK_FRACTION
    return {
        "peak_kwh": round(peak_kwh, 3),
        "offpeak_kwh": round(offpeak_kwh, 3),
        "total_kwh": round(peak_kwh + offpeak_kwh, 3),
        "cents_per_kwh": cents_per_kwh,
        "cost_cents": round(cost),
    }


def daily_summary(rows: list[Record]) -> list[Record]:
    """Per-UTC-day energy, worst brine, and alert count."""
    days: dict[str, Record] = {}
    for row in sorted(rows, key=lambda r: str(r["recorded_at"])):
        day = str(row["recorded_at"])[:10]
        bucket = days.setdefault(
            day,
            {
                "date": day,
                "readings": 0,
                "energy_kwh": 0.0,
                "max_brine_temp_c": float(row["brine_temp_c"]),
                "alert_readings": 0,
            },
        )
        bucket["readings"] += 1
        bucket["max_brine_temp_c"] = max(
            float(bucket["max_brine_temp_c"]), float(row["brine_temp_c"])
        )
        if row["status"] != "ok":
            bucket["alert_readings"] += 1
    for _previous, current, _hours, kwh in intervals(rows):
        day = str(current["recorded_at"])[:10]
        if day in days:
            days[day]["energy_kwh"] = round(float(days[day]["energy_kwh"]) + kwh, 3)
    return [days[day] for day in sorted(days)]


def exposure(rows: list[Record]) -> Record:
    """Degree-hours above warning lines, trapezoid over each interval."""
    brine_degree_hours = 0.0
    ice_degree_hours = 0.0
    alert_hours = 0.0
    for previous, current, hours, _kwh in intervals(rows):
        brine_excess = (
            max(0.0, float(previous["brine_temp_c"]) - BRINE_WARN_C)
            + max(0.0, float(current["brine_temp_c"]) - BRINE_WARN_C)
        ) / 2
        ice_excess = (
            max(0.0, float(previous["ice_temp_c"]) - ICE_WARN_C)
            + max(0.0, float(current["ice_temp_c"]) - ICE_WARN_C)
        ) / 2
        brine_degree_hours += brine_excess * hours
        ice_degree_hours += ice_excess * hours
        if previous["status"] != "ok":
            alert_hours += hours
    return {
        "readings": len(rows),
        "brine_degree_hours": round(brine_degree_hours, 3),
        "ice_degree_hours": round(ice_degree_hours, 3),
        "alert_hours": round(alert_hours, 3),
    }


def forecast(rows: list[Record], days: int, cents_per_kwh: int) -> Record:
    """Linear kWh/day extrapolation from first to last reading."""
    if not 1 <= days <= MAX_FORECAST_DAYS:
        raise ValidationError(f"days must be 1-{MAX_FORECAST_DAYS}: {days}")
    if len(rows) < 2:
        raise ValidationError("need at least two readings to forecast")
    ordered = sorted(rows, key=lambda row: str(row["recorded_at"]))
    span_hours = (
        minutes_between(
            parse_ts(str(ordered[0]["recorded_at"])), parse_ts(str(ordered[-1]["recorded_at"]))
        )
        / 60.0
    )
    if span_hours < 1:
        raise ValidationError("readings span under an hour; forecast would be noise")
    used = float(ordered[-1]["meter_kwh"]) - float(ordered[0]["meter_kwh"])
    per_day = used / (span_hours / 24.0)
    projected = per_day * days
    return {
        "days": days,
        "observed_kwh_per_day": round(per_day, 3),
        "projected_kwh": round(projected, 3),
        "projected_meter_kwh": round(float(ordered[-1]["meter_kwh"]) + projected, 3),
        "projected_cost_cents": round(projected * cents_per_kwh),
        "basis_readings": len(ordered),
    }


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
