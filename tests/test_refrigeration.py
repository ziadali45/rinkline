"""Refrigeration: bands, alerts, energy money, and forecast."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import refrigeration
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _reading(
    store: Store, sheet_id: int, at: str, brine: float, ice: float, load: float, meter: float
) -> Record:
    return store.create(
        "energy_readings",
        {
            "sheet_id": sheet_id,
            "recorded_at": at,
            "brine_temp_c": brine,
            "ice_temp_c": ice,
            "ambient_temp_c": 4.0,
            "compressor_load_pct": load,
            "meter_kwh": meter,
        },
    )


def test_refrigeration_classify_bands_flip_at_thresholds() -> None:
    assert refrigeration.classify(-8.0, -2.0, 90.0, 250.0) == ("ok", [])
    level, reasons = refrigeration.classify(-7.9, -4.0, 50.0, None)
    assert level == "warning"
    assert reasons == ["brine -7.9 C above -8 C"]
    level, reasons = refrigeration.classify(-4.9, 0.1, 98.1, 300.0)
    assert level == "critical"
    # Both the critical and warning lines trip and both are named.
    assert "brine -4.9 C above -5 C" in reasons
    assert "ice 0.1 C is melting" in reasons
    assert "load 98.1% near maximum" in reasons
    assert "energy rate 300 kW above 250 kW" in reasons
    assert refrigeration.classify(-10.0, -4.0, 95.0, None)[0] == "warning"
    assert refrigeration.tariff_split([], 20)["cost_cents"] == 0
    with pytest.raises(ValidationError, match="at least 1"):
        refrigeration.tariff_split([], 0)


def test_refrigeration_meter_order_alerts_and_ack_lifecycle(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    sid = int(sheet["id"])
    first = _reading(store, sid, "2027-01-10T06:00:00Z", -10.0, -4.0, 60.0, 1000.0)
    assert first["status"] == "ok"
    assert first["alert_reason"] == ""
    with pytest.raises(ValidationError, match="must be after the previous"):
        _reading(store, sid, "2027-01-10T06:00:00Z", -10.0, -4.0, 60.0, 1010.0)
    with pytest.raises(ValidationError, match="went backwards"):
        _reading(store, sid, "2027-01-10T07:00:00Z", -10.0, -4.0, 60.0, 999.0)
    # 300 kWh in one hour is a 300 kW rate: warning on rate alone.
    fast = _reading(store, sid, "2027-01-10T07:00:00Z", -10.0, -4.0, 60.0, 1300.0)
    assert fast["status"] == "warning"
    assert fast["alert_reason"] == "energy rate 300 kW above 250 kW"
    bad = _reading(store, sid, "2027-01-10T08:00:00Z", -4.0, -4.0, 60.0, 1400.0)
    assert bad["status"] == "critical"
    ctx = ctx_factory("operator")
    alerts = refrigeration.alerts(ctx, {})
    assert [row["id"] for row in alerts] == [bad["id"]]
    assert alerts[0]["acknowledged"] is False
    # An ok reading has nothing to acknowledge.
    with pytest.raises(ConflictError, match="nothing to acknowledge"):
        refrigeration.acknowledge(
            ctx, {"reading_id": str(first["id"]), "acknowledged_at": "2027-01-10T08:30:00Z"}
        )
    with pytest.raises(ValidationError, match="before the reading"):
        refrigeration.acknowledge(
            ctx, {"reading_id": str(bad["id"]), "acknowledged_at": "2027-01-10T07:59:00Z"}
        )
    ack = refrigeration.acknowledge(
        ctx, {"reading_id": str(bad["id"]), "acknowledged_at": "2027-01-10T08:30:00Z"}
    )
    assert ack["acknowledged_by"] == "operator-one"
    assert ack["sheet_id"] == sid
    with pytest.raises(ConflictError, match="already acknowledged by 'operator-one'"):
        refrigeration.acknowledge(
            ctx, {"reading_id": str(bad["id"]), "acknowledged_at": "2027-01-10T08:45:00Z"}
        )
    assert refrigeration.alerts(ctx, {})[0]["acknowledged"] is True
    with pytest.raises(ValidationError, match="before the acknowledgement"):
        refrigeration.resolve_alert(
            ctx_factory("manager"), {"id": str(ack["id"]), "resolved_at": "2027-01-10T08:00:00Z"}
        )
    resolved = refrigeration.resolve_alert(
        ctx_factory("manager"), {"id": str(ack["id"]), "resolved_at": "2027-01-10T10:00:00Z"}
    )
    assert resolved["status"] == "resolved"
    assert resolved["handling_minutes"] == 90
    with pytest.raises(ConflictError, match="already resolved"):
        refrigeration.resolve_alert(
            ctx_factory("manager"), {"id": str(ack["id"]), "resolved_at": "2027-01-10T11:00:00Z"}
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "refrigeration resolve-alert")
    require_permission(ctx_factory("viewer").actor, "refrigeration alerts")


def test_refrigeration_energy_money_exposure_and_forecast(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    sid = int(sheet["id"])
    # 06:00 off-peak start, 08:00 peak start, 10:00 end.
    _reading(store, sid, "2027-01-10T06:00:00Z", -6.0, -1.0, 80.0, 1000.0)
    _reading(store, sid, "2027-01-10T08:00:00Z", -6.0, -1.0, 100.0, 1100.0)
    _reading(store, sid, "2027-01-10T10:00:00Z", -10.0, -4.0, 50.0, 1200.0)
    ctx = ctx_factory("manager")
    window = {"sheet_id": str(sid), "from": "2027-01-10T00:00:00Z", "to": "2027-01-11T00:00:00Z"}
    eff = refrigeration.efficiency(ctx, dict(window))
    assert eff["energy_kwh"] == 200.0
    assert eff["hours"] == 4.0
    assert eff["average_kw"] == 50.0
    assert eff["average_load_pct"] == round(230 / 3, 2)
    assert eff["peak_load_pct"] == 100.0
    assert eff["alert_readings"] == 2
    cost = refrigeration.cost(ctx, {**window, "cents_per_kwh": "20"})
    assert cost["offpeak_kwh"] == 100.0
    assert cost["peak_kwh"] == 100.0
    assert cost["cost_cents"] == 100 * 20 + 100 * 10
    # Brine sat 2 C over the -8 line for 2 h, then averaged 1 C over
    # for 2 h: 4 + 2 degree-hours. Ice 1 C over -2, then 0.5: 2 + 1.
    exposure = refrigeration.exposure_report(ctx, dict(window))
    assert exposure["brine_degree_hours"] == 6.0
    assert exposure["ice_degree_hours"] == 3.0
    assert exposure["alert_hours"] == 4.0
    days = refrigeration.summary(ctx, dict(window))
    assert days[0]["date"] == "2027-01-10"
    assert days[0]["energy_kwh"] == 200.0
    assert days[0]["max_brine_temp_c"] == -6.0
    assert days[0]["alert_readings"] == 2
    forecast = refrigeration.forecast_report(
        ctx, {"sheet_id": str(sid), "days": "2", "cents_per_kwh": "20"}
    )
    # 200 kWh in 4 hours is 1200 kWh/day; two days project 2400.
    assert forecast["observed_kwh_per_day"] == 1200.0
    assert forecast["projected_kwh"] == 2400.0
    assert forecast["projected_meter_kwh"] == 3600.0
    assert forecast["projected_cost_cents"] == 48000
    with pytest.raises(ValidationError, match="days must be 1-90"):
        refrigeration.forecast_report(
            ctx, {"sheet_id": str(sid), "days": "91", "cents_per_kwh": "20"}
        )
    narrow = {"sheet_id": str(sid), "from": "2027-01-10T09:00:00Z", "to": "2027-01-10T11:00:00Z"}
    with pytest.raises(ValidationError, match="at least two readings"):
        refrigeration.efficiency(ctx, narrow)
