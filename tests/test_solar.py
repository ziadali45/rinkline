"""Solar: flow balance, yield flags, export earnings."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import solar
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def string_row(ctx: Ctx) -> Record:
    return solar.add_string(
        ctx("manager"),
        {
            "code": "PV-A",
            "orientation": "south",
            "panels": "120",
            "capacity_kw_tenths": "500",
            "installed_at": "2026-06-01T00:00:00Z",
        },
    )


def test_yield_and_export_arithmetic() -> None:
    assert solar.expected_yield_tenths(500, 45) == 2250
    assert solar.is_low_yield(1124, 2250) is True
    assert solar.is_low_yield(1125, 2250) is False
    assert solar.export_value_cents(105, 8) == 84


def test_flows_must_balance(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="must balance"):
        solar.record_reading(
            ctx_factory("operator"),
            {
                "recorded_at": "2027-06-01T00:00:00Z",
                "meter_tenths": "10000",
                "generated_tenths": "2000",
                "imported_tenths": "500",
                "consumed_tenths": "2000",
                "exported_tenths": "400",
            },
        )
    row = solar.record_reading(
        ctx_factory("operator"),
        {
            "recorded_at": "2027-06-01T00:00:00Z",
            "meter_tenths": "10000",
            "generated_tenths": "2000",
            "imported_tenths": "500",
            "consumed_tenths": "2100",
            "exported_tenths": "400",
        },
    )
    assert row["generated_tenths"] == 2000
    with pytest.raises(ValidationError, match="meter went backwards"):
        solar.record_reading(
            ctx_factory("operator"),
            {
                "recorded_at": "2027-06-02T00:00:00Z",
                "meter_tenths": "9999",
                "generated_tenths": "100",
                "imported_tenths": "0",
                "consumed_tenths": "100",
                "exported_tenths": "0",
            },
        )


def test_inspection_flags_low_yield(ctx_factory: Ctx) -> None:
    row = string_row(ctx_factory)
    entry = solar.inspect(
        ctx_factory("manager"),
        {
            "string_id": str(row["id"]),
            "inspected_at": "2027-06-15T10:00:00Z",
            "inspector": "roof team",
            "yield_tenths": "900",
            "peak_sun_hours_tenths": "45",
            "finding": "soiling",
        },
    )
    assert entry["expected_yield_tenths"] == 2250
    assert entry["low_yield"] is True
    solar.fault(ctx_factory("operator"), {"id": str(row["id"]), "at": "2027-06-16T09:00:00Z"})
    restored = solar.restore(
        ctx_factory("manager"), {"id": str(row["id"]), "at": "2027-06-20T09:00:00Z"}
    )
    assert restored["status"] == "generating"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "solar summary")
