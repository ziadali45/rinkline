"""Lifts: examination clocks, category A stops, drills, entrapments.

Minutes, kilograms, and due dates are asserted exactly; a drill
verdict is computed from its instants, never typed by the crew.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import lifts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def lift(ctx: Ctx) -> Record:
    return lifts.add_lift(
        ctx("manager"),
        {"code": "LIFT-1", "location": "lobby", "rated_load_kg": "630", "floors": "3"},
    )


def examine(ctx: Ctx, row: Record, verdict: str = "fit_with_defects") -> Record:
    return lifts.examine(
        ctx("manager"),
        {
            "lift_id": str(row["id"]),
            "examined_at": "2027-01-05T09:00:00Z",
            "examiner": "insurer engineer",
            "verdict": verdict,
        },
    )


def test_exam_drill_and_release_arithmetic() -> None:
    assert lifts.exam_due("2027-01-01T00:00:00Z") == "2027-07-02T00:00:00Z"
    assert lifts.drill_due("2027-01-01T00:00:00Z") == "2027-07-02T00:00:00Z"
    assert lifts.release_minutes("2027-01-01T10:00:00Z", "2027-01-01T11:15:00Z") == 75
    assert lifts.release_minutes("2027-01-01T10:00:00Z", "2027-01-01T10:00:00Z") == 0
    assert lifts.load_headroom_kg(630, 631) == -1
    assert lifts.load_headroom_kg(630, 400) == 230
    with pytest.raises(ValidationError, match="before alarm"):
        lifts.release_minutes("2027-01-01T11:00:00Z", "2027-01-01T10:00:00Z")


def test_category_a_stops_and_remedy_returns(ctx_factory: Ctx, store: Store) -> None:
    row = lift(ctx_factory)
    entry = examine(ctx_factory, row)
    assert entry["next_exam_at"] == "2027-07-06T09:00:00Z"
    defect = lifts.defect(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "found_at": "2027-01-05T10:00:00Z",
            "category": "a",
            "description": "door interlock fault",
        },
    )
    assert defect["lift_stopped"] is True
    assert store.get("lifts", int(row["id"]))["status"] == "stopped"
    remedied = lifts.remedy(
        ctx_factory("manager"), {"id": str(defect["id"]), "remedied_at": "2027-01-06T09:00:00Z"}
    )
    assert remedied["lift_returned"] is True
    assert store.get("lifts", int(row["id"]))["status"] == "in_service"


def test_category_b_needs_remedy_date(ctx_factory: Ctx) -> None:
    row = lift(ctx_factory)
    with pytest.raises(ValidationError, match="category B defects need"):
        lifts.defect(
            ctx_factory("manager"),
            {
                "lift_id": str(row["id"]),
                "found_at": "2027-01-05T10:00:00Z",
                "category": "b",
                "description": "worn guide shoes",
            },
        )
    defect = lifts.defect(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "found_at": "2027-01-05T10:00:00Z",
            "category": "b",
            "description": "worn guide shoes",
            "remedy_by": "2027-02-05T10:00:00Z",
        },
    )
    assert defect["lift_stopped"] is False


def test_unfit_examination_stops_lift(ctx_factory: Ctx, store: Store) -> None:
    row = lift(ctx_factory)
    examine(ctx_factory, row, verdict="unfit")
    assert store.get("lifts", int(row["id"]))["status"] == "stopped"
    overdue = lifts.overdue_lifts(store, datetime(2027, 8, 1, tzinfo=UTC))
    assert overdue[0]["code"] == "LIFT-1"
    assert overdue[0]["days_overdue"] == 25


def test_entrapment_and_load_check(ctx_factory: Ctx) -> None:
    row = lift(ctx_factory)
    entry = lifts.entrapment(
        ctx_factory("operator"),
        {
            "lift_id": str(row["id"]),
            "alarm_at": "2027-02-01T18:00:00Z",
            "released_at": "2027-02-01T19:20:00Z",
            "passengers": "4",
        },
    )
    assert entry["release_minutes"] == 80
    assert entry["over_target"] is True
    check = lifts.load_check(ctx_factory("viewer"), {"lift_id": str(row["id"]), "load_kg": "631"})
    assert check["fits"] is False
    assert check["headroom_kg"] == -1


def test_rescue_drill_verdict_and_overdue(ctx_factory: Ctx, store: Store) -> None:
    row = lift(ctx_factory)
    overdue = lifts.drill_overdue(store, datetime(2027, 2, 1, tzinfo=UTC))
    assert overdue[0]["code"] == "LIFT-1"
    assert overdue[0]["last_drilled_at"] is None
    drill = lifts.drill(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "drilled_at": "2027-02-02T09:00:00Z",
            "scenario": "power_loss",
            "alarm_at": "2027-02-02T09:05:00Z",
            "released_at": "2027-02-02T09:50:00Z",
            "crew": "3",
        },
    )
    assert drill["release_minutes"] == 45
    assert drill["verdict"] == "pass"
    assert drill["next_drill_due_at"] == "2027-08-03T09:00:00Z"
    assert lifts.drill_overdue(store, datetime(2027, 2, 3, tzinfo=UTC)) == []
    slow = lifts.drill(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "drilled_at": "2027-02-03T09:00:00Z",
            "scenario": "door_fault",
            "alarm_at": "2027-02-03T09:05:00Z",
            "released_at": "2027-02-03T10:20:00Z",
            "crew": "2",
        },
    )
    assert slow["verdict"] == "fail"
    report = lifts.lift_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 12, 31, tzinfo=UTC)
    )
    assert report["drills"] == 2
    assert report["drills_failed"] == 1


def test_sensitive_lift_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("lifts examine", "lifts drill", "lifts drills", "lifts summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "lifts load-check")
    require_permission(ctx_factory("operator").actor, "lifts entrapment")
