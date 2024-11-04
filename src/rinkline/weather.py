"""Weather station: external conditions that drive the plant.

Rules unique to this slice:
- Readings are exact tenths: temperature, humidity, wind, and
  rain in tenths of a millimetre. A reading outside physical
  bounds for this site is refused as a sensor fault, not stored
  as weather, and a dew point above air temperature is refused
  inside the creating transaction.
- Frost risk for the car park and roof is computed from air
  temperature and dew point spread: when the spread closes under
  2.0 C at or under 1.0 C, frost is forming, and the gritting
  trigger reads this flag.
- Heat load on the refrigeration plant is estimated from wet-bulb
  approximation bands stated here, so a hot humid day's energy
  bill has an explained cause in the summary.
- Sensor calibration is annual; readings from a sensor past its
  calibration date at the explicit reading date are flagged, and
  the calibration-due list is driven by an explicit ``--at``.
- Forecasts are recorded with the exact tenths predicted for a
  named valid time, so forecast accuracy is measured against
  the nearest stored reading instead of argued from memory. A
  forecast whose valid time is not after its issue time is
  refused: hindsight is not a forecast.
- Weather alerts (frost, heat, storm, flood) carry a severity
  and an explicit window. An alert must be acknowledged by name
  before it can be closed, so a frost warning nobody saw cannot
  be quietly filed away after the car park ices.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Latest conditions and alerts are viewer-safe. Recording needs
  an operator; sensors, forecasts, alert closure, and the
  climate summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

SENSOR_KINDS = ("temperature", "humidity", "wind", "rain", "pressure", "combined")
ALERT_KINDS = ("frost", "heat", "storm", "flood", "snow")
SEVERITIES = ("watch", "warning", "severe")
CALIBRATION_DAYS = 365
FROST_SPREAD_TENTHS = 20
FROST_TEMP_TENTHS = 10
FORECAST_MATCH_MINUTES = 90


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


def forecast_error_tenths(predicted_tenths_c: int, actual_tenths_c: int) -> int:
    """Signed forecast error in tenths; positive means too warm."""
    return predicted_tenths_c - actual_tenths_c


def _validate_reading(_store: Store, values: Record) -> None:
    if int(values["dew_point_tenths_c"]) > int(values["temp_tenths_c"]):
        raise ValidationError("dew point cannot pass air temperature")
    if not 0 <= int(values["humidity_pct"]) <= 100:
        raise ValidationError("humidity_pct must be 0-100")


def _validate_forecast(_store: Store, values: Record) -> None:
    if parse_ts(str(values["valid_at"])) <= parse_ts(str(values["issued_at"])):
        raise ValidationError("forecast valid_at must be after issued_at")


def _validate_alert(_store: Store, values: Record) -> None:
    if parse_ts(str(values["ends_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("alert ends_at must be after starts_at")


SENSOR_SPEC = spec(
    "weather_sensors",
    code=text(max_length=20),
    kind=text(choices=SENSOR_KINDS),
    location=text(max_length=60),
    calibrated_at=stamp(),
    status=status("active", ("active", "fault", "removed")),
    unique=("code",),
    transitions={"active": ("fault", "removed"), "fault": ("active", "removed")},
)

READING_SPEC = spec(
    "weather_readings",
    sensor_id=ref(),
    recorded_at=stamp(),
    temp_tenths_c=count(minimum=-400, maximum=500),
    dew_point_tenths_c=count(minimum=-400, maximum=500),
    humidity_pct=count(minimum=0, maximum=100),
    wind_kmh_tenths=count(maximum=2_000, default=0),
    rain_mm_tenths=count(maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

FORECAST_SPEC = spec(
    "weather_forecasts",
    issued_at=stamp(),
    valid_at=stamp(),
    temp_tenths_c=count(minimum=-400, maximum=500),
    rain_mm_tenths=count(maximum=10_000, default=0),
    wind_kmh_tenths=count(maximum=2_000, default=0),
    source=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_forecast,
)

ALERT_SPEC = spec(
    "weather_alerts",
    kind=text(choices=ALERT_KINDS),
    severity=text(choices=SEVERITIES),
    starts_at=stamp(),
    ends_at=stamp(),
    message=text(max_length=200),
    acknowledged_by=text(max_length=60, required=False, default=""),
    status=status("active", ("active", "acknowledged", "closed")),
    transitions={"active": ("acknowledged", "closed"), "acknowledged": ("closed",)},
    validate=_validate_alert,
)

SPECS = {s.table: s for s in (SENSOR_SPEC, READING_SPEC, FORECAST_SPEC, ALERT_SPEC)}


# -- service layer ---------------------------------------------------
def record_reading(
    store: Store,
    sensor_id: int,
    recorded_at: str,
    temp_tenths_c: int,
    dew_point_tenths_c: int,
    humidity_pct: int,
    wind_kmh_tenths: int = 0,
    rain_mm_tenths: int = 0,
) -> Record:
    """Record a reading; frost, heat band, calibration computed."""
    sensor = store.get("weather_sensors", sensor_id)
    recorded = parse_ts(recorded_at, "recorded_at")
    entry = store.create(
        "weather_readings",
        {
            "sensor_id": sensor["id"],
            "recorded_at": recorded_at,
            "temp_tenths_c": temp_tenths_c,
            "dew_point_tenths_c": dew_point_tenths_c,
            "humidity_pct": humidity_pct,
            "wind_kmh_tenths": wind_kmh_tenths,
            "rain_mm_tenths": rain_mm_tenths,
        },
    )
    entry["frost_risk"] = frost_risk(temp_tenths_c, dew_point_tenths_c)
    entry["heat_load_band"] = heat_load_band(temp_tenths_c, humidity_pct)
    entry["calibration_overdue"] = (
        parse_ts(calibration_due(str(sensor["calibrated_at"]))) < recorded
    )
    return entry


def latest_conditions(store: Store) -> Record:
    """Most recent conditions with frost and heat flags."""
    row = store.latest("weather_readings", order="recorded_at")
    if row is None:
        return {"readings": 0}
    row = dict(row)
    row["frost_risk"] = frost_risk(int(row["temp_tenths_c"]), int(row["dew_point_tenths_c"]))
    row["heat_load_band"] = heat_load_band(int(row["temp_tenths_c"]), int(row["humidity_pct"]))
    return row


def calibration_overdue(store: Store, at: datetime) -> list[Record]:
    """Sensors past annual calibration at an explicit date."""
    rows: list[Record] = []
    for sensor in store.list("weather_sensors", order="code"):
        if sensor["status"] == "removed":
            continue
        due = calibration_due(str(sensor["calibrated_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": sensor["code"],
                    "kind": sensor["kind"],
                    "calibrated_at": sensor["calibrated_at"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def forecast_accuracy(store: Store, start: datetime, end: datetime) -> Record:
    """Forecast error against the nearest reading to each valid time."""
    forecasts = store.list_between(
        "weather_forecasts",
        "valid_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    errors: list[int] = []
    for forecast in forecasts:
        valid = parse_ts(str(forecast["valid_at"]))
        nearby = store.list_between(
            "weather_readings",
            "recorded_at",
            format_ts(valid - timedelta(minutes=FORECAST_MATCH_MINUTES)),
            format_ts(valid + timedelta(minutes=FORECAST_MATCH_MINUTES + 1)),
            where={"status": "recorded"},
        )
        if not nearby:
            continue
        nearest = min(
            nearby,
            key=lambda row: abs((parse_ts(str(row["recorded_at"])) - valid).total_seconds()),
        )
        errors.append(
            forecast_error_tenths(int(forecast["temp_tenths_c"]), int(nearest["temp_tenths_c"]))
        )
    return {
        "forecasts": len(forecasts),
        "matched": len(errors),
        "mean_error_tenths_c": sum(errors) // len(errors) if errors else 0,
        "worst_abs_error_tenths_c": max((abs(e) for e in errors), default=0),
        "within_2c": sum(1 for e in errors if abs(e) <= 20),
    }


def acknowledge_alert(store: Store, alert_id: int, actor_name: str, at: str) -> Record:
    """Acknowledge an alert by name at an explicit date."""
    parse_ts(at, "at")
    return store.transition(
        "weather_alerts", alert_id, "acknowledged", {"acknowledged_by": actor_name}
    )


def close_alert(store: Store, alert_id: int, at: str) -> Record:
    """Close an alert; unacknowledged severe alerts refuse."""
    parse_ts(at, "at")
    alert = store.get("weather_alerts", alert_id)
    if alert["status"] == "active" and alert["severity"] == "severe":
        raise ValidationError("a severe alert must be acknowledged before it is closed")
    return store.transition("weather_alerts", alert_id, "closed")


def climate_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Climate over a window: frost, rain, extremes, accuracy."""
    readings = store.list_between(
        "weather_readings",
        "recorded_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    alerts = store.list_between("weather_alerts", "starts_at", format_ts(start), format_ts(end))
    sensors = store.list("weather_sensors")
    temps = [int(r["temp_tenths_c"]) for r in readings]
    accuracy = forecast_accuracy(store, start, end)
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
        "sensors_by_status": commands.counts_by(sensors, "status", ("active", "fault", "removed")),
        "sensors_active": commands.count_where(sensors, "status", "active"),
        "alerts": len(alerts),
        "alerts_by_kind": commands.counts_by(alerts, "kind", ALERT_KINDS),
        "forecasts_matched": accuracy["matched"],
        "forecast_mean_error_tenths_c": accuracy["mean_error_tenths_c"],
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    sensor_kinds=SENSOR_KINDS,
    calibration_days=CALIBRATION_DAYS,
    alert_kinds=ALERT_KINDS,
    severities=SEVERITIES,
)
add_sensor = commands.creator("weather_sensors", ("code", "kind", "location", "calibrated_at"))
list_sensors = commands.lister("weather_sensors", order="code", filters=("status",))
add_forecast = commands.creator(
    "weather_forecasts",
    ("issued_at", "valid_at", "temp_tenths_c", "rain_mm_tenths", "wind_kmh_tenths", "source"),
)
add_alert = commands.creator(
    "weather_alerts", ("kind", "severity", "starts_at", "ends_at", "message")
)
list_alerts = commands.lister("weather_alerts", order="starts_at", filters=("status", "kind"))
calibrate = commands.stamp_updater("weather_sensors", "calibrated_at")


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
    commands.require_date(args, "recorded_at")
    return record_reading(
        ctx.store,
        commands.require_int(args, "sensor_id"),
        args["recorded_at"],
        commands.require_int(args, "temp_tenths_c"),
        commands.require_int(args, "dew_point_tenths_c"),
        commands.require_int(args, "humidity_pct"),
        commands.optional_int(args, "wind_kmh_tenths", 0),
        commands.optional_int(args, "rain_mm_tenths", 0),
    )


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> Record:
    """Most recent conditions with frost and heat flags."""
    return latest_conditions(ctx.store)


@commands.options("at")
def calibration_due_list(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Sensors past calibration at an explicit date (manager)."""
    return calibration_overdue(ctx.store, commands.require_date(args, "at"))


@commands.options("id", "at")
def acknowledge(ctx: commands.Context, args: commands.Args) -> Record:
    """Acknowledge a weather alert by name."""
    commands.require_date(args, "at")
    return acknowledge_alert(
        ctx.store, commands.require_int(args, "id"), ctx.actor.name, args["at"]
    )


@commands.options("id", "at")
def close(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a weather alert (manager)."""
    commands.require_date(args, "at")
    return close_alert(ctx.store, commands.require_int(args, "id"), args["at"])


@commands.options("from", "to")
def accuracy(ctx: commands.Context, args: commands.Args) -> Record:
    """Forecast accuracy over a window (manager)."""
    start, end = commands.date_window(args)
    return forecast_accuracy(ctx.store, start, end)


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Climate summary (manager)."""
    start, end = commands.date_window(args)
    return climate_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "weather",
    ("catalogue", "Sensor kinds and calibration.", catalogue),
    ("latest", "Latest conditions.", latest),
    ("sensors", "List sensors.", list_sensors),
    ("sensor-add", "Add a sensor (manager).", add_sensor),
    ("record", "Record a reading.", record),
    ("calibrate", "Calibrate a sensor (manager).", calibrate),
    ("calibration-due", "Sensors past calibration (manager).", calibration_due_list),
    ("forecast-add", "Record a forecast (manager).", add_forecast),
    ("forecast-accuracy", "Forecast accuracy (manager).", accuracy),
    ("alerts", "List weather alerts.", list_alerts),
    ("alert-add", "Raise a weather alert (manager).", add_alert),
    ("alert-ack", "Acknowledge a weather alert.", acknowledge),
    ("alert-close", "Close a weather alert (manager).", close),
    ("summary", "Climate summary (manager).", summary),
)
