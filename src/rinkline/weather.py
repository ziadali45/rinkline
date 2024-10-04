"""Weather station: external conditions that drive the plant.

Rules unique to this slice:
- Readings are exact tenths: temperature, humidity, wind, and
  rain in tenths of a millimetre. A reading outside physical
  bounds for this site is refused as a sensor fault, not stored
  as weather.
- Frost risk for the car park and roof is computed from air
  temperature and dew point spread: when the spread closes under
  2.0 C at or under 1.0 C, frost is forming, and the gritting
  trigger reads this flag.
- Heat load on the refrigeration plant is estimated from wet-bulb
  approximation bands stated here, so a hot humid day's energy
  bill has an explained cause in the summary.
- Sensor calibration is annual; readings from a sensor past its
  calibration date at the explicit reading date are flagged.
- Latest conditions are viewer-safe. Recording needs an operator;
  sensors and the climate summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

SENSOR_KINDS = ("temperature", "humidity", "wind", "rain", "pressure", "combined")
CALIBRATION_DAYS = 365
FROST_SPREAD_TENTHS = 20
FROST_TEMP_TENTHS = 10


def frost_risk(temp_tenths_c: int, dew_point_tenths_c: int) -> bool:
    """Frost forming: cold air with a closing dew point spread."""
    return (
        temp_tenths_c <= FROST_TEMP_TENTHS
        and temp_tenths_c - dew_point_tenths_c <= FROST_SPREAD_TENTHS
    )


def heat_load_band(temp_tenths_c: int, humidity_pct: int) -> str:
    """Refrigeration heat-load band from temperature and humidity."""
    if not 0 <= humidity_pct <= 100:
        raise ValidationError("humidity_pct must be 0-100")
    score = temp_tenths_c + humidity_pct * 2
    if score >= 450:
        return "severe"
    if score >= 350:
        return "high"
    if score >= 250:
        return "moderate"
    return "low"


def calibration_due(calibrated_at: str) -> str:
    """Next sensor calibration due date, explicit arithmetic."""
    return format_ts(parse_ts(calibrated_at, "calibrated_at") + timedelta(days=CALIBRATION_DAYS))


def _validate_reading(_store: Store, values: Record) -> None:
    if int(values["dew_point_tenths_c"]) > int(values["temp_tenths_c"]):
        raise ValidationError("dew point cannot pass air temperature")
    if not 0 <= int(values["humidity_pct"]) <= 100:
        raise ValidationError("humidity_pct must be 0-100")


SENSOR_SPEC = Spec(
    table="weather_sensors",
    fields=(
        text("code", max_length=20),
        text("kind", choices=SENSOR_KINDS),
        text("location", max_length=60),
        stamp("calibrated_at"),
        status("active", ("active", "fault", "removed")),
    ),
    unique=("code",),
    transitions={"active": ("fault", "removed"), "fault": ("active", "removed")},
)

READING_SPEC = Spec(
    table="weather_readings",
    fields=(
        ref("sensor_id"),
        stamp("recorded_at"),
        count("temp_tenths_c", minimum=-400, maximum=500),
        count("dew_point_tenths_c", minimum=-400, maximum=500),
        count("humidity_pct", minimum=0, maximum=100),
        count("wind_kmh_tenths", maximum=2_000, default=0),
        count("rain_mm_tenths", maximum=10_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

SPECS = {s.table: s for s in (SENSOR_SPEC, READING_SPEC)}

catalogue = commands.catalogue_of(
    sensor_kinds=SENSOR_KINDS,
    calibration_days=CALIBRATION_DAYS,
)
add_sensor = commands.creator("weather_sensors", ("code", "kind", "location", "calibrated_at"))
list_sensors = commands.lister("weather_sensors", order="code", filters=("status",))


@commands.options(
    "sensor_id",
    "recorded_at",
    "temp_tenths_c",
    "dew_point_tenths_c",
    "humidity_pct",
    "wind_kmh_tenths",
    "rain_mm_tenths",
)
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a reading; frost, heat band, calibration computed."""
    sensor = ctx.store.get("weather_sensors", commands.require_int(args, "sensor_id"))
    recorded = commands.require_date(args, "recorded_at")
    temp = commands.require_int(args, "temp_tenths_c")
    dew = commands.require_int(args, "dew_point_tenths_c")
    humidity = commands.require_int(args, "humidity_pct")
    entry = ctx.store.create(
        "weather_readings",
        {
            "sensor_id": sensor["id"],
            "recorded_at": args["recorded_at"],
            "temp_tenths_c": temp,
            "dew_point_tenths_c": dew,
            "humidity_pct": humidity,
            "wind_kmh_tenths": commands.optional_int(args, "wind_kmh_tenths", 0),
            "rain_mm_tenths": commands.optional_int(args, "rain_mm_tenths", 0),
        },
    )
    entry["frost_risk"] = frost_risk(temp, dew)
    entry["heat_load_band"] = heat_load_band(temp, humidity)
    entry["calibration_overdue"] = (
        parse_ts(calibration_due(str(sensor["calibrated_at"]))) < recorded
    )
    return entry


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> Record:
    """Most recent conditions with frost and heat flags."""
    row = ctx.store.latest("weather_readings", order="recorded_at")
    if row is None:
        return {"readings": 0}
    row = dict(row)
    row["frost_risk"] = frost_risk(int(row["temp_tenths_c"]), int(row["dew_point_tenths_c"]))
    row["heat_load_band"] = heat_load_band(int(row["temp_tenths_c"]), int(row["humidity_pct"]))
    return row


@commands.options("id", "calibrated_at")
def calibrate(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a sensor calibration (manager)."""
    commands.require_date(args, "calibrated_at")
    return ctx.store.update(
        "weather_sensors",
        commands.require_int(args, "id"),
        {"calibrated_at": args["calibrated_at"]},
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Climate over a window: frost hours, rain, extremes (manager)."""
    readings = commands.window_rows(
        ctx.store, "weather_readings", "recorded_at", args, status="recorded"
    )
    sensors = ctx.store.list("weather_sensors")
    temps = [int(r["temp_tenths_c"]) for r in readings]
    return {
        "readings": len(readings),
        "min_temp_tenths_c": min(temps, default=0),
        "max_temp_tenths_c": max(temps, default=0),
        "frost_readings": sum(
            1 for r in readings if frost_risk(int(r["temp_tenths_c"]), int(r["dew_point_tenths_c"]))
        ),
        "severe_heat_readings": sum(
            1
            for r in readings
            if heat_load_band(int(r["temp_tenths_c"]), int(r["humidity_pct"])) == "severe"
        ),
        "rain_mm_tenths": commands.total_cents(readings, "rain_mm_tenths"),
        "sensors_active": commands.count_where(sensors, "status", "active"),
    }


COMMANDS = (
    commands.cmd("weather catalogue", "Sensor kinds and calibration.", catalogue),
    commands.cmd("weather latest", "Latest conditions.", latest),
    commands.cmd("weather sensors", "List sensors.", list_sensors),
    commands.cmd("weather sensor-add", "Add a sensor (manager).", add_sensor),
    commands.cmd("weather record", "Record a reading.", record),
    commands.cmd("weather calibrate", "Calibrate a sensor (manager).", calibrate),
    commands.cmd("weather summary", "Climate summary (manager).", summary),
)
