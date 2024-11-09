"""Weather: frost risk, heat bands, forecasts, alerts, calibration.

Tenths are asserted exactly and every date is explicit, so the
frost flag the gritting trigger reads is pinned at its boundary.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import weather
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def sensor(ctx: Ctx) -> Record:
    return weather.add_sensor(
        ctx("manager"),
        {
            "code": "WX-1",
            "kind": "combined",
            "location": "roof",
            "calibrated_at": "2026-01-01T00:00:00Z",
        },
    )


def reading(ctx: Ctx, sensor_id: int, **over: str) -> Record:
    values = {
        "sensor_id": str(sensor_id),
        "recorded_at": "2027-02-01T06:00:00Z",
        "temp_tenths_c": "0",
        "dew_point_tenths_c": "-5",
        "humidity_pct": "92",
        "rain_mm_tenths": "0",
    }
    values.update(over)
    return weather.record(ctx("operator"), values)


def test_frost_and_heat_bands_at_boundaries() -> None:
    assert weather.frost_risk(10, -10) is True
    assert weather.frost_risk(11, -10) is False
    assert weather.frost_risk(5, -16) is False
    assert weather.frost_risk(50, 45) is False
    assert weather.heat_load_band(300, 80) == "severe"
    assert weather.heat_load_band(250, 50) == "high"
    assert weather.heat_load_band(200, 50) == "moderate"
    assert weather.heat_load_band(100, 50) == "low"
    assert weather.calibration_due("2026-01-01T00:00:00Z") == "2027-01-01T00:00:00Z"
    assert weather.forecast_error_tenths(120, 95) == 25
    assert weather.forecast_error_tenths(80, 95) == -15


def test_reading_flags_and_latest(ctx_factory: Ctx) -> None:
    row = sensor(ctx_factory)
    entry = reading(ctx_factory, int(row["id"]))
    assert entry["frost_risk"] is True
    assert entry["calibration_overdue"] is True
    latest = weather.latest(ctx_factory("viewer"), {})
    assert latest["frost_risk"] is True
    assert latest["temp_tenths_c"] == 0
    with pytest.raises(ValidationError, match="dew point"):
        reading(
            ctx_factory,
            int(row["id"]),
            recorded_at="2027-02-01T07:00:00Z",
            temp_tenths_c="100",
            dew_point_tenths_c="110",
            humidity_pct="90",
        )


def test_calibrate_and_calibration_due_list(ctx_factory: Ctx, store: Store) -> None:
    row = sensor(ctx_factory)
    overdue = weather.calibration_overdue(store, datetime(2027, 2, 1, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["code"] == "WX-1"
    assert overdue[0]["days_overdue"] == 31
    done = weather.calibrate(
        ctx_factory("manager"), {"id": str(row["id"]), "calibrated_at": "2027-02-02T09:00:00Z"}
    )
    assert done["calibrated_at"] == "2027-02-02T09:00:00Z"
    assert weather.calibration_overdue(store, datetime(2027, 2, 3, tzinfo=UTC)) == []


def test_forecast_accuracy_against_nearest_reading(ctx_factory: Ctx, store: Store) -> None:
    row = sensor(ctx_factory)
    reading(ctx_factory, int(row["id"]), temp_tenths_c="20", dew_point_tenths_c="0")
    weather.add_forecast(
        ctx_factory("manager"),
        {
            "issued_at": "2027-01-31T18:00:00Z",
            "valid_at": "2027-02-01T06:00:00Z",
            "temp_tenths_c": "45",
            "source": "met office feed",
        },
    )
    with pytest.raises(ValidationError, match="valid_at must be after"):
        weather.add_forecast(
            ctx_factory("manager"),
            {
                "issued_at": "2027-02-01T18:00:00Z",
                "valid_at": "2027-02-01T06:00:00Z",
                "temp_tenths_c": "45",
                "source": "hindsight",
            },
        )
    report = weather.forecast_accuracy(
        store, datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["forecasts"] == 1
    assert report["matched"] == 1
    assert report["mean_error_tenths_c"] == 25
    assert report["worst_abs_error_tenths_c"] == 25
    assert report["within_2c"] == 0


def test_severe_alert_must_be_acknowledged_before_close(ctx_factory: Ctx) -> None:
    alert = weather.add_alert(
        ctx_factory("manager"),
        {
            "kind": "frost",
            "severity": "severe",
            "starts_at": "2027-02-01T22:00:00Z",
            "ends_at": "2027-02-02T08:00:00Z",
            "message": "ice on car park approaches",
        },
    )
    with pytest.raises(ValidationError, match="acknowledged before"):
        weather.close(
            ctx_factory("manager"), {"id": str(alert["id"]), "at": "2027-02-02T09:00:00Z"}
        )
    acked = weather.acknowledge(
        ctx_factory("operator"), {"id": str(alert["id"]), "at": "2027-02-01T22:30:00Z"}
    )
    assert acked["status"] == "acknowledged"
    assert acked["acknowledged_by"] == "operator-one"
    closed = weather.close(
        ctx_factory("manager"), {"id": str(alert["id"]), "at": "2027-02-02T09:00:00Z"}
    )
    assert closed["status"] == "closed"


def test_climate_summary_counts_frost_and_alerts(ctx_factory: Ctx, store: Store) -> None:
    row = sensor(ctx_factory)
    reading(ctx_factory, int(row["id"]))
    reading(
        ctx_factory,
        int(row["id"]),
        recorded_at="2027-02-01T14:00:00Z",
        temp_tenths_c="300",
        dew_point_tenths_c="200",
        humidity_pct="80",
        rain_mm_tenths="25",
    )
    report = weather.climate_summary(
        store, datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["readings"] == 2
    assert report["frost_readings"] == 1
    assert report["severe_heat_readings"] == 1
    assert report["rain_mm_tenths"] == 25
    assert report["min_temp_tenths_c"] == 0
    assert report["max_temp_tenths_c"] == 300


def test_sensitive_weather_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("weather summary", "weather forecast-add", "weather alert-close"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "weather alerts")
    require_permission(ctx_factory("operator").actor, "weather alert-ack")
