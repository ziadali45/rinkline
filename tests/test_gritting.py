"""Gritting: trigger, residual rate, calibration, exact stock.

Kilograms and grams per square metre are asserted exactly; a
run that would take stock negative must leave stock untouched.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import gritting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def barn(ctx: Ctx) -> Record:
    return gritting.add_barn(
        ctx("manager"), {"name": "main barn", "capacity_kg": "20000", "stock_kg": "5000"}
    )


def run(ctx: Ctx, barn_id: int, **over: str) -> Record:
    values = {
        "barn_id": str(barn_id),
        "ran_at": "2027-01-10T05:00:00Z",
        "route": "car_park",
        "area_m2": "4000",
        "forecast_surface_tenths_c": "5",
    }
    values.update(over)
    return gritting.run(ctx("operator"), values)


def test_salt_and_rate_arithmetic_exact() -> None:
    assert gritting.salt_kg(4000, 15) == 60
    assert gritting.salt_kg(4001, 15) == 61
    assert gritting.salt_kg(1, 1) == 1
    assert gritting.rate_for(None, False) == 15
    assert gritting.rate_for(12, False) == 8
    assert gritting.rate_for(13, False) == 15
    assert gritting.rate_for(6, True) == 15
    with pytest.raises(ValidationError, match="at least 1"):
        gritting.salt_kg(0, 15)


def test_calibration_tolerance_arithmetic() -> None:
    assert gritting.calibration_error_pct(15, 15) == 0
    assert gritting.calibration_error_pct(15, 17) == 13
    assert gritting.calibration_error_pct(20, 18) == -10
    assert gritting.calibration_passes(20, 18) is True
    assert gritting.calibration_passes(20, 17) is False
    assert gritting.stock_cover_runs(4940, 60) == 82
    assert gritting.stock_cover_runs(59, 60) == 0


def test_run_trigger_and_residual_rate(ctx_factory: Ctx) -> None:
    row = barn(ctx_factory)
    with pytest.raises(ValidationError, match="above the gritting trigger"):
        run(ctx_factory, int(row["id"]), forecast_surface_tenths_c="30")
    justified = run(
        ctx_factory,
        int(row["id"]),
        ran_at="2027-01-09T17:00:00Z",  # exactly 12h before the next run: residual window
        forecast_surface_tenths_c="30",
        reason="shaded entrance still frozen",
    )
    assert justified["salt_kg"] == 60
    first = run(ctx_factory, int(row["id"]))
    assert first["rate_g_per_m2"] == 8
    assert first["residual_rate"] is True
    second = run(
        ctx_factory,
        int(row["id"]),
        ran_at="2027-01-10T11:00:00Z",
        forecast_surface_tenths_c="0",
        rained_since="true",
    )
    assert second["rate_g_per_m2"] == 15
    assert second["salt_kg"] == 60


def test_run_cannot_pass_stock_and_leaves_it_untouched(ctx_factory: Ctx, store: Store) -> None:
    row = barn(ctx_factory)
    with pytest.raises(ConflictError, match="pass salt stock"):
        run(ctx_factory, int(row["id"]), area_m2="400000")
    assert store.get("salt_barns", int(row["id"]))["stock_kg"] == 5000
    assert store.count("gritting_runs") == 0


def test_delivery_capacity_and_cost_per_kg(ctx_factory: Ctx) -> None:
    row = barn(ctx_factory)
    with pytest.raises(ValidationError, match="passes barn capacity"):
        gritting.deliver(
            ctx_factory("manager"),
            {
                "barn_id": str(row["id"]),
                "delivered_at": "2027-01-11T08:00:00Z",
                "kg": "15001",
                "supplier_ref": "SALT-1",
            },
        )
    delivered = gritting.deliver(
        ctx_factory("manager"),
        {
            "barn_id": str(row["id"]),
            "delivered_at": "2027-01-11T08:00:00Z",
            "kg": "10000",
            "cost_cents": "450000",
            "supplier_ref": "SALT-1",
        },
    )
    assert delivered["stock_kg"] == 15000
    assert delivered["cost_per_kg_cents"] == 45


def test_calibration_record_and_season_summary(ctx_factory: Ctx, store: Store) -> None:
    row = barn(ctx_factory)
    run(ctx_factory, int(row["id"]))
    failed = gritting.calibrate(
        ctx_factory("operator"),
        {
            "spreader_code": "SPR-1",
            "calibrated_at": "2027-01-10T07:00:00Z",
            "target_g_per_m2": "15",
            "measured_g_per_m2": "19",
        },
    )
    assert failed["verdict"] == "fail"
    assert failed["error_pct"] == 26
    assert failed["calibrated_by"] == "operator-one"
    report = gritting.season_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)
    )
    assert report["runs"] == 1
    assert report["salt_used_kg"] == 60
    assert report["stock_kg"] == 4940
    assert report["reorder_kg"] == 15060
    assert report["stock_cover_runs"] == 82
    assert report["calibrations_failed"] == 1
    assert report["spreaders_failed"] == ["SPR-1"]
    assert report["by_route"]["car_park"] == 1
    assert report["by_route"]["footpaths"] == 0


def test_sensitive_gritting_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("gritting deliver", "gritting barns", "gritting calibrations"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("operator").actor, "gritting calibrate")
    require_permission(ctx_factory("viewer").actor, "gritting quote")
