"""Service layer for weather: specs, pure rules, and domain logic.

Split from ``weather`` so the declarative and transactional
half reads separately from the CLI wiring; ``weather``
re-exports these names for existing callers.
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
    w = store.window(start, end)
    readings = w.rows("weather_readings", "recorded_at", status="recorded")
    alerts = w.rows("weather_alerts", "starts_at")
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
