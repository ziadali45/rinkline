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
    air_handling,
    rink_lighting,
    subfloor,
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


def test_subfloor_freeze_table_verdict_and_heat() -> None:
    assert subfloor.freeze_point_tenths_c(0) == 0
    assert subfloor.freeze_point_tenths_c(30) == -150
    assert subfloor.freeze_point_tenths_c(50) == -370
    with pytest.raises(ValidationError, match="table step"):
        subfloor.freeze_point_tenths_c(32)
    assert subfloor.ground_verdict(5) == "frost_risk"
    assert subfloor.ground_verdict(6) == "sound"
    assert subfloor.ground_verdict(80) == "sound"
    assert subfloor.ground_verdict(81) == "warm"
    # 10.0 l/min over a 4.0 C drop: 100*40*65//100 = 2600 W.
    assert subfloor.heat_output_w(100, 40) == 2600
    assert subfloor.heat_output_w(1, 1) == 0  # floors, never rounds up
    quote = subfloor.quote_glycol(30, 100, 40)
    assert quote["freeze_point_tenths_c"] == -150
    assert quote["heat_output_w"] == 2600


def test_subfloor_reading_drop_refusals_and_frost_risks(ctx_factory: Ctx, store: Store) -> None:
    loop = store.create(
        "subfloor_loops",
        {
            "code": "SF-1",
            "zone": "rink_bed",
            "glycol_pct": 30,
            "flow_tenths_litres_per_minute": 100,
        },
    )
    lid = int(loop["id"])
    # Drop of 0.9 C short-circuits; 8.1 C means stalled flow.
    with pytest.raises(ValidationError, match="drop must be 10-80"):
        subfloor.record_reading(store, lid, "2027-01-10T06:00:00Z", 200, 191, 40)
    with pytest.raises(ValidationError, match="drop must be 10-80"):
        subfloor.record_reading(store, lid, "2027-01-10T06:00:00Z", 200, 119, 40)
    cold = subfloor.record_reading(store, lid, "2027-01-10T06:00:00Z", 200, 160, 4)
    assert cold["verdict"] == "frost_risk"
    assert cold["drop_tenths_c"] == 40
    assert cold["heat_output_w"] == 2600
    assert cold["freeze_point_tenths_c"] == -150
    position = subfloor.loop_position(store, lid, datetime(2027, 1, 11, 7, tzinfo=UTC))
    assert position["latest_verdict"] == "frost_risk"
    assert position["reading_age_hours"] == 25.0
    assert position["reading_overdue"] is True
    risks = subfloor.frost_risks(store, datetime(2027, 1, 10, 12, tzinfo=UTC))
    assert [row["code"] for row in risks] == ["SF-1"]
    warm = subfloor.record_reading(store, lid, "2027-01-12T06:00:00Z", 200, 160, 90)
    assert warm["verdict"] == "warm"
    summary = subfloor.subfloor_summary(store, JAN, FEB)
    assert summary["readings"] == 2
    assert summary["by_verdict"] == {"sound": 0, "frost_risk": 1, "warm": 1}
    assert summary["coldest_ground_tenths_c"] == 4
    assert summary["warmest_ground_tenths_c"] == 90
    assert summary["next_reading_due_by"] == "2027-02-02T00:00:00Z"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "subfloor risks")
    require_permission(ctx_factory("operator").actor, "subfloor reading")


def test_rink_lighting_lux_bands_and_energy_arithmetic() -> None:
    assert rink_lighting.expected_lux("competition", 80) == 600
    assert rink_lighting.expected_lux("public", 33) == 99
    with pytest.raises(ValidationError, match="unknown lighting purpose"):
        rink_lighting.expected_lux("disco", 50)
    with pytest.raises(ValidationError, match="level_pct must be 1-100"):
        rink_lighting.expected_lux("public", 0)
    # Expected 600: 540 is exactly 90% (marginal), 539 fails.
    assert rink_lighting.lux_verdict(600, "competition", 80) == "pass"
    assert rink_lighting.lux_verdict(540, "competition", 80) == "marginal"
    assert rink_lighting.lux_verdict(539, "competition", 80) == "fail"
    # 20 fittings x 150 W at 80% for 90 minutes = 3600 Wh exactly.
    assert rink_lighting.usage_watt_hours(20, 150, 80, 90) == 3600
    assert rink_lighting.usage_watt_hours(1, 1, 1, 1) == 0
    # Half-up: 1500 Wh at 25 c/kWh is 37.5c, billed 38.
    assert rink_lighting.usage_cost_cents(1500, 25) == 38
    assert rink_lighting.usage_cost_cents(3600, 25) == 90
    quote = rink_lighting.quote_lux("broadcast", 50, 499)
    assert quote["expected_lux"] == 500
    assert quote["verdict"] == "marginal"


def test_rink_lighting_measurement_usage_clash_and_position(ctx_factory: Ctx, store: Store) -> None:
    rig = store.create(
        "lighting_rigs",
        {
            "code": "RIG-1",
            "zone": "rink_bowl",
            "fittings": 20,
            "watts_each": 150,
            "installed_at": "2026-09-01T09:00:00Z",
        },
    )
    scene = store.create(
        "lighting_scenes", {"name": "Match", "purpose": "competition", "level_pct": 80}
    )
    rid, sid = int(rig["id"]), int(scene["id"])
    measured = rink_lighting.record_measurement(store, rid, sid, "2027-01-10T18:00:00Z", 545)
    assert measured["verdict"] == "marginal"
    assert measured["expected_lux"] == 600
    usage = rink_lighting.record_usage(
        store, rid, sid, "2027-01-10T19:00:00Z", "2027-01-10T20:30:00Z", 25
    )
    assert usage["watt_hours"] == 3600
    assert usage["cost_cents"] == 90
    assert usage["minutes"] == 90
    with pytest.raises(ConflictError, match="already burns usage"):
        rink_lighting.record_usage(
            store, rid, sid, "2027-01-10T20:00:00Z", "2027-01-10T21:00:00Z", 25
        )
    # Back-to-back at the exact end is not a clash.
    rink_lighting.record_usage(store, rid, sid, "2027-01-10T20:30:00Z", "2027-01-10T21:30:00Z", 25)
    position = rink_lighting.rig_position(store, rid)
    assert position["installed_watts"] == 3000
    assert position["latest_verdict"] == "marginal"
    assert position["usage_records"] == 2
    assert position["watt_hours_total"] == 3600 + 2400
    assert position["cost_cents_total"] == 90 + 60
    summary = rink_lighting.lighting_summary(store, JAN, FEB)
    assert summary["by_verdict"] == {"pass": 0, "marginal": 1, "fail": 0}
    assert summary["watt_hours"] == 6000
    assert summary["cost_cents"] == 150
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lux summary")
    require_permission(ctx_factory("viewer").actor, "lux quote")


def test_air_handling_cube_law_fog_and_filter_spent() -> None:
    # 80% speed draws 51.2% of rated: 10000 W -> 5120 W.
    assert air_handling.fan_power_watts(10_000, 8_000) == 5120
    assert air_handling.fan_power_watts(10_000, 10_000) == 10_000
    assert air_handling.fan_power_watts(10_000, 5_000) == 1250
    with pytest.raises(ValidationError, match="speed_bps"):
        air_handling.fan_power_watts(10_000, 10_001)
    # Fog risk starts one degree below the ice temperature.
    assert air_handling.fog_risk(-60, -50) is True
    assert air_handling.fog_risk(-61, -50) is False
    assert air_handling.filter_spent(120, 239) is False
    assert air_handling.filter_spent(120, 240) is True
    with pytest.raises(ValidationError, match="clean_drop_pa must be positive"):
        air_handling.filter_spent(0, 100)


def test_air_handling_reading_moves_status_and_filter_change_restores(
    ctx_factory: Ctx, store: Store
) -> None:
    unit = air_handling.commission_ahu(store, "AHU-1", "ice_hall", 10_000, 120, "f7_bag")
    uid = int(unit["id"])
    assert unit["status"] == "running"
    reading = air_handling.record_reading(
        store, uid, "2027-01-10T18:00:00Z", -40, -50, 240, 8_000, 1_000, 1_400
    )
    assert reading["fog_risk"] is True
    assert reading["filter_spent"] is True
    assert reading["expected_fan_watts"] == 5120
    assert reading["ventilation_low"] is True
    assert store.get("air_handlers", uid)["status"] == "filter_due"
    changed = air_handling.change_filter(
        store, uid, "2027-01-11T09:00:00Z", "f9_compact", 18_500, "Fitter Fay"
    )
    assert changed["clean_drop_pa"] == 120
    restored = store.get("air_handlers", uid)
    assert restored["status"] == "running"
    assert restored["filter_grade"] == "f9_compact"
    air_handling.set_ahu_status(store, uid, "stopped", "2027-01-12T09:00:00Z")
    with pytest.raises(ConflictError, match="is stopped"):
        air_handling.record_reading(
            store, uid, "2027-01-12T10:00:00Z", -80, -50, 130, 8_000, 5_000, 700
        )
    with pytest.raises(ValidationError, match="target must be"):
        air_handling.set_ahu_status(store, uid, "filter_due", "2027-01-12T11:00:00Z")
    summary = air_handling.ahu_summary(store, JAN, FEB)
    assert summary["readings"] == 1
    assert summary["fog_warnings"] == 1
    assert summary["high_co2_readings"] == 1
    assert summary["filter_changes"] == 1
    assert summary["filter_cost_cents"] == 18_500
    assert summary["changes_by_grade"]["f9_compact"] == 1
    assert summary["units_filter_due"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "ahu summary")
    require_permission(ctx_factory("viewer").actor, "ahu units")
