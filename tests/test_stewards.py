"""Per-slice tests for stewards, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import stewards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_steward_ratios_flip_at_crowd_boundaries() -> None:
    assert stewards.stewards_required(0) == 0
    assert stewards.stewards_required(250) == 1
    assert stewards.stewards_required(251) == 2
    assert stewards.stewards_required(1200) == 5
    assert stewards.door_supervisors_required(1000) == 0
    assert stewards.door_supervisors_required(1001) == 2
    with pytest.raises(ValidationError, match="cannot be negative"):
        stewards.stewards_required(-1)


def test_steward_licence_overlap_cover_and_no_show_pay(ctx_factory: Ctx, store: Store) -> None:
    fixture = stewards.plan_fixture(
        store, "Derby night", "2027-01-16T19:00:00Z", "2027-01-16T22:00:00Z", 1200
    )
    assert fixture["stewards_required"] == 5
    assert fixture["door_supervisors_required"] == 2
    fid = int(fixture["id"])
    expired = stewards.register_steward(
        store, "Expired Ed", "steward", "SIA-OLD", "2027-01-15T00:00:00Z", 1500
    )
    with pytest.raises(ConflictError, match="before the fixture"):
        stewards.deploy_steward(store, fid, int(expired["id"]), "gate", "2027-01-16T18:00:00Z", 45)
    grades = ["door_supervisor", "door_supervisor", "steward", "steward", "steward"]
    deployments = []
    for index, grade in enumerate(grades, start=1):
        steward = stewards.register_steward(
            store, f"Steward {index}", grade, f"SIA-{index}", "2028-01-01T00:00:00Z", 1500
        )
        deployments.append(
            stewards.deploy_steward(
                store,
                fid,
                int(steward["id"]),
                f"post {index}",
                "2027-01-16T18:00:00Z",
                45,
            )
        )
    # Four and a half hours at 1500 cents is 6750, exact.
    assert deployments[0]["pay_cents"] == 6750
    other = stewards.plan_fixture(
        store, "Cup night", "2027-01-16T20:00:00Z", "2027-01-16T23:00:00Z", 400
    )
    with pytest.raises(ConflictError, match="already deployed to fixture"):
        stewards.deploy_steward(
            store,
            int(other["id"]),
            int(deployments[0]["steward_id"]),
            "gate",
            "2027-01-16T19:30:00Z",
            30,
        )
    cover = stewards.cover_check(store, fid)
    assert cover["covered"] is True
    assert cover["steward_shortfall"] == 0
    assert cover["door_shortfall"] == 0
    no_show = stewards.mark_attendance(
        store, int(deployments[4]["id"]), "no_show", "2027-01-16T19:05:00Z"
    )
    assert no_show["pay_cents"] == 0
    short = stewards.cover_check(store, fid)
    assert short["deployed"] == 4
    assert short["steward_shortfall"] == 1
    assert short["covered"] is False
    stewards.record_briefing(
        store, fid, "2027-01-16T18:30:00Z", "Head Harriet", 4, "gates and exits"
    )
    summary = stewards.steward_summary(store, JAN, FEB)
    assert summary["deployments"] == 5
    assert summary["no_shows"] == 1
    assert summary["pay_cents"] == 4 * 6750
    assert summary["briefings"] == 1
    assert summary["stewards_by_grade"]["door_supervisor"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "stewards register-list")
    require_permission(ctx_factory("viewer").actor, "stewards catalogue")
