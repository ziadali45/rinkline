"""Ice sculpture: block pricing, carving, melt retirement."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import ice_sculpture
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_sculpture_pricing_carve_time_and_melt_arithmetic() -> None:
    assert ice_sculpture.block_price_cents("clear", 100) == 14_000
    assert ice_sculpture.block_price_cents("snow", 100) == 6_000
    # Fine detail adds three quarters of the block price again.
    assert ice_sculpture.commission_cents("clear", 100, "fine") == 24_500
    assert ice_sculpture.commission_cents("clear", 100, "rough") == 14_000
    assert ice_sculpture.carve_minutes(100, "standard") == 500
    # At -2.0 C nothing melts; at 8.0 C, 100 tenths of warmth.
    assert ice_sculpture.expected_melt_grams(-20, 50, 10) == 0
    assert ice_sculpture.expected_melt_grams(80, 50, 10) == 5_000
    assert ice_sculpture.loss_bp(100, 55) == 4_500
    assert ice_sculpture.loss_bp(100, 54) == 4_600
    with pytest.raises(ValidationError, match="kind must be one of"):
        ice_sculpture.block_price_cents("glass", 10)
    with pytest.raises(ValidationError, match="between zero"):
        ice_sculpture.loss_bp(100, 101)


def test_sculpture_lifecycle_and_melt_retirement(ctx_factory: Ctx, store: Store) -> None:
    block = ice_sculpture.buy_block(store, "ICE-1", "blue", 80)
    bid = int(block["id"])
    assert block["price_cents"] == 15_200
    piece = ice_sculpture.start_sculpture(
        store, bid, "Owl", "Ana Berg", "standard", "2027-01-05T09:00:00Z"
    )
    pid = int(piece["id"])
    assert piece["commission_cents"] == 19_000
    assert piece["carve_minutes"] == 400
    assert store.get("sculpture_blocks", bid)["status"] == "carving"
    with pytest.raises(ConflictError, match="sculpture block"):
        ice_sculpture.start_sculpture(
            store, bid, "Fox", "Ana Berg", "rough", "2027-01-05T10:00:00Z"
        )
    shown = ice_sculpture.finish_sculpture(store, pid, "2027-01-06T09:00:00Z")
    assert shown["status"] == "displayed"
    # Exactly at the 45 percent ceiling the piece still stands.
    check = ice_sculpture.record_melt_check(store, pid, "2027-01-10T09:00:00Z", 44)
    assert check["loss_bp"] == 4_500
    assert check["retired"] is False
    # One kilogram past it, the same weighing retires the piece.
    final = ice_sculpture.record_melt_check(store, pid, "2027-01-12T09:00:00Z", 43)
    assert final["loss_bp"] == 4_625
    assert final["retired"] is True
    assert store.get("ice_sculptures", pid)["status"] == "retired"
    assert store.get("sculpture_blocks", bid)["status"] == "spent"
    summary = ice_sculpture.sculpture_summary(store, JAN, FEB)
    assert summary["started"] == 1
    assert summary["commission_cents"] == 19_000
    assert summary["melt_checks"] == 2
    assert summary["retiring_checks"] == 1
    assert summary["block_spend_cents"] == 15_200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "sculptures block-add")
    require_permission(ctx_factory("viewer").actor, "sculptures quote")
    require_permission(ctx_factory("operator").actor, "sculptures melt-check")
