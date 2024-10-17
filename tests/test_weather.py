"""Weather: frost risk, heat bands, calibration flags."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import weather
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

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


def test_frost_and_heat_bands() -> None:
    assert weather.frost_risk(5, -10) is True
    assert weather.frost_risk(5, -20) is False
    assert weather.frost_risk(50, 45) is False
    assert weather.heat_load_band(300, 80) == "severe"
    assert weather.heat_load_band(200, 50) == "moderate"
    assert weather.heat_load_band(100, 50) == "low"
    assert weather.calibration_due("2026-01-01T00:00:00Z") == "2027-01-01T00:00:00Z"


def test_reading_flags_and_latest(ctx_factory: Ctx) -> None:
    row = sensor(ctx_factory)
    entry = weather.record(
        ctx_factory("operator"),
        {
            "sensor_id": str(row["id"]),
            "recorded_at": "2027-02-01T06:00:00Z",
            "temp_tenths_c": "0",
            "dew_point_tenths_c": "-5",
            "humidity_pct": "92",
            "rain_mm_tenths": "0",
        },
    )
    assert entry["frost_risk"] is True
    assert entry["calibration_overdue"] is True
    latest = weather.latest(ctx_factory("viewer"), {})
    assert latest["frost_risk"] is True
    with pytest.raises(ValidationError, match="dew point"):
        weather.record(
            ctx_factory("operator"),
            {
                "sensor_id": str(row["id"]),
                "recorded_at": "2027-02-01T07:00:00Z",
                "temp_tenths_c": "100",
                "dew_point_tenths_c": "110",
                "humidity_pct": "90",
            },
        )


def test_calibrate_and_permissions(ctx_factory: Ctx) -> None:
    row = sensor(ctx_factory)
    done = weather.calibrate(
        ctx_factory("manager"), {"id": str(row["id"]), "calibrated_at": "2027-02-02T09:00:00Z"}
    )
    assert done["calibrated_at"] == "2027-02-02T09:00:00Z"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "weather record")
