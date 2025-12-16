"""Per-slice tests for lone_working, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import lone_working
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_lone_working_intervals_lateness_and_second_contact() -> None:
    assert lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 60) == 8
    assert lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 90) == 5
    with pytest.raises(ValidationError, match="interval_minutes must be 15-240"):
        lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 14)
    # Fifteen minutes of grace is not late; sixteen is.
    assert lone_working.is_late("2027-01-10T23:00:00Z", "2027-01-10T23:15:00Z") is False
    assert lone_working.is_late("2027-01-10T23:00:00Z", "2027-01-10T23:16:00Z") is True


def test_lone_shift_escalation_blocks_close_until_acknowledged(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ValidationError, match="needs a named second_contact"):
        lone_working.plan_shift(
            store,
            "Night Ned",
            "ammonia_plant",
            "2027-01-10T22:00:00Z",
            "2027-01-11T06:00:00Z",
            60,
            "",
        )
    shift = lone_working.plan_shift(
        store,
        "Night Ned",
        "ammonia_plant",
        "2027-01-10T22:00:00Z",
        "2027-01-11T06:00:00Z",
        60,
        "Supervisor Sue",
    )
    assert shift["checkins_due"] == 8
    sid = int(shift["id"])
    lone_working.start_shift(store, sid, "2027-01-10T22:00:00Z")
    on_time = lone_working.check_in(
        store, sid, "2027-01-10T23:00:00Z", "2027-01-10T23:10:00Z", "plant normal"
    )
    assert on_time["late"] is False
    overdue = lone_working.overdue_shifts(store, datetime(2027, 1, 11, 0, 40, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["next_due_at"] == "2027-01-11T00:10:00Z"
    assert overdue[0]["minutes_overdue"] == 30
    late = lone_working.check_in(
        store, sid, "2027-01-11T00:10:00Z", "2027-01-11T00:41:00Z", "radio flat"
    )
    assert late["late"] is True
    escalation = lone_working.raise_escalation(
        store, sid, "2027-01-11T01:00:00Z", "missed check-in"
    )
    assert store.get("lone_shifts", sid)["status"] == "escalated"
    with pytest.raises(ConflictError, match="unacknowledged escalation"):
        lone_working.close_shift(store, sid, "2027-01-11T06:00:00Z")
    acked = lone_working.acknowledge_escalation(
        store, int(escalation["id"]), "Supervisor Sue", "2027-01-11T01:20:00Z"
    )
    assert acked["acknowledged_by"] == "Supervisor Sue"
    assert store.get("lone_shifts", sid)["status"] == "active"
    closed = lone_working.close_shift(store, sid, "2027-01-11T06:00:00Z")
    assert closed["status"] == "closed"
    summary = lone_working.lone_summary(store, JAN, FEB)
    assert summary["checkins"] == 2
    assert summary["checkins_late"] == 1
    assert summary["escalations"] == 1
    assert summary["escalations_open"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lonework shifts")
    require_permission(ctx_factory("operator").actor, "lonework checkin")
