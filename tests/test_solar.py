"""Solar: flow balance, yield flags, cleanings, export earnings.

Exact tenths and exact cents are asserted throughout; the
service layer is called with typed values so the arithmetic
cannot hide behind argument parsing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import solar
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def string_row(ctx: Ctx, code: str = "PV-A") -> Record:
    return solar.add_string(
        ctx("manager"),
        {
            "code": code,
            "orientation": "south",
            "panels": "120",
            "capacity_kw_tenths": "500",
            "installed_at": "2026-06-01T00:00:00Z",
        },
    )


def reading(ctx: Ctx, **over: str) -> Record:
    values = {
        "recorded_at": "2027-06-01T00:00:00Z",
        "meter_tenths": "10000",
        "generated_tenths": "2000",
        "imported_tenths": "500",
        "consumed_tenths": "2100",
        "exported_tenths": "400",
    }
    values.update(over)
    return solar.record_reading(ctx("operator"), values)


def test_yield_and_export_arithmetic_exact() -> None:
    assert solar.expected_yield_tenths(500, 45) == 2250
    assert solar.expected_yield_tenths(500, 0) == 0
    assert solar.is_low_yield(1124, 2250) is True
    assert solar.is_low_yield(1125, 2250) is False
    assert solar.is_low_yield(0, 0) is False
    assert solar.export_value_cents(105, 8) == 84
    assert solar.export_value_cents(106, 8) == 85
    with pytest.raises(ValidationError, match="must be positive"):
        solar.expected_yield_tenths(0, 45)


def test_soiling_loss_and_cleaning_due_arithmetic() -> None:
    assert solar.soiling_loss_tenths(500, 20) == 500
    assert solar.soiling_loss_tenths(500, 2) == 50
    assert solar.soiling_loss_tenths(500, 0) == 0
    with pytest.raises(ValidationError, match="0-100"):
        solar.soiling_loss_tenths(500, 101)
    assert solar.cleaning_due_at("2026-06-01T00:00:00Z", None) == "2026-11-28T00:00:00Z"
    assert (
        solar.cleaning_due_at("2026-06-01T00:00:00Z", "2027-01-15T00:00:00Z")
        == "2027-07-14T00:00:00Z"
    )


def test_flows_must_balance_and_meter_only_moves_forward(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="must balance"):
        reading(ctx_factory, consumed_tenths="2000")
    row = reading(ctx_factory)
    assert row["generated_tenths"] == 2000
    assert row["feed_in_cents_per_kwh"] == 8
    with pytest.raises(ValidationError, match="meter went backwards"):
        reading(
            ctx_factory,
            recorded_at="2027-06-02T00:00:00Z",
            meter_tenths="9999",
            generated_tenths="100",
            imported_tenths="0",
            consumed_tenths="100",
            exported_tenths="0",
        )
    with pytest.raises(ValidationError, match="export cannot pass"):
        reading(
            ctx_factory,
            recorded_at="2027-06-03T00:00:00Z",
            meter_tenths="10100",
            generated_tenths="100",
            imported_tenths="500",
            consumed_tenths="400",
            exported_tenths="200",
        )


def test_inspection_flags_low_yield_with_percent(ctx_factory: Ctx) -> None:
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
    assert entry["yield_pct_of_expected"] == 40
    solar.fault(ctx_factory("operator"), {"id": str(row["id"]), "at": "2027-06-16T09:00:00Z"})
    restored = solar.restore(
        ctx_factory("manager"), {"id": str(row["id"]), "at": "2027-06-20T09:00:00Z"}
    )
    assert restored["status"] == "generating"


def test_cleaning_recovers_yield_and_cannot_dirty_panels(ctx_factory: Ctx) -> None:
    row = string_row(ctx_factory)
    entry = solar.clean(
        ctx_factory("operator"),
        {
            "string_id": str(row["id"]),
            "cleaned_at": "2027-06-18T07:00:00Z",
            "method": "water",
            "soiling_pct_before": "20",
            "soiling_pct_after": "2",
            "cost_cents": "45000",
        },
    )
    assert entry["recovered_tenths_per_day"] == 450
    assert entry["cleaned_by"] == "operator-one"
    with pytest.raises(ValidationError, match="dirtier"):
        solar.clean(
            ctx_factory("operator"),
            {
                "string_id": str(row["id"]),
                "cleaned_at": "2027-06-19T07:00:00Z",
                "method": "brush",
                "soiling_pct_before": "2",
                "soiling_pct_after": "9",
            },
        )


def test_cleaning_due_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = string_row(ctx_factory)
    due = solar.cleaning_due(store, datetime(2027, 1, 1, tzinfo=UTC))
    assert len(due) == 1
    assert due[0]["code"] == "PV-A"
    assert due[0]["days_overdue"] == 34
    solar.clean(
        ctx_factory("operator"),
        {
            "string_id": str(row["id"]),
            "cleaned_at": "2027-01-02T07:00:00Z",
            "method": "robot",
            "soiling_pct_before": "15",
            "soiling_pct_after": "1",
            "cost_cents": "30000",
        },
    )
    assert solar.cleaning_due(store, datetime(2027, 1, 3, tzinfo=UTC)) == []
    reading(ctx_factory)
    report = solar.solar_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 7, 1, tzinfo=UTC)
    )
    assert report["generated_kwh_tenths"] == 2000
    assert report["self_consumed_kwh_tenths"] == 1600
    assert report["self_consumption_pct"] == 80
    assert report["export_value_cents"] == 320
    assert report["cleanings"] == 1
    assert report["cleaning_cost_cents"] == 30000


def test_sensitive_solar_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("solar summary", "solar cleanings", "solar cleaning-due", "solar restore"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("operator").actor, "solar clean")
    require_permission(ctx_factory("viewer").actor, "solar strings")
