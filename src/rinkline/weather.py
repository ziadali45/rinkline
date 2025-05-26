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

from rinkline import commands
from rinkline.store import Record
from rinkline.weather_services import (
    ALERT_KINDS,
    ALERT_SPEC,
    CALIBRATION_DAYS,
    FORECAST_MATCH_MINUTES,
    FORECAST_SPEC,
    FROST_SPREAD_TENTHS,
    FROST_TEMP_TENTHS,
    READING_SPEC,
    SENSOR_KINDS,
    SENSOR_SPEC,
    SEVERITIES,
    SPECS,
    acknowledge_alert,
    calibration_due,
    calibration_overdue,
    climate_summary,
    close_alert,
    forecast_accuracy,
    forecast_error_tenths,
    frost_risk,
    heat_load_band,
    latest_conditions,
    record_reading,
)

__all__ = (
    "ALERT_KINDS",
    "ALERT_SPEC",
    "CALIBRATION_DAYS",
    "COMMANDS",
    "FORECAST_MATCH_MINUTES",
    "FORECAST_SPEC",
    "FROST_SPREAD_TENTHS",
    "FROST_TEMP_TENTHS",
    "READING_SPEC",
    "SENSOR_KINDS",
    "SENSOR_SPEC",
    "SEVERITIES",
    "SPECS",
    "acknowledge_alert",
    "calibration_due",
    "calibration_overdue",
    "climate_summary",
    "close_alert",
    "forecast_accuracy",
    "forecast_error_tenths",
    "frost_risk",
    "heat_load_band",
    "latest_conditions",
    "record_reading",
)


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
