"""Per-slice tests for bench_gates, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import bench_gates
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_bench_latch_grease_and_bottle_arithmetic() -> None:
    assert bench_gates.latch_ok(8) is True
    assert bench_gates.latch_ok(7) is False
    with pytest.raises(ValidationError, match="between 0 and 60"):
        bench_gates.latch_ok(61)
    assert bench_gates.grease_due_at("2027-01-01T09:00:00Z") == "2027-04-01T09:00:00Z"
    assert bench_gates.bottles_missing(25, 20) == 5
    with pytest.raises(ValidationError, match="present cannot pass slots"):
        bench_gates.bottles_missing(25, 26)


def test_bench_gate_chains_allocation_capacity_and_grease_due(
    ctx_factory: Ctx, store: Store
) -> None:
    bench = bench_gates.add_bench(store, "BENCH-H", "home", 20, 25, "2026-10-01T09:00:00Z")
    bid = int(bench["id"])
    assert bench["grease_due_at"] == "2026-12-30T09:00:00Z"
    overdue = bench_gates.grease_overdue(store, datetime(2027, 1, 10, tzinfo=UTC))
    assert overdue == [
        {"code": "BENCH-H", "grease_due_at": "2026-12-30T09:00:00Z", "days_overdue": 10}
    ]
    greased = bench_gates.grease_hinges(store, bid, "2027-01-10T09:00:00Z")
    assert greased["grease_due_at"] == "2027-04-10T09:00:00Z"
    failed = bench_gates.check_gate(store, bid, "2027-01-16T18:00:00Z", 5, "Checker Cyd")
    assert failed["passed"] == 0
    assert store.get("team_benches", bid)["status"] == "gate_chained"
    with pytest.raises(ConflictError, match="is gate_chained"):
        bench_gates.allocate_bench(store, bid, "Derby", 18, 20, "2027-01-16T18:30:00Z")
    bench_gates.record_repair(store, bid, "2027-01-16T18:40:00Z", "New latch", 8_500)
    assert store.get("team_benches", bid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="roster 21 passes bench BENCH-H capacity 20"):
        bench_gates.allocate_bench(store, bid, "Derby", 21, 20, "2027-01-16T18:45:00Z")
    allocated = bench_gates.allocate_bench(store, bid, "Derby", 18, 20, "2027-01-16T18:45:00Z")
    assert allocated["seats_spare"] == 2
    assert allocated["bottles_missing"] == 5
    passed = bench_gates.check_gate(store, bid, "2027-01-17T18:00:00Z", 12, "Checker Cyd")
    assert passed["passed"] == 1
    summary = bench_gates.bench_summary(store, JAN, FEB)
    assert summary["gate_checks"] == 2
    assert summary["gate_failures"] == 1
    assert summary["players_seated"] == 18
    assert summary["repair_cost_cents"] == 8_500
    assert summary["gates_chained"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "benches repair")
    require_permission(ctx_factory("viewer").actor, "benches list")
