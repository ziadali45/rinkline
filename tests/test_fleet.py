"""Fleet: meter kinds, tank bounds, consumption anomalies."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import fleet
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def vehicle(ctx: Ctx, code: str = "VAN1") -> Record:
    return fleet.add_vehicle(
        ctx("manager"),
        {
            "code": code,
            "kind": "van",
            "meter_kind": "odometer_km",
            "fuel_kind": "diesel",
            "tank_capacity_ml": "80000",
            "initial_meter": "50000",
            "service_interval": "10000",
            "last_service_meter": "45000",
        },
    )


def fill(ctx: Ctx, entry_vehicle: Record, at: str, ml: str, meter: str) -> Record:
    return fleet.fill(
        ctx("operator"),
        {
            "vehicle_id": str(entry_vehicle["id"]),
            "filled_at": at,
            "fuel_ml": ml,
            "cost_cents": "9000",
            "meter_reading": meter,
            "driver_name": "Dee Driver",
        },
    )


def test_meter_kind_must_match_vehicle(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="meters by engine_hours"):
        fleet.add_vehicle(
            ctx_factory("manager"),
            {
                "code": "RES1",
                "kind": "resurfacer",
                "meter_kind": "odometer_km",
                "fuel_kind": "lpg",
                "tank_capacity_ml": "60000",
                "initial_meter": "100",
                "service_interval": "250",
                "last_service_meter": "0",
            },
        )
    assert fleet.consumption_ml_per_unit(40_000, 500) == 80


def test_tank_bound_and_backwards_meter(ctx_factory: Ctx) -> None:
    entry_vehicle = vehicle(ctx_factory)
    with pytest.raises(ValidationError, match="exceeds the 80000 ml tank"):
        fill(ctx_factory, entry_vehicle, "2027-02-01T09:00:00Z", "80001", "50500")
    first = fill(ctx_factory, entry_vehicle, "2027-02-01T09:00:00Z", "40000", "50500")
    assert first["meter_delta"] == 500
    assert first["consumption_ml_per_unit"] == 80
    with pytest.raises(ValidationError, match="goes backwards"):
        fill(ctx_factory, entry_vehicle, "2027-02-08T09:00:00Z", "10000", "50400")


def test_consumption_spike_flags_anomaly(ctx_factory: Ctx) -> None:
    entry_vehicle = vehicle(ctx_factory)
    fill(ctx_factory, entry_vehicle, "2027-02-01T09:00:00Z", "40000", "50500")  # 80 ml/km
    spike = fill(ctx_factory, entry_vehicle, "2027-02-08T09:00:00Z", "40000", "50700")
    assert spike["consumption_ml_per_unit"] == 200
    assert spike["anomaly"] == 1


def test_service_due_by_meter_and_signoff(ctx_factory: Ctx) -> None:
    entry_vehicle = vehicle(ctx_factory)
    fill(ctx_factory, entry_vehicle, "2027-02-01T09:00:00Z", "40000", "55600")
    due = fleet.service_due(ctx_factory("viewer"), {"at": "2027-02-02T09:00:00Z"})
    assert due[0]["past_interval_by"] == 600
    fleet.service(
        ctx_factory("manager"),
        {"id": str(entry_vehicle["id"]), "at": "2027-02-03T09:00:00Z", "meter_reading": "55600"},
    )
    assert fleet.service_due(ctx_factory("viewer"), {"at": "2027-02-04T09:00:00Z"}) == []


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry_vehicle = vehicle(ctx_factory)
    fill(ctx_factory, entry_vehicle, "2027-02-01T09:00:00Z", "40000", "50500")
    report = fleet.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["by_vehicle"]["VAN1"]["fuel_ml"] == 40_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "fleet service")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "fleet fill")
