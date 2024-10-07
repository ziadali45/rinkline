"""Brine: freeze table, mixing arithmetic, leak accounting."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import brine
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def circuit(ctx: Ctx, strength: str = "350", volume: str = "4000") -> Record:
    return brine.add_circuit(
        ctx("manager"),
        {
            "code": "BR-1",
            "serves": "main sheet",
            "capacity_litres": "5000",
            "volume_litres": volume,
            "strength_tenths_pct": strength,
            "duty_temp_tenths_c": "-120",
        },
    )


def test_freeze_table_interpolation_exact() -> None:
    assert brine.freeze_point_tenths(300) == -147
    assert brine.freeze_point_tenths(325) == -147 + (-193 + 147) * 5 // 10
    assert brine.freeze_point_tenths(500) == -365
    with pytest.raises(ValidationError, match="outside the freeze table"):
        brine.freeze_point_tenths(505)
    assert brine.is_safe(350, -120) is True
    assert brine.is_safe(250, -120) is False


def test_mixed_strength_volume_weighted() -> None:
    # 4000 L at 35.0% plus 500 L neat glycol and 500 L water:
    # (4000*350 + 500*1000) / 5000 = 380 tenths.
    assert brine.mixed_strength_tenths(4000, 350, 500, 500) == 380
    assert brine.mixed_strength_tenths(1000, 300, 0, 1000) == 150


def test_reading_opens_leak_on_big_loss(ctx_factory: Ctx) -> None:
    row = circuit(ctx_factory)
    small = brine.record(
        ctx_factory("operator"),
        {
            "circuit_id": str(row["id"]),
            "recorded_at": "2027-01-05T08:00:00Z",
            "strength_tenths_pct": "345",
            "volume_litres": "3980",
            "temp_tenths_c": "-80",
        },
    )
    assert small["leak_opened"] is False
    assert small["safe"] is True
    big = brine.record(
        ctx_factory("operator"),
        {
            "circuit_id": str(row["id"]),
            "recorded_at": "2027-01-06T08:00:00Z",
            "strength_tenths_pct": "340",
            "volume_litres": "3800",
            "temp_tenths_c": "-80",
        },
    )
    assert big["leak_opened"] is True
    closed = brine.close_leak(
        ctx_factory("manager"),
        {
            "id": str(big["leak_id"]),
            "closed_at": "2027-01-07T08:00:00Z",
            "resolution": "valve gland repacked",
        },
    )
    assert closed["status"] == "closed"


def test_topup_capacity_and_strength(ctx_factory: Ctx) -> None:
    row = circuit(ctx_factory, volume="4900")
    with pytest.raises(ValidationError, match="passes circuit capacity"):
        brine.topup(
            ctx_factory("operator"),
            {
                "circuit_id": str(row["id"]),
                "topped_at": "2027-01-05T09:00:00Z",
                "glycol_litres": "200",
            },
        )
    done = brine.topup(
        ctx_factory("operator"),
        {
            "circuit_id": str(row["id"]),
            "topped_at": "2027-01-05T09:00:00Z",
            "glycol_litres": "100",
            "cost_cents": "4500",
        },
    )
    assert done["predicted_strength_tenths_pct"] == (4900 * 350 + 100 * 1000) // 5000


def test_alerts_summary_and_permissions(ctx_factory: Ctx) -> None:
    circuit(ctx_factory, strength="220")
    alerts = brine.alerts(ctx_factory("viewer"), {})
    assert [row["code"] for row in alerts] == ["BR-1"]
    report = brine.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert report["unsafe_circuits"] == 1
    assert report["circuits"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "brine circuit-add")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "brine record")
