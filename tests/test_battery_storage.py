"""Battery: reserve floor, efficiency, dispatch promises."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import battery_storage
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def unit(ctx: Ctx, health: str = "92") -> Record:
    return battery_storage.add_unit(
        ctx("manager"),
        {
            "code": "BAT-1",
            "chemistry": "lfp",
            "capacity_tenths": "1000",
            "charge_tenths": "800",
            "health_pct": health,
        },
    )


def test_floor_efficiency_and_cycles() -> None:
    assert battery_storage.reserve_floor_tenths(1000) == 100
    assert battery_storage.reserve_floor_tenths(999) == 100
    assert battery_storage.efficiency_bps(1000, 880) == 8800
    assert battery_storage.equivalent_full_cycles(4500, 1000) == 2


def test_discharge_refuses_past_floor(ctx_factory: Ctx) -> None:
    row = unit(ctx_factory)
    with pytest.raises(ValidationError, match="reserve floor"):
        battery_storage.move(
            ctx_factory("operator"),
            {
                "unit_id": str(row["id"]),
                "at": "2027-05-01T18:00:00Z",
                "energy_tenths": "701",
                "direction": "discharge",
            },
        )
    done = battery_storage.move(
        ctx_factory("operator"),
        {
            "unit_id": str(row["id"]),
            "at": "2027-05-01T18:00:00Z",
            "energy_tenths": "700",
            "direction": "discharge",
        },
    )
    assert done["charge_tenths"] == 100
    with pytest.raises(ValidationError, match="pass usable capacity"):
        battery_storage.move(
            ctx_factory("operator"),
            {
                "unit_id": str(row["id"]),
                "at": "2027-05-01T23:00:00Z",
                "energy_tenths": "901",
                "direction": "charge",
            },
        )


def test_dispatch_promise_and_overlap(ctx_factory: Ctx) -> None:
    row = unit(ctx_factory)
    with pytest.raises(ValidationError, match="above reserve"):
        battery_storage.book_dispatch(
            ctx_factory("manager"),
            {
                "unit_id": str(row["id"]),
                "starts_at": "2027-05-02T17:00:00Z",
                "ends_at": "2027-05-02T19:00:00Z",
                "promised_tenths": "701",
            },
        )
    booked = battery_storage.book_dispatch(
        ctx_factory("manager"),
        {
            "unit_id": str(row["id"]),
            "starts_at": "2027-05-02T17:00:00Z",
            "ends_at": "2027-05-02T19:00:00Z",
            "promised_tenths": "600",
        },
    )
    with pytest.raises(ConflictError, match="overlaps"):
        battery_storage.book_dispatch(
            ctx_factory("manager"),
            {
                "unit_id": str(row["id"]),
                "starts_at": "2027-05-02T18:00:00Z",
                "ends_at": "2027-05-02T20:00:00Z",
                "promised_tenths": "100",
            },
        )
    short = battery_storage.deliver(
        ctx_factory("operator"),
        {"id": str(booked["id"]), "delivered_tenths": "550", "at": "2027-05-02T19:05:00Z"},
    )
    assert short["status"] == "short"


def test_cycle_degradation_and_permissions(ctx_factory: Ctx) -> None:
    row = unit(ctx_factory)
    entry = battery_storage.record_cycle(
        ctx_factory("operator"),
        {
            "unit_id": str(row["id"]),
            "started_at": "2027-05-01T00:00:00Z",
            "ended_at": "2027-05-01T12:00:00Z",
            "energy_in_tenths": "1000",
            "energy_out_tenths": "750",
            "saving_cents": "9000",
        },
    )
    assert entry["efficiency_bps"] == 7500
    assert entry["degraded"] is True
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "battery dispatch")
