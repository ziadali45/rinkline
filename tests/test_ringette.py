"""Ringette: ring weight, points, violations, and standings.
Ringette tests, split verbatim from the grouped physio file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import ringette
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def team(ctx: Ctx, name: str, colour: str = "red") -> Record:
    return ringette.add_team(
        ctx("manager"), {"name": name, "division": "u16", "home_colour": colour}
    )


def test_ring_weight_points_and_game_shape(ctx_factory: Ctx) -> None:
    assert ringette.ring_weight_ok(160) is True
    assert ringette.ring_weight_ok(190) is True
    assert ringette.ring_weight_ok(159) is False
    assert ringette.match_points(5, 3) == 2
    assert ringette.match_points(3, 3) == 1
    assert ringette.match_points(2, 4) == 0
    with pytest.raises(ValidationError, match="outside 160-190 g"):
        ringette.add_ring(
            ctx_factory("manager"), {"code": "RING-1", "weight_grams": "150", "colour": "blue"}
        )
    ring = ringette.add_ring(
        ctx_factory("manager"), {"code": "RING-2", "weight_grams": "175", "colour": "blue"}
    )
    assert ring["status"] == "in_use"
    with pytest.raises(ValidationError, match="cannot play itself"):
        ringette.schedule_game(
            ctx_factory("manager"),
            {
                "home_team": "Reds",
                "away_team": "Reds",
                "division": "u16",
                "played_at": "2027-01-10T18:00:00Z",
                "periods": "4",
            },
        )
    with pytest.raises(ValidationError, match="two halves or four quarters"):
        ringette.schedule_game(
            ctx_factory("manager"),
            {
                "home_team": "Reds",
                "away_team": "Blues",
                "division": "u16",
                "played_at": "2027-01-10T18:00:00Z",
                "periods": "3",
            },
        )


def test_ringette_result_violations_standings_and_summary(ctx_factory: Ctx, store: Store) -> None:
    team(ctx_factory, "Reds")
    team(ctx_factory, "Blues", colour="blue")
    game = ringette.schedule_game(
        ctx_factory("manager"),
        {
            "home_team": "Reds",
            "away_team": "Blues",
            "division": "u16",
            "played_at": "2027-01-10T18:00:00Z",
            "periods": "4",
        },
    )
    with pytest.raises(ValidationError, match="is not playing"):
        ringette.record_violation(store, int(game["id"]), "Greens", "2027-01-10T18:20:00Z", 1)
    violation = ringette.violation(
        ctx_factory("operator"),
        {
            "game_id": str(game["id"]),
            "team_name": "Blues",
            "occurred_at": "2027-01-10T18:20:00Z",
            "period_number": "1",
        },
    )
    assert violation["team_violations"] == 1
    result = ringette.result(
        ctx_factory("manager"),
        {
            "id": str(game["id"]),
            "home_goals": "5",
            "away_goals": "3",
            "played_at": "2027-01-10T18:00:00Z",
        },
    )
    assert result["home_points"] == 2
    assert result["away_points"] == 0
    assert result["goal_difference"] == 2
    table = ringette.standings(store, "u16")
    assert [row["team"] for row in table] == ["Reds", "Blues"]
    assert table[0]["points"] == 2
    assert table[0]["goal_difference"] == 2
    check = ringette.clock_check(
        ctx_factory("operator"),
        {"checked_at": "2027-01-10T17:00:00Z", "drift_tenths": "6", "checker_name": "operator-one"},
    )
    assert check["passed"] == 0
    assert check["shot_clock_seconds"] == 30
    report = ringette.ringette_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["games_played"] == 1
    assert report["home_goals"] == 5
    assert report["away_goals"] == 3
    assert report["violations"] == 1
    assert report["clock_checks_failed"] == 1
    assert report["teams_by_division"]["u16"] == 2
    for command in ("ringette rings", "ringette games", "ringette summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "ringette standings")
    require_permission(ctx_factory("operator").actor, "ringette violation")
