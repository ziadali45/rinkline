"""Dehumidification: dew point, bands, regeneration efficiency."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import dehumidification
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def unit(ctx: Ctx, sheet: Record) -> Record:
    return dehumidification.add_unit(
        ctx("manager"),
        {
            "code": "DH-1",
            "sheet_id": str(sheet["id"]),
            "capacity_litres_per_day": "800",
            "desiccant": "silica_gel",
        },
    )


def record(ctx: Ctx, entry: Record, at: str, rh: str) -> Record:
    return dehumidification.record(
        ctx("operator"),
        {"unit_id": str(entry["id"]), "recorded_at": at, "temp_tenths_c": "80", "rh_pct": rh},
    )


def test_dew_point_and_bands() -> None:
    # Saturated air: dew point equals temperature.
    assert dehumidification.dew_point_tenths_c(80, 100) == 80
    # 20.0 C at 50 percent is the textbook 9.3 C dew point.
    assert dehumidification.dew_point_tenths_c(200, 50) == 93
    assert dehumidification.humidity_band(45) == "dry"
    assert dehumidification.humidity_band(55) == "target"
    assert dehumidification.humidity_band(65) == "humid"
    assert dehumidification.humidity_band(66) == "fog_risk"
    with pytest.raises(ValidationError, match="rh_pct"):
        dehumidification.dew_point_tenths_c(80, 0)


def test_record_latest_and_alerts(ctx_factory: Ctx, sheet: Record) -> None:
    entry = unit(ctx_factory, sheet)
    calm = record(ctx_factory, entry, "2027-02-01T08:00:00Z", "50")
    assert calm["band"] == "target"
    foggy = record(ctx_factory, entry, "2027-02-01T20:00:00Z", "80")
    assert foggy["band"] == "fog_risk"
    rows = dehumidification.latest(ctx_factory("viewer"), {})
    assert rows[0]["rh_pct"] == 80
    alerts = dehumidification.alerts(ctx_factory("viewer"), {"at": "2027-02-02T00:00:00Z"})
    assert [(row["unit"], row["band"]) for row in alerts] == [("DH-1", "fog_risk")]
    before = dehumidification.alerts(ctx_factory("viewer"), {"at": "2027-02-01T12:00:00Z"})
    assert before == []


def test_fault_unit_takes_no_readings(ctx_factory: Ctx, sheet: Record) -> None:
    entry = unit(ctx_factory, sheet)
    dehumidification.unit_status(
        ctx_factory("manager"), {"id": str(entry["id"]), "status": "fault"}
    )
    with pytest.raises(ConflictError, match="is fault"):
        record(ctx_factory, entry, "2027-02-01T08:00:00Z", "50")


def test_regeneration_efficiency(ctx_factory: Ctx, sheet: Record) -> None:
    entry = unit(ctx_factory, sheet)
    cycle = dehumidification.regen_start(
        ctx_factory("operator"),
        {"unit_id": str(entry["id"]), "started_at": "2027-02-01T22:00:00Z"},
    )
    done = dehumidification.regen_complete(
        ctx_factory("operator"),
        {
            "id": str(cycle["id"]),
            "ended_at": "2027-02-02T02:00:00Z",
            "water_removed_litres": "120",
            "energy_kwh_tenths": "400",
        },
    )
    # 120 litres over 40.0 kWh is exactly 3 litres per kWh.
    assert done["efficiency_milli_litres_per_kwh"] == 3_000


def test_summary_and_permissions(ctx_factory: Ctx, sheet: Record) -> None:
    entry = unit(ctx_factory, sheet)
    record(ctx_factory, entry, "2027-02-01T08:00:00Z", "80")
    record(ctx_factory, entry, "2027-02-01T12:00:00Z", "60")
    report = dehumidification.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["readings"] == 2
    assert report["fog_risk_readings"] == 1
    assert report["humid_readings"] == 1
    assert report["max_rh_pct"] == 80
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "dehumidifiers unit-add")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "dehumidifiers record")
