"""Synchronised skating: roster bounds and element scores.
Synchro tests, split verbatim from the grouped replay file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import synchro
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def team(ctx: Ctx, roster: str = "12") -> Record:
    return synchro.add_team(
        ctx("manager"), {"name": "Ice Diamonds", "level": "senior", "roster_size": roster}
    )


def performance(ctx: Ctx, team_id: int) -> Record:
    row: Record = synchro.performance(
        ctx("manager"),
        {
            "team_id": str(team_id),
            "event_label": "National short",
            "programme": "short",
            "skaters_fielded": "12",
            "performed_at": "2027-01-16T15:00:00Z",
        },
    )
    return row


def test_roster_bounds_by_level(ctx_factory: Ctx) -> None:
    assert synchro.roster_ok("senior", 8) is True
    assert synchro.roster_ok("senior", 16) is True
    assert synchro.roster_ok("senior", 17) is False
    assert synchro.roster_ok("juvenile", 6) is True
    with pytest.raises(ValidationError, match="level must be one of"):
        synchro.roster_ok("pro", 12)
    with pytest.raises(ValidationError, match="outside 8-16 for senior"):
        team(ctx_factory, roster="20")
    row = team(ctx_factory)
    with pytest.raises(ValidationError, match="more skaters than the roster"):
        synchro.record_performance(
            ctx_factory("manager").store,
            int(row["id"]),
            "Exhibition",
            "free",
            13,
            "2027-01-17T15:00:00Z",
        )


def test_score_is_elements_less_mechanical_deductions(ctx_factory: Ctx, store: Store) -> None:
    row = team(ctx_factory)
    skate = performance(ctx_factory, int(row["id"]))
    wheel = synchro.element(
        ctx_factory("operator"),
        {
            "performance_id": str(skate["id"]),
            "element": "wheel",
            "base_value_tenths": "320",
            "grade_tenths": "15",
        },
    )
    assert wheel["element_score_tenths"] == 335
    synchro.record_element(store, int(skate["id"]), "block", 280, -10)
    synchro.record_element(store, int(skate["id"]), "intersection", 350, 20)
    fall = synchro.deduction(
        ctx_factory("operator"),
        {"performance_id": str(skate["id"]), "kind": "fall", "noted_at": "2027-01-16T15:02:00Z"},
    )
    assert fall["tenths"] == 10
    synchro.record_deduction(store, int(skate["id"]), "interruption", "2027-01-16T15:03:00Z")
    score = synchro.score(ctx_factory("viewer"), {"id": str(skate["id"])})
    assert score["elements"] == 3
    assert score["technical_tenths"] == 975
    assert score["deductions_tenths"] == 30
    assert score["total_tenths"] == 945
    with pytest.raises(ValidationError, match="deduction kind must be one of"):
        synchro.deduction_tenths("booing")
    report = synchro.synchro_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["performances"] == 1
    assert report["by_programme"]["short"] == 1
    assert report["deductions"] == 2
    assert report["deduction_tenths"] == 30
    assert report["falls"] == 1
    assert report["teams_by_level"]["senior"] == 1
    for command in ("synchro team-add", "synchro performance", "synchro summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "synchro score")
    require_permission(ctx_factory("operator").actor, "synchro element")
