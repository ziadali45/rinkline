"""Refrigeration plant and energy readings.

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
"""

from __future__ import annotations

from rinkline.commands import Args, Command, Context, creator, lister, require
from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Field, Record, Spec, Store, ref, stamp, status, text

BRINE_WARN_C = -8.0
BRINE_CRITICAL_C = -5.0
ICE_WARN_C = -2.0
ICE_CRITICAL_C = 0.0
LOAD_WARN_PCT = 90.0
LOAD_CRITICAL_PCT = 98.0
RATE_WARN_KW = 250.0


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
    status_field="status",
    transitions={
        "ok": ("warning", "critical"),
        "warning": ("ok", "critical"),
        "critical": ("ok", "warning"),
    },
    before_create=_validate_reading,
)

SPECS = {READING_SPEC.table: READING_SPEC}

record_reading = creator(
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
list_readings = lister(
    "energy_readings", order="recorded_at", filters=("status",), int_filters=("sheet_id",)
)


def alerts(ctx: Context, args: Args) -> list[Record]:
    """Latest reading per sheet that is not ok, worst first."""
    latest: dict[int, Record] = {}
    for row in ctx.store.list("energy_readings", order="recorded_at"):
        latest[int(row["sheet_id"])] = row
    rows = [row for row in latest.values() if row["status"] != "ok"]
    if "sheet_id" in args:
        rows = [row for row in rows if str(row["sheet_id"]) == args["sheet_id"]]
    rows.sort(key=lambda row: (0 if row["status"] == "critical" else 1, str(row["recorded_at"])))
    return rows


def efficiency(ctx: Context, args: Args) -> Record:
    """Energy used between two explicit dates for one sheet."""
    sheet_id = int(require(args, "sheet_id"))
    ctx.store.get("ice_sheets", sheet_id)
    start, end = parse_ts(require(args, "from"), "from"), parse_ts(require(args, "to"), "to")
    if end <= start:
        raise ValidationError("--to must be after --from")
    rows = [
        row
        for row in ctx.store.list(
            "energy_readings", where={"sheet_id": sheet_id}, order="recorded_at"
        )
        if start <= parse_ts(str(row["recorded_at"])) <= end
    ]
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


COMMANDS = (
    Command(
        "refrigeration record",
        "Record a plant reading; alerts derived.",
        record_reading,
        (
            "sheet_id",
            "recorded_at",
            "brine_temp_c",
            "ice_temp_c",
            "ambient_temp_c",
            "compressor_load_pct",
            "meter_kwh",
        ),
    ),
    Command(
        "refrigeration list", "List readings in time order.", list_readings, ("sheet_id", "status")
    ),
    Command("refrigeration alerts", "Latest non-ok reading per sheet.", alerts, ("sheet_id",)),
    Command(
        "refrigeration efficiency",
        "Energy use over an explicit window.",
        efficiency,
        ("sheet_id", "from", "to"),
    ),
)
