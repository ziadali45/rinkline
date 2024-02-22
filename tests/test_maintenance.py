"""Maintenance slice: SLA due dates, escalation, recurrence chain."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import maintenance
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "title": "Replace brine pump seal",
        "area": "plant",
        "priority": "normal",
        "reported_at": "2027-01-01T08:00:00Z",
        "estimated_minutes": "90",
    }
    args.update(overrides)
    return maintenance.add_task(ctx("operator"), args)


def test_sla_due_dates_exact(ctx_factory: Ctx) -> None:
    assert add(ctx_factory, priority="critical")["due_at"] == "2027-01-01T12:00:00Z"
    assert add(ctx_factory, priority="high")["due_at"] == "2027-01-02T08:00:00Z"
    assert add(ctx_factory)["due_at"] == "2027-01-04T08:00:00Z"
    assert add(ctx_factory, priority="low")["due_at"] == "2027-01-08T08:00:00Z"
    assert maintenance.due_for("critical", "2027-01-01T08:00:00Z") == "2027-01-01T12:00:00Z"


def test_critical_due_cannot_be_pushed_out(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="due within 4 hours"):
        add(ctx_factory, priority="critical", due_at="2027-01-03T08:00:00Z")
    sooner = add(ctx_factory, priority="critical", due_at="2027-01-01T10:00:00Z")
    assert sooner["due_at"] == "2027-01-01T10:00:00Z"


def test_escalation_levels(ctx_factory: Ctx) -> None:
    normal = add(ctx_factory)  # due 2027-01-04T08:00, SLA 72h
    level = maintenance.escalation_level
    assert level(normal, "2027-01-04T08:00:00Z") == "none"
    assert level(normal, "2027-01-05T08:00:00Z") == "watch"
    assert level(normal, "2027-01-10T08:00:00Z") == "escalate"  # 144h = 2x SLA
    assert level(normal, "2027-01-20T08:00:00Z") == "page"  # beyond 4x SLA
    critical = add(ctx_factory, priority="critical", title="Plant trip")
    assert level(critical, "2027-01-01T12:00:01Z") == "page"


def test_overdue_sorted_worst_first(ctx_factory: Ctx) -> None:
    add(ctx_factory, title="Watch me")
    add(ctx_factory, title="Page me", priority="critical")
    rows = maintenance.overdue(ctx_factory("manager"), {"at": "2027-01-05T09:00:00Z"})
    assert [(row["title"], row["escalation"]) for row in rows] == [
        ("Page me", "page"),
        ("Watch me", "watch"),
    ]


def test_recurrence_schedules_next_occurrence(ctx_factory: Ctx) -> None:
    task = add(ctx_factory, title="Weekly ice paint check", recurrence_days="7", assigned_to="ola")
    done = maintenance.complete_task(
        ctx_factory("operator"),
        {
            "id": str(task["id"]),
            "completed_at": "2027-01-02T10:00:00Z",
            "actual_minutes": "60",
        },
    )
    assert done["status"] == "done"
    assert done["variance_minutes"] == -30
    assert done["next_task_id"] != task["id"]
    # Next reported 2027-01-09T10:00, normal SLA 72h -> due 2027-01-12T10:00.
    assert done["next_due_at"] == "2027-01-12T10:00:00Z"
    listed = maintenance.list_tasks(ctx_factory("viewer"), {"status": "open"})
    assert [row["id"] for row in listed] == [done["next_task_id"]]
    assert listed[0]["assigned_to"] == "ola"


def test_critical_cannot_be_cancelled(ctx_factory: Ctx) -> None:
    critical = add(ctx_factory, priority="critical")
    with pytest.raises(ConflictError, match="cannot be cancelled"):
        maintenance.cancel_task(ctx_factory("manager"), {"id": str(critical["id"])})
    normal = add(ctx_factory)
    cancelled = maintenance.cancel_task(ctx_factory("manager"), {"id": str(normal["id"])})
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValidationError, match="before reported_at"):
        maintenance.complete_task(
            ctx_factory("operator"),
            {
                "id": str(critical["id"]),
                "completed_at": "2026-12-31T08:00:00Z",
                "actual_minutes": "30",
            },
        )
