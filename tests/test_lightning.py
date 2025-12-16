"""Per-slice tests for lightning, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import lightning
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_lightning_earth_area_and_surge_boundaries() -> None:
    assert lightning.earth_passes(100) is True
    assert lightning.earth_passes(101) is False
    # Pi r squared with pi as 3.1416: 45 m guards 6361 whole m2.
    assert lightning.protected_area_m2(45) == 6361
    assert lightning.protected_area_m2(20) == 1256
    with pytest.raises(ValidationError, match="radius_m must be one of"):
        lightning.protected_area_m2(25)
    assert lightning.surge_survives(50, 50) is True
    assert lightning.surge_survives(50, 51) is False
    with pytest.raises(ValidationError, match="rating_ka must be one of"):
        lightning.surge_survives(75, 10)


def test_lightning_failed_earth_strike_and_repair_cycle(ctx_factory: Ctx, store: Store) -> None:
    terminal = lightning.add_terminal(store, "LT-1", "main_hall", 45)
    tid = int(terminal["id"])
    failed = lightning.test_earth(store, tid, "2027-01-10T09:00:00Z", 140, "Tester Tess")
    assert failed["passed"] == 0
    assert failed["limit_tenths_ohm"] == 100
    assert store.get("lightning_terminals", tid)["status"] == "inspection_due"
    passed = lightning.test_earth(store, tid, "2027-01-12T09:00:00Z", 85, "Tester Tess")
    assert passed["passed"] == 1
    assert store.get("lightning_terminals", tid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="counter must move forward"):
        lightning.record_strike(store, tid, "2027-01-15T03:00:00Z", 0, 50, 30)
    strike = lightning.record_strike(store, tid, "2027-01-15T03:00:00Z", 2, 50, 30)
    assert strike["new_strikes"] == 2
    assert strike["surge_survived"] is True
    assert store.get("lightning_terminals", tid)["status"] == "inspection_due"
    inspected = lightning.inspect_strike(store, int(strike["id"]), "2027-01-15T09:00:00Z")
    assert inspected["terminal_status"] == "in_service"
    # A strike past the surge rating damages the terminal outright.
    big = lightning.record_strike(store, tid, "2027-01-20T03:00:00Z", 3, 50, 80)
    assert big["surge_survived"] is False
    assert store.get("lightning_terminals", tid)["status"] == "damaged"
    lightning.record_repair(store, tid, "2027-01-21T09:00:00Z", "New surge unit", 45_000)
    assert store.get("lightning_terminals", tid)["status"] == "in_service"
    summary = lightning.lightning_summary(store, JAN, FEB)
    assert summary["earth_tests"] == 2
    assert summary["earth_failures"] == 1
    assert summary["strikes"] == 2
    assert summary["strikes_uninspected"] == 1
    assert summary["repair_cost_cents"] == 45_000
    assert summary["total_strike_counter"] == 3
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lightning repair")
    require_permission(ctx_factory("viewer").actor, "lightning terminals")
