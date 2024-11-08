"""Turnstiles: counter deltas, closures, admission reconciliation.

Counters, variances, and throughput are asserted exactly; a
reading inside a closure window must be refused, not counted.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import turnstiles
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def lane(ctx: Ctx, code: str = "T-1") -> Record:
    return turnstiles.add_lane(
        ctx("manager"), {"code": code, "location": "main entrance", "kind": "bidirectional"}
    )


def reading(ctx: Ctx, row: Record, at: str, counter: str, direction: str = "entry") -> Record:
    return turnstiles.record_reading(
        ctx("operator"),
        {
            "lane_id": str(row["id"]),
            "recorded_at": at,
            "counter": counter,
            "direction": direction,
        },
    )


def closure(ctx: Ctx, row: Record, starts: str, ends: str) -> Record:
    return turnstiles.add_closure(
        ctx("manager"),
        {
            "lane_id": str(row["id"]),
            "starts_at": starts,
            "ends_at": ends,
            "reason": "maintenance",
        },
    )


def test_variance_and_throughput_arithmetic() -> None:
    assert turnstiles.variance_pct(1020, 1000) == 2
    assert turnstiles.variance_pct(950, 1000) == -5
    assert turnstiles.variance_pct(1000, 1000) == 0
    assert turnstiles.occupancy(500, 450) == 50
    assert turnstiles.occupancy(450, 500) == -50
    start = datetime(2027, 5, 1, 9, tzinfo=UTC)
    end = datetime(2027, 5, 1, 12, tzinfo=UTC)
    assert turnstiles.throughput_per_hour(600, start, end) == 200
    with pytest.raises(ValidationError, match="at least 1 to reconcile"):
        turnstiles.variance_pct(10, 0)


def test_counter_never_goes_backwards(ctx_factory: Ctx) -> None:
    row = lane(ctx_factory)
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "1000")
    with pytest.raises(ValidationError, match="went backwards"):
        reading(ctx_factory, row, "2027-05-01T10:00:00Z", "999")
    reset = turnstiles.reset(
        ctx_factory("manager"),
        {
            "lane_id": str(row["id"]),
            "reset_at": "2027-05-01T10:05:00Z",
            "counter_before": "1000",
            "reason": "counter replaced",
        },
    )
    assert reset["reset_by"] == "manager-one"


def test_reading_inside_closure_is_refused(ctx_factory: Ctx) -> None:
    row = lane(ctx_factory)
    closure(ctx_factory, row, "2027-05-01T10:00:00Z", "2027-05-01T12:00:00Z")
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "1000")
    with pytest.raises(ConflictError, match="is closed at that time"):
        reading(ctx_factory, row, "2027-05-01T11:00:00Z", "1010")
    after = reading(ctx_factory, row, "2027-05-01T12:00:00Z", "1010")
    assert after["counter"] == 1010
    with pytest.raises(ConflictError, match="overlaps another closure"):
        closure(ctx_factory, row, "2027-05-01T11:30:00Z", "2027-05-01T13:00:00Z")


def test_cancelled_closure_no_longer_blocks_readings(ctx_factory: Ctx) -> None:
    row = lane(ctx_factory)
    planned = closure(ctx_factory, row, "2027-05-01T10:00:00Z", "2027-05-01T12:00:00Z")
    cancelled = turnstiles.cancel_closure(
        ctx_factory("manager"), {"id": str(planned["id"]), "at": "2027-05-01T09:30:00Z"}
    )
    assert cancelled["status"] == "cancelled"
    entry = reading(ctx_factory, row, "2027-05-01T11:00:00Z", "1000")
    assert entry["counter"] == 1000


def test_reconcile_flags_variance_and_occupancy_fault(ctx_factory: Ctx, store: Store) -> None:
    row = lane(ctx_factory)
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "1000")
    reading(ctx_factory, row, "2027-05-01T12:00:00Z", "1600")
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "200", direction="exit")
    reading(ctx_factory, row, "2027-05-01T12:00:00Z", "900", direction="exit")
    report = turnstiles.reconcile_counts(
        store, datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 5, 2, tzinfo=UTC), 500
    )
    assert report["counted_entries"] == 600
    assert report["counted_exits"] == 700
    assert report["occupancy"] == -100
    assert report["occupancy_fault"] is True
    assert report["variance_pct"] == 20
    assert report["flagged"] is True
    assert report["entries_per_hour"] == 25


def test_summary_flags_alarm_lanes_and_closure_minutes(ctx_factory: Ctx, store: Store) -> None:
    row = lane(ctx_factory)
    for hour in ("09:10", "09:20", "09:30"):
        turnstiles.record_alarm(
            ctx_factory("operator"),
            {"lane_id": str(row["id"]), "alarmed_at": f"2027-05-01T{hour}:00Z", "kind": "tailgate"},
        )
    closure(ctx_factory, row, "2027-05-01T13:00:00Z", "2027-05-01T14:30:00Z")
    report = turnstiles.lane_summary(
        store, datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 5, 2, tzinfo=UTC)
    )
    assert report["alarms"] == 3
    assert report["flagged_lanes"] == ["T-1"]
    assert report["alarms_by_kind"]["tailgate"] == 3
    assert report["alarms_by_kind"]["jam"] == 0
    assert report["closure_minutes"] == 90
    assert report["lanes_in_service"] == 1


def test_sensitive_turnstile_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("turnstiles reconcile", "turnstiles closures", "turnstiles closure-add"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "turnstiles lanes")
    require_permission(ctx_factory("operator").actor, "turnstiles alarm")
