"""Gritting: trigger, residual rate, exact salt stock."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import gritting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def barn(ctx: Ctx) -> Record:
    return gritting.add_barn(
        ctx("manager"), {"name": "main barn", "capacity_kg": "20000", "stock_kg": "5000"}
    )


def test_salt_and_rate_arithmetic() -> None:
    assert gritting.salt_kg(4000, 15) == 60
    assert gritting.salt_kg(4001, 15) == 61
    assert gritting.rate_for(None, False) == 15
    assert gritting.rate_for(6, False) == 8
    assert gritting.rate_for(6, True) == 15
    assert gritting.rate_for(20, False) == 15


def test_run_trigger_and_residual(ctx_factory: Ctx) -> None:
    row = barn(ctx_factory)
    with pytest.raises(ValidationError, match="above the gritting trigger"):
        gritting.run(
            ctx_factory("operator"),
            {
                "barn_id": str(row["id"]),
                "ran_at": "2027-01-10T05:00:00Z",
                "route": "car_park",
                "area_m2": "4000",
                "forecast_surface_tenths_c": "30",
            },
        )
    first = gritting.run(
        ctx_factory("operator"),
        {
            "barn_id": str(row["id"]),
            "ran_at": "2027-01-10T05:00:00Z",
            "route": "car_park",
            "area_m2": "4000",
            "forecast_surface_tenths_c": "5",
        },
    )
    assert first["salt_kg"] == 60
    assert first["stock_remaining_kg"] == 4940
    second = gritting.run(
        ctx_factory("operator"),
        {
            "barn_id": str(row["id"]),
            "ran_at": "2027-01-10T11:00:00Z",
            "route": "car_park",
            "area_m2": "4000",
            "forecast_surface_tenths_c": "0",
        },
    )
    assert second["rate_g_per_m2"] == 8
    assert second["salt_kg"] == 32


def test_delivery_capacity_and_permissions(ctx_factory: Ctx) -> None:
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
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "gritting deliver")
