"""Ice-plant slices that had no tests: resurfacing ops, refrigeration,
flood water, subfloor, rink lighting, and air handling.

Each test pins that module's own derived values at the boundary
where they flip, its refusal rules, and its permission split —
not the generic record shape the store already guarantees.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import (
    flood_water,
    refrigeration,
    resurfacing_ops,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _plan(store: Store, sheet_id: int, planned_at: str, reason: str = "routine") -> Record:
    return store.create(
        "resurfacing_schedules",
        {"sheet_id": sheet_id, "planned_at": planned_at, "window_minutes": 30, "reason": reason},
    )


def test_resurfacing_complete_closes_plan_log_and_sheet(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    plan = _plan(store, int(sheet["id"]), "2027-01-10T06:00:00Z")
    ctx = ctx_factory("operator")
    # 61 minutes early is refused; exactly 60 is the allowance.
    with pytest.raises(ValidationError, match="over 60 minutes before"):
        resurfacing_ops.complete(
            ctx,
            {
                "id": str(plan["id"]),
                "completed_at": "2027-01-10T04:59:00Z",
                "thickness_before_mm": "38",
                "thickness_after_mm": "35",
                "water_litres": "420",
            },
        )
    done = resurfacing_ops.complete(
        ctx,
        {
            "id": str(plan["id"]),
            "completed_at": "2027-01-10T05:00:00Z",
            "thickness_before_mm": "38",
            "thickness_after_mm": "35",
            "water_litres": "420",
            "blade_changed": "true",
        },
    )
    assert done["status"] == "completed"
    assert done["window_end"] == "2027-01-10T06:30:00Z"
    assert done["log"]["operator"] == "operator-one"
    assert done["log_id"] == done["log"]["id"]
    updated_sheet = store.get("ice_sheets", int(sheet["id"]))
    assert updated_sheet["current_thickness_mm"] == 35
    assert updated_sheet["last_resurfaced_at"] == "2027-01-10T05:00:00Z"
    # A completed plan cannot be completed again.
    with pytest.raises(ConflictError, match="is completed"):
        resurfacing_ops.complete(
            ctx,
            {
                "id": str(plan["id"]),
                "completed_at": "2027-01-10T06:10:00Z",
                "thickness_before_mm": "35",
                "thickness_after_mm": "34",
                "water_litres": "400",
            },
        )


def test_resurfacing_due_overdue_sweep_and_summary(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    sid = int(sheet["id"])
    early = _plan(store, sid, "2027-01-10T06:00:00Z")
    late = _plan(store, sid, "2027-01-10T20:00:00Z", "post_game")
    done_plan = _plan(store, sid, "2027-01-11T06:00:00Z")
    ctx = ctx_factory("operator")
    resurfacing_ops.complete(
        ctx,
        {
            "id": str(done_plan["id"]),
            "completed_at": "2027-01-11T06:05:00Z",
            "thickness_before_mm": "37",
            "thickness_after_mm": "35",
            "water_litres": "410",
        },
    )
    due = resurfacing_ops.due(ctx, {"at": "2027-01-10T00:00:00Z", "within_hours": "12"})
    assert [row["id"] for row in due] == [early["id"]]
    assert due[0]["window_end"] == "2027-01-10T06:30:00Z"
    with pytest.raises(ValidationError, match="must not be negative"):
        resurfacing_ops.due(ctx, {"at": "2027-01-10T00:00:00Z", "within_hours": "-1"})
    # At exactly the window end the plan is not yet overdue.
    assert resurfacing_ops.overdue(ctx, {"at": "2027-01-10T06:30:00Z"}) == []
    overdue = resurfacing_ops.overdue(ctx, {"at": "2027-01-10T06:31:00Z"})
    assert [row["id"] for row in overdue] == [early["id"]]
    swept = resurfacing_ops.sweep_missed(ctx, {"at": "2027-01-10T21:00:00Z"})
    assert swept["missed_ids"] == [early["id"], late["id"]]
    assert swept["missed"] == 2
    assert store.get("resurfacing_schedules", int(late["id"]))["status"] == "missed"
    summary = resurfacing_ops.summary(
        ctx, {"from": "2027-01-10T00:00:00Z", "to": "2027-01-12T00:00:00Z"}
    )
    assert summary["plans"] == 3
    assert summary["by_status"] == {"completed": 1, "missed": 2}
    assert summary["by_reason"] == {"routine": 2, "post_game": 1}
    assert summary["completion_rate"] == round(1 / 3, 4)
    empty = resurfacing_ops.summary(
        ctx, {"from": "2027-03-01T00:00:00Z", "to": "2027-03-02T00:00:00Z"}
    )
    assert empty["completion_rate"] is None
    require_permission(ctx_factory("viewer").actor, "resurfacing due")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "resurfacing complete")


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


def test_flood_water_verdict_bands_and_production_time() -> None:
    assert flood_water.water_verdict(50, 100, 5) == "clear"
    assert flood_water.water_verdict(51, 100, 5) == "caution"
    assert flood_water.water_verdict(50, 300, 5) == "caution"
    assert flood_water.water_verdict(50, 100, 21) == "reject"
    assert flood_water.water_verdict(151, 100, 5) == "reject"
    with pytest.raises(ValidationError, match="must not be negative"):
        flood_water.water_verdict(-1, 100, 5)
    # Ceiling tenths: 1001 litres at 500/h needs 21 tenths, not 20.
    assert flood_water.production_hours_tenths(1000, 500) == 20
    assert flood_water.production_hours_tenths(1001, 500) == 21
    assert flood_water.batch_expiry("2027-01-10T06:00:00Z") == "2027-01-13T06:00:00Z"
    quote = flood_water.quote_production(1001, 500)
    assert quote["production_hours_tenths"] == 21
    assert quote["batch_keep_hours"] == 72


def test_flood_water_batch_needs_fresh_non_reject_test(ctx_factory: Ctx, store: Store) -> None:
    unit = store.create(
        "water_units",
        {
            "code": "RO-1",
            "kind": "reverse_osmosis",
            "capacity_litres_per_hour": 500,
            "installed_at": "2026-06-01T09:00:00Z",
        },
    )
    uid = int(unit["id"])
    with pytest.raises(ConflictError, match="no purity test"):
        flood_water.produce_batch(store, uid, "2027-01-10T06:00:00Z", 800)
    reject = flood_water.record_test(store, uid, "2027-01-09T06:00:00Z", 200, 90, 4)
    assert reject["verdict"] == "reject"
    with pytest.raises(ConflictError, match="latest test is a reject"):
        flood_water.produce_batch(store, uid, "2027-01-10T06:00:00Z", 800)
    clear = flood_water.record_test(store, uid, "2027-01-10T05:00:00Z", 40, 90, 4)
    assert clear["verdict"] == "clear"
    # Eight days after the clear test it is too old to produce from.
    with pytest.raises(ConflictError, match="8 days old"):
        flood_water.produce_batch(store, uid, "2027-01-18T06:00:00Z", 800)
    batch = flood_water.produce_batch(store, uid, "2027-01-17T05:00:00Z", 800)
    assert batch["expires_at"] == "2027-01-20T05:00:00Z"
    assert batch["status"] == "stored"
    with pytest.raises(ValidationError, match="cannot precede"):
        flood_water.use_batch(store, int(batch["id"]), "2027-01-17T04:00:00Z")
    with pytest.raises(ConflictError, match="may not flood ice"):
        flood_water.use_batch(store, int(batch["id"]), "2027-01-20T05:00:01Z")
    used = flood_water.use_batch(store, int(batch["id"]), "2027-01-20T05:00:00Z")
    assert used["status"] == "used"
    # Exactly seven days after the test is still fresh enough.
    stale = flood_water.produce_batch(store, uid, "2027-01-17T05:00:00Z", 300)
    position = flood_water.stock_position(store, datetime(2027, 1, 21, tzinfo=UTC))
    assert position["batches_stored"] == 1
    assert position["litres_fresh"] == 0
    assert position["litres_expired_unmarked"] == 300
    assert position["units_active"] == 1
    summary = flood_water.flood_summary(store, JAN, FEB)
    assert summary["tests"] == 2
    assert summary["by_verdict"] == {"clear": 1, "caution": 0, "reject": 1}
    assert summary["reject_rate_bps"] == 5000
    assert summary["litres_produced"] == 1100
    assert summary["litres_used"] == 800
    assert stale["status"] == "stored"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "floodwater summary")
    require_permission(ctx_factory("operator").actor, "floodwater produce")
    require_permission(ctx_factory("viewer").actor, "floodwater quote")
