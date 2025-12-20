"""Per-slice tests for standby_generator, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import standby_generator
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_generator_load_runtime_and_fuel_arithmetic() -> None:
    assert standby_generator.load_bps(200, 150) == 7500
    assert standby_generator.test_passes(200, 150, 30) is True
    assert standby_generator.test_passes(200, 149, 30) is False
    assert standby_generator.test_passes(200, 200, 29) is False
    # 400 litres at 25.0 litres an hour is sixteen hours exactly.
    assert standby_generator.runtime_minutes(400, 250) == 960
    assert standby_generator.runtime_minutes(0, 250) == 0
    with pytest.raises(ValidationError, match="must be positive"):
        standby_generator.runtime_minutes(400, 0)


def test_generator_failed_test_faults_and_hours_never_reverse(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ValidationError, match="passes tank capacity"):
        standby_generator.register_generator(store, "GEN-1", 200, "diesel", 500, 501, 250)
    gen = standby_generator.register_generator(store, "GEN-1", 200, "diesel", 500, 400, 250)
    gid = int(gen["id"])
    assert gen["runtime_minutes"] == 960
    weak = standby_generator.load_test(
        store, gid, "2027-01-10T09:00:00Z", 100, 30, 120, "operator-one"
    )
    assert weak["passed"] == 0
    assert weak["load_bps"] == 5000
    assert weak["generator_status"] == "faulted"
    with pytest.raises(ConflictError, match="meter does not run backwards"):
        standby_generator.load_test(
            store, gid, "2027-01-11T09:00:00Z", 180, 30, 119, "operator-one"
        )
    strong = standby_generator.load_test(
        store, gid, "2027-01-11T09:00:00Z", 180, 45, 121, "operator-one"
    )
    assert strong["passed"] == 1
    assert strong["generator_status"] == "ready"
    with pytest.raises(ConflictError, match="past the 500 litre tank"):
        standby_generator.deliver_fuel(store, gid, "2027-01-12T09:00:00Z", 101, 15_000, "FuelCo")
    delivery = standby_generator.deliver_fuel(
        store, gid, "2027-01-12T09:00:00Z", 100, 15_000, "FuelCo"
    )
    assert delivery["fuel_litres"] == 500
    assert delivery["runtime_minutes"] == 1200
    service = standby_generator.service_generator(
        store, gid, "2027-01-13T09:00:00Z", 125, "Oil and filters", 32_000
    )
    assert service["next_service_hours"] == 375
    position = standby_generator.generator_position(store, gid)
    assert position["running_hours"] == 125
    assert position["latest_test_passed"] == 1
    summary = standby_generator.generator_summary(store, JAN, FEB)
    assert summary["load_tests"] == 2
    assert summary["load_tests_failed"] == 1
    assert summary["fuel_cost_cents"] == 15_000
    assert summary["service_cost_cents"] == 32_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "generator fuel")
    require_permission(ctx_factory("viewer").actor, "generator sets")
