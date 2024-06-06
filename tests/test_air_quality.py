"""Air quality: gas bands, ventilation alerts, weighted exposure."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import air_quality
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def record(
    ctx: Ctx,
    sheet: Record,
    at: str,
    co: str = "5",
    no2: str = "0.2",
    co2: str = "700",
    ventilation: str = "true",
) -> Record:
    return air_quality.record_reading(
        ctx("operator"),
        {
            "sheet_id": str(sheet["id"]),
            "measured_at": at,
            "co_ppm": co,
            "no2_ppm": no2,
            "co2_ppm": co2,
            "ventilation_on": ventilation,
        },
    )


def test_gas_bands_and_worst_level() -> None:
    assert air_quality.classify(5, 0.2, 700)["level"] == "ok"
    assert air_quality.classify(10, 0.2, 700)["co_band"] == "warning"
    assert air_quality.classify(30, 0.2, 700)["level"] == "alarm"
    assert air_quality.classify(5, 0.5, 700)["no2_band"] == "warning"
    assert air_quality.classify(5, 1.0, 700)["level"] == "alarm"
    assert air_quality.classify(5, 0.2, 1_000)["co2_band"] == "warning"
    assert air_quality.classify(5, 0.2, 1_500)["level"] == "alarm"
    with pytest.raises(ValidationError, match="must be >= 0"):
        air_quality.classify(-1, 0.2, 700)


def test_alert_only_when_ventilation_off(ctx_factory: Ctx, sheet: Record) -> None:
    vented = record(ctx_factory, sheet, "2027-01-10T08:00:00Z", co="20")
    assert vented["level"] == "warning"
    assert vented["status"] == "recorded"
    unvented = record(ctx_factory, sheet, "2027-01-10T09:00:00Z", co="20", ventilation="false")
    assert unvented["status"] == "alert"
    alerts = air_quality.alerts(ctx_factory("viewer"), {})
    assert [row["id"] for row in alerts] == [unvented["id"]]
    cleared = air_quality.clear_alert(
        ctx_factory("manager"), {"id": str(unvented["id"]), "at": "2027-01-10T12:00:00Z"}
    )
    assert cleared["status"] == "cleared"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "air clear")


def test_exposure_time_weighted_with_cap(ctx_factory: Ctx, sheet: Record) -> None:
    record(ctx_factory, sheet, "2027-01-10T08:00:00Z", co="20")
    record(ctx_factory, sheet, "2027-01-10T08:30:00Z", co="40", co2="1600")
    record(ctx_factory, sheet, "2027-01-10T10:30:00Z", co="5")
    report = air_quality.exposure(
        ctx_factory("viewer"),
        {
            "sheet_id": str(sheet["id"]),
            "from": "2027-01-10T00:00:00Z",
            "to": "2027-01-11T00:00:00Z",
        },
    )
    # 30 min at warning CO, then 60 capped minutes at alarm CO/CO2.
    assert report["covered_minutes"] == 90.0
    assert report["warning_minutes"]["co"] == 90.0
    assert report["warning_minutes"]["co2"] == 60.0
    assert report["alarm_minutes"] == 60.0
    assert report["co_twa_ppm"] == round((20 * 30 + 40 * 60) / 90, 2)
    assert report["peak_co_ppm"] == 40.0


def test_latest_and_summary(ctx_factory: Ctx, sheet: Record) -> None:
    record(ctx_factory, sheet, "2027-01-10T08:00:00Z")
    record(ctx_factory, sheet, "2027-01-10T09:00:00Z", co="35", ventilation="false")
    latest = air_quality.latest(ctx_factory("viewer"), {})
    assert len(latest) == 1
    assert latest[0]["level"] == "alarm"
    summary = air_quality.summary(
        ctx_factory("viewer"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["readings"] == 2
    assert summary["by_level"] == {"ok": 1, "alarm": 1}
    assert summary["alerts_open"] == 1
    assert summary["ventilation_off_share"] == 0.5
