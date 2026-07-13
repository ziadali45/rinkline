"""Lacrosse club: two-point arc, assists, penalties, faceoffs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import lacrosse_club as lac
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 3, 1, tzinfo=UTC)
START = "2027-01-16T15:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int, int, int]:
    field = lac.add_field(store, "FLD-1", "Main field", "grass")
    home = lac.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = lac.add_team(store, "AWY", "Awayford", "Andy Away")
    home_scorer = lac.add_player(
        store, "PLR-1", "Attacker Ash", "ash@example.org", int(home["id"]), "attack"
    )
    home_mate = lac.add_player(
        store, "PLR-2", "Midfield Mel", "mel@example.org", int(home["id"]), "midfield"
    )
    away_scorer = lac.add_player(
        store, "PLR-3", "Attacker Ari", "ari@example.org", int(away["id"]), "attack"
    )
    match = lac.schedule_match(
        store, int(field["id"]), int(home["id"]), int(away["id"]), START, "member"
    )
    assert match["fee_cents"] == 1_000
    lac.start_match(store, int(match["id"]))
    return (
        int(match["id"]),
        int(home["id"]),
        int(away["id"]),
        int(home_scorer["id"]),
        int(home_mate["id"]),
        int(away_scorer["id"]),
    )


def test_penalty_seconds_by_kind() -> None:
    assert lac.penalty_seconds("technical", 0, 10) == 30
    assert lac.penalty_seconds("personal", 2, 10) == 120
    assert lac.penalty_seconds("personal", 3, 10) == 180
    assert lac.penalty_seconds("ejection", 0, 45) == 900
    with pytest.raises(ValidationError, match="one to three"):
        lac.penalty_seconds("personal", 4, 10)
    with pytest.raises(ValidationError, match="states no minutes"):
        lac.penalty_seconds("technical", 1, 10)
    assert lac.goal_points("one_point") == 1
    assert lac.goal_points("two_point") == 2
    with pytest.raises(ValidationError, match="kind must"):
        lac.goal_points("three_point")
    assert lac.quarter_of(59) == 4


def test_league_fees_refund_quote() -> None:
    assert lac.league_points(12, 10) == 2
    assert lac.league_points(10, 10) == 1
    assert lac.league_points(9, 12) == 0
    assert lac.match_fee_cents("junior") == 500
    # 240 hours of notice is the top tier: 90% of 1000.
    assert lac.cancellation_refund_cents(1_000, START, "2027-01-06T15:00:00Z") == 900
    # 96 hours is the middle tier: 50% of 1500.
    assert lac.cancellation_refund_cents(1_500, START, "2027-01-12T15:00:00Z") == 750
    assert lac.quote_lacrosse(8, 2, "member") == {
        "points": 12,
        "goals": 10,
        "personal_foul_limit": 5,
        "fee_cents": 1_000,
    }


def test_goals_assists_and_finish(store: Store) -> None:
    match_id, home_id, away_id, home_scorer, home_mate, away_scorer = _match(store)
    first = lac.record_goal(
        store, match_id, home_id, home_scorer, home_mate, "two_point", 5, "2027-01-16T15:05:00Z"
    )
    assert (first["home_points"], first["home_goals"], first["points"]) == (2, 1, 2)
    lac.record_goal(
        store, match_id, away_id, away_scorer, 0, "one_point", 12, "2027-01-16T15:12:00Z"
    )
    third = lac.record_goal(
        store, match_id, home_id, home_mate, 0, "one_point", 20, "2027-01-16T15:20:00Z"
    )
    assert (third["home_points"], third["away_points"]) == (3, 1)
    assert store.get("lac_players", home_mate)["assists"] == 1
    assert store.get("lac_players", home_mate)["goals"] == 1
    player = lac.player_position(store, home_scorer)
    assert player["points_scored"] == 2
    finished = lac.finish_match(store, match_id)
    assert finished["home_league_points"] == 2
    assert finished["away_league_points"] == 0
    table = lac.league_table(store, 2)
    assert table[0]["code"] == "HOM"
    assert table[0]["point_difference"] == 2
    position = lac.match_position(store, match_id)
    assert position["goals_by_kind"] == {"one_point": 2, "two_point": 1}


def test_assist_rules_and_void(store: Store) -> None:
    match_id, home_id, away_id, home_scorer, home_mate, away_scorer = _match(store)
    with pytest.raises(ValidationError, match="own goal"):
        lac.record_goal(
            store,
            match_id,
            home_id,
            home_scorer,
            home_scorer,
            "one_point",
            3,
            "2027-01-16T15:03:00Z",
        )
    with pytest.raises(ValidationError, match="assister"):
        lac.record_goal(
            store,
            match_id,
            home_id,
            home_scorer,
            away_scorer,
            "one_point",
            3,
            "2027-01-16T15:03:00Z",
        )
    first = lac.record_goal(
        store, match_id, home_id, home_scorer, home_mate, "two_point", 5, "2027-01-16T15:05:00Z"
    )
    second = lac.record_goal(
        store, match_id, away_id, away_scorer, 0, "one_point", 12, "2027-01-16T15:12:00Z"
    )
    with pytest.raises(ConflictError, match="latest"):
        lac.void_goal(store, int(str(first["id"])))
    voided = lac.void_goal(store, int(str(second["id"])))
    assert (voided["home_points"], voided["away_points"]) == (2, 0)
    voided_first = lac.void_goal(store, int(str(first["id"])))
    assert voided_first["home_points"] == 0
    assert store.get("lac_players", home_mate)["assists"] == 0
    assert store.get("lac_players", home_scorer)["goals"] == 0


def test_penalties_foul_out_and_faceoffs(store: Store) -> None:
    match_id, home_id, away_id, home_scorer, home_mate, away_scorer = _match(store)
    technical = lac.record_penalty(
        store, match_id, away_scorer, "technical", 0, 8, "offside", "2027-01-16T15:08:00Z"
    )
    assert technical["penalty_seconds"] == 30
    personal = lac.record_penalty(
        store, match_id, home_scorer, "personal", 2, 18, "slash", "2027-01-16T15:18:00Z"
    )
    assert personal["penalty_seconds"] == 120
    for minute in (25, 30, 35, 40, 45):
        lac.record_penalty(
            store,
            match_id,
            away_scorer,
            "personal",
            1,
            minute,
            "hold",
            f"2027-01-16T15:{minute}:00Z",
        )
    with pytest.raises(ValidationError, match="foul a player out"):
        lac.record_penalty(
            store, match_id, away_scorer, "personal", 1, 50, "hold", "2027-01-16T15:50:00Z"
        )
    assert lac.player_position(store, away_scorer)["personal_fouls"] == 5
    lac.record_faceoff(store, match_id, home_id, home_mate, 0, "2027-01-16T15:00:00Z")
    lac.record_faceoff(store, match_id, home_id, home_mate, 16, "2027-01-16T15:16:00Z")
    lac.record_faceoff(store, match_id, away_id, away_scorer, 31, "2027-01-16T15:31:00Z")
    assert lac.team_position(store, home_id)["faceoffs_won"] == 2
    assert lac.player_position(store, home_mate)["faceoffs_won"] == 2
    with pytest.raises(ValidationError, match="winning team"):
        lac.record_faceoff(store, match_id, home_id, away_scorer, 46, "2027-01-16T15:46:00Z")


def test_summary_cancel_permissions_rates(store: Store, ctx_factory: Ctx) -> None:
    helmet = lac.add_helmet(store, "HEL-1", "medium", "matte")
    assert helmet["size"] == "medium"
    match_id, home_id, away_id, home_scorer, _mate, _away = _match(store)
    lac.record_goal(
        store, match_id, home_id, home_scorer, 0, "two_point", 7, "2027-01-16T15:07:00Z"
    )
    field = lac.add_field(store, "FLD-9", "Spare field", "artificial_turf")
    booked = lac.schedule_match(store, int(field["id"]), home_id, away_id, START, "guest")
    cancelled = lac.cancel_match(store, int(booked["id"]), "2027-01-12T15:00:00Z")
    assert cancelled["refund_cents"] == 750
    summary = lac.lacrosse_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["goals"] == 1
    assert summary["goals_by_kind"]["two_point"] == 1
    assert lac.matches_by_surface(store) == {
        "by_surface": {"grass": 1, "artificial_turf": 1, "indoor_carpet": 0}
    }
    kinds = lac.goals_by_kind(store)
    assert kinds["points_by_kind"] == {"one_point": 0, "two_point": 2}
    recent = lac.recent_goals(store, 5)
    assert recent[0]["assist_player_id"] is None
    assert lac.faceoff_bp(7, 10) == 7_000
    assert lac.two_point_share_bp(4, 12) == 3_333
    assert lac.assist_rate_bp(6, 10) == 6_000
    assert lac.points_per_match_bp(24, 2) == 120_000
    assert lac.penalty_rate_bp(8, 2) == 40_000
    assert lac.scoreline_band(15, 5) == "rout"
    assert lac.scoreline_band(12, 10) == "win"
    assert lac.scoreline_band(10, 10) == "draw"
    assert lac.scoreline_band(5, 15) == "routed"
    assert lac.scoreline_band(10, 12) == "defeat"
    require_permission(ctx_factory("viewer").actor, "lacrosse quote")
    require_permission(ctx_factory("operator").actor, "lacrosse faceoff")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lacrosse players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["lacrosse quote"].handler(
        ctx_factory("viewer"),
        {"one_point_goals": "8", "two_point_goals": "2", "member_kind": "member"},
    )
    assert quote["points"] == 12
    catalogue = COMMANDS["lacrosse catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["goal_points"] == {"one_point": 1, "two_point": 2}
    assert "email" not in str(catalogue)


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    field = COMMANDS["lacrosse field-add"].handler(
        ctx_factory("operator"),
        {"code": "FLD-CLI", "name": "CLI field", "surface": "indoor_carpet"},
    )
    sidelined = COMMANDS["lacrosse field-sideline"].handler(
        ctx_factory("operator"), {"id": str(field["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    team = COMMANDS["lacrosse team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI LC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["lacrosse player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "LAC-CLI-1",
            "name": "Lacrosse Cli",
            "email": "lacrosse-cli@example.org",
            "team_id": str(team["id"]),
            "position": "faceoff_specialist",
        },
    )
    assert player["position"] == "faceoff_specialist"
    helmet = COMMANDS["lacrosse helmet-add"].handler(
        ctx_factory("operator"), {"code": "HEL-CLI", "size": "large", "shell": "gloss"}
    )
    retired = COMMANDS["lacrosse helmet-retire"].handler(
        ctx_factory("operator"), {"id": str(helmet["id"])}
    )
    assert retired["status"] == "retired"
