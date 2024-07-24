"""Emergency lighting: two test clocks, remedial due dates."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import emergency_lighting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def fitting(ctx: Ctx, code: str = "EL1", zone: str = "escape_route") -> Record:
    return emergency_lighting.add_fitting(
        ctx("manager"),
        {
            "code": code,
            "zone": zone,
            "rated_minutes": "180",
            "installed_at": "2020-01-01T00:00:00Z",
        },
    )


def record_test(
    ctx: Ctx,
    entry_fitting: Record,
    kind: str,
    at: str,
    lit: str = "true",
    held: str = "0",
) -> Record:
    return emergency_lighting.record_test(
        ctx("operator"),
        {
            "fitting_id": str(entry_fitting["id"]),
            "kind": kind,
            "tested_at": at,
            "lamp_lit": lit,
            "held_minutes": held,
            "tester_name": "Liv Light",
        },
    )


def test_rated_minutes_must_be_standard(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="standard 60, 90, 120, or 180"):
        emergency_lighting.add_fitting(
            ctx_factory("manager"),
            {
                "code": "ELX",
                "zone": "concourse",
                "rated_minutes": "45",
                "installed_at": "2027-01-01T00:00:00Z",
            },
        )
    assert emergency_lighting.remedial_due_days("escape_route") == 7
    assert emergency_lighting.remedial_due_days("concourse") == 28


def test_duration_short_of_rating_fails_and_defects(ctx_factory: Ctx) -> None:
    entry_fitting = fitting(ctx_factory)
    failed = record_test(ctx_factory, entry_fitting, "duration", "2027-02-01T09:00:00Z", held="120")
    assert failed["status"] == "failed"
    assert failed["remedial_due_at"] == "2027-02-08T09:00:00Z"
    defects = emergency_lighting.defects(ctx_factory("manager"), {"at": "2027-02-10T09:00:00Z"})
    assert defects[0]["days_overdue"] == 2
    passed = record_test(ctx_factory, entry_fitting, "duration", "2027-02-11T09:00:00Z", held="180")
    assert passed["status"] == "passed"
    assert emergency_lighting.defects(ctx_factory("manager"), {"at": "2027-02-12T09:00:00Z"}) == []


def test_functional_test_cannot_claim_duration(ctx_factory: Ctx) -> None:
    entry_fitting = fitting(ctx_factory)
    with pytest.raises(ValidationError, match="at most 5 minutes"):
        record_test(ctx_factory, entry_fitting, "functional", "2027-02-01T09:00:00Z", held="30")
    dark = record_test(
        ctx_factory, entry_fitting, "functional", "2027-02-01T09:00:00Z", lit="false"
    )
    assert dark["status"] == "failed"


def test_overdue_clocks_reported_separately(ctx_factory: Ctx) -> None:
    entry_fitting = fitting(ctx_factory)
    record_test(ctx_factory, entry_fitting, "functional", "2027-02-01T09:00:00Z")
    rows = emergency_lighting.overdue(ctx_factory("viewer"), {"at": "2027-02-20T09:00:00Z"})
    assert rows[0]["overdue_clocks"] == ["duration"]
    rows = emergency_lighting.overdue(ctx_factory("viewer"), {"at": "2027-03-20T09:00:00Z"})
    assert rows[0]["overdue_clocks"] == ["functional", "duration"]


def test_replacement_plan_and_permissions(ctx_factory: Ctx) -> None:
    fitting(ctx_factory)
    plan = emergency_lighting.replacement_plan(
        ctx_factory("manager"), {"at": "2028-06-01T00:00:00Z"}
    )
    assert plan[0]["age_years"] == 8
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lighting defects")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "lighting test")
