"""Handball club: throws, sanctions ladder, timeout caps."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import handball_club as han
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 15, tzinfo=UTC)
START = "2027-01-16T15:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int, int]:
    court = han.add_court(store, "CRT-1", "Main court", "wood")
    home = han.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = han.add_team(store, "AWY", "Awayford", "Andy Away")
    home_player = han.add_player(
        store, "PLR-1", "Back Bea", "bea@example.org", int(home["id"]), "left_back"
    )
    away_player = han.add_player(
        store, "PLR-2", "Pivot Pia", "pia@example.org", int(away["id"]), "pivot"
    )
    match = han.schedule_match(
        store, int(court["id"]), int(home["id"]), START, int(away["id"]), "member"
    )
    assert match["fee_cents"] == 800
    han.start_match(store, int(match["id"]))
    ids = [int(match["id"]), int(home["id"]), int(away["id"])]
    ids += [int(home_player["id"]), int(away_player["id"])]
    return ids[0], ids[1], ids[2], ids[3], ids[4]


def test_halves_and_sanction_returns() -> None:
    assert han.half_of(0) == 1
    assert han.half_of(29) == 1
    assert han.half_of(30) == 2
    assert han.half_of(59) == 2
    with pytest.raises(ValidationError, match="minute sits"):
        han.half_of(60)
    assert han.sanction_return_minute("warning", 10) == 10
    assert han.sanction_return_minute("suspension", 10) == 12
    assert han.sanction_return_minute("suspension", 59) == 60
    assert han.sanction_return_minute("disqualification", 10) == 60
    with pytest.raises(ValidationError, match="kind must"):
        han.sanction_return_minute("expulsion", 10)


def test_league_fees_refund_quote() -> None:
    assert han.league_points(28, 25) == 2
    assert han.league_points(25, 25) == 1
    assert han.league_points(24, 28) == 0
    assert han.match_fee_cents("guest") == 1_200
    # 192 hours of notice is the top tier: 90% of 800.
    assert han.cancellation_refund_cents(800, START, "2027-01-08T15:00:00Z") == 720
    # 72 hours is the middle tier: 50% of 1200.
    assert han.cancellation_refund_cents(1_200, START, "2027-01-13T15:00:00Z") == 600
    assert han.quote_handball(28, 25, "member") == {
        "home_league_points": 2,
        "away_league_points": 0,
        "timeouts_per_team": 3,
        "suspension_minutes": 2,
        "fee_cents": 800,
    }


def test_throw_goal_lands_on_scoresheet(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    first = han.record_goal(
        store, match_id, home_id, home_player, 5, "open_play", "2027-01-16T15:05:00Z"
    )
    assert (first["home_goals"], first["half"]) == (1, 1)
    han.record_goal(store, match_id, away_id, away_player, 12, "fast_break", "2027-01-16T15:12:00Z")
    throw = han.record_throw(
        store, match_id, home_id, home_player, "goal", 20, "2027-01-16T15:20:00Z"
    )
    assert (throw["home_goals"], throw["away_goals"]) == (2, 1)
    assert store.get("han_players", home_player)["goals"] == 2
    saved = han.record_throw(
        store, match_id, away_id, away_player, "saved", 25, "2027-01-16T15:25:00Z"
    )
    assert "home_goals" not in saved
    han.record_throw(store, match_id, home_id, home_player, "missed", 40, "2027-01-16T15:40:00Z")
    team = han.team_position(store, home_id)
    assert team["throws_taken"] == 2
    assert team["throws_scored"] == 1
    assert team["throw_conversion_bp"] == 5_000
    position = han.match_position(store, match_id)
    assert position["goals_by_kind"] == {
        "open_play": 1,
        "seven_metre": 1,
        "fast_break": 1,
        "empty_net": 0,
    }
    assert position["throws_by_outcome"] == {"goal": 1, "saved": 1, "missed": 1}
    finished = han.finish_match(store, match_id)
    assert finished["home_league_points"] == 2
    assert finished["away_league_points"] == 0
    table = han.league_table(store, 2)
    assert table[0]["code"] == "HOM"
    assert table[0]["goal_difference"] == 1


def test_sanction_ladder_caps(store: Store) -> None:
    match_id, _home_id, _away_id, home_player, away_player = _match(store)
    for minute in (5, 10, 15):
        warning = han.record_sanction(
            store,
            match_id,
            home_player,
            "warning",
            minute,
            "holding",
            f"2027-01-16T15:{minute:02d}:00Z",
        )
        assert warning["return_minute"] == minute
    with pytest.raises(ValidationError, match="three warnings"):
        han.record_sanction(
            store, match_id, home_player, "warning", 20, "holding", "2027-01-16T15:20:00Z"
        )
    first = han.record_sanction(
        store, match_id, away_player, "suspension", 22, "push", "2027-01-16T15:22:00Z"
    )
    assert first["return_minute"] == 24
    han.record_sanction(
        store, match_id, away_player, "suspension", 35, "push", "2027-01-16T15:35:00Z"
    )
    with pytest.raises(ValidationError, match="third suspension"):
        han.record_sanction(
            store, match_id, away_player, "suspension", 45, "push", "2027-01-16T15:45:00Z"
        )
    disqualified = han.record_sanction(
        store, match_id, away_player, "disqualification", 45, "push", "2027-01-16T15:45:00Z"
    )
    assert disqualified["return_minute"] == 60
    player = han.player_position(store, away_player)
    assert player["sanctions_by_kind"] == {
        "warning": 0,
        "suspension": 2,
        "disqualification": 1,
    }


def test_timeout_caps_per_half_and_match(store: Store) -> None:
    match_id, home_id, away_id, _home_player, _away_player = _match(store)
    han.record_timeout(store, match_id, home_id, 10, "2027-01-16T15:10:00Z")
    han.record_timeout(store, match_id, home_id, 20, "2027-01-16T15:20:00Z")
    with pytest.raises(ValidationError, match="two timeouts a half"):
        han.record_timeout(store, match_id, home_id, 25, "2027-01-16T15:25:00Z")
    third = han.record_timeout(store, match_id, home_id, 35, "2027-01-16T15:35:00Z")
    assert third["half"] == 2
    with pytest.raises(ValidationError, match="three timeouts"):
        han.record_timeout(store, match_id, home_id, 45, "2027-01-16T15:45:00Z")
    # The other team's allowance is its own.
    han.record_timeout(store, match_id, away_id, 46, "2027-01-16T15:46:00Z")
    assert han.team_position(store, home_id)["timeouts_taken"] == 3
    assert han.match_position(store, match_id)["timeouts"] == 4


def test_goal_rules_void_and_recent(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    first = han.record_goal(
        store, match_id, home_id, home_player, 5, "open_play", "2027-01-16T15:05:00Z"
    )
    with pytest.raises(ValidationError, match="backwards"):
        han.record_goal(
            store, match_id, away_id, away_player, 4, "open_play", "2027-01-16T15:04:00Z"
        )
    second = han.record_goal(
        store, match_id, away_id, away_player, 50, "empty_net", "2027-01-16T15:50:00Z"
    )
    assert second["half"] == 2
    with pytest.raises(ConflictError, match="latest"):
        han.void_goal(store, int(str(first["id"])))
    voided = han.void_goal(store, int(str(second["id"])))
    assert (voided["home_goals"], voided["away_goals"]) == (1, 0)
    recent = han.recent_goals(store, 5)
    assert [row["kind"] for row in recent] == ["open_play"]
    with pytest.raises(ValidationError, match="limit"):
        han.recent_goals(store, 41)


def test_summary_cancel_permissions_rates(store: Store, ctx_factory: Ctx) -> None:
    ball = han.add_ball(store, "BAL-1", 3, "resin")
    assert ball["size"] == 3
    match_id, home_id, away_id, home_player, _away_player = _match(store)
    han.record_goal(store, match_id, home_id, home_player, 33, "fast_break", "2027-01-16T15:33:00Z")
    court = han.add_court(store, "CRT-9", "Spare court", "synthetic")
    booked = han.schedule_match(store, int(court["id"]), home_id, START, away_id, "guest")
    cancelled = han.cancel_match(store, int(booked["id"]), "2027-01-13T15:00:00Z")
    assert cancelled["refund_cents"] == 600
    summary = han.handball_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["goals"] == 1
    assert summary["goals_by_kind"]["fast_break"] == 1
    assert han.matches_by_surface(store) == {"by_surface": {"wood": 1, "synthetic": 1, "resin": 0}}
    assert han.goals_by_kind(store)["throws_by_outcome"] == {
        "goal": 0,
        "saved": 0,
        "missed": 0,
    }
    assert han.throw_conversion_bp(7, 10) == 7_000
    assert han.fast_break_share_bp(6, 30) == 2_000
    assert han.scoring_rate_bp(56, 2) == 280_000
    assert han.sanction_rate_bp(9, 2) == 45_000
    assert han.second_half_share_bp(18, 30) == 6_000
    assert han.timeout_use_bp(3, 2) == 5_000
    with pytest.raises(ValidationError, match="allowance"):
        han.timeout_use_bp(7, 2)
    require_permission(ctx_factory("viewer").actor, "handball quote")
    require_permission(ctx_factory("operator").actor, "handball throw")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "handball players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["handball quote"].handler(
        ctx_factory("viewer"),
        {"home_goals": "28", "away_goals": "25", "member_kind": "member"},
    )
    assert quote["home_league_points"] == 2
    catalogue = COMMANDS["handball catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["sanction_kinds"] == ["warning", "suspension", "disqualification"]
    assert "email" not in str(catalogue)


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    court = COMMANDS["handball court-add"].handler(
        ctx_factory("operator"),
        {"code": "CRT-CLI", "name": "CLI court", "surface": "resin"},
    )
    sidelined = COMMANDS["handball court-sideline"].handler(
        ctx_factory("operator"), {"id": str(court["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    team = COMMANDS["handball team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI HC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["handball player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "HAN-CLI-1",
            "name": "Handball Cli",
            "email": "handball-cli@example.org",
            "team_id": str(team["id"]),
            "position": "goalkeeper",
        },
    )
    assert player["position"] == "goalkeeper"
    ball = COMMANDS["handball ball-add"].handler(
        ctx_factory("operator"), {"code": "BAL-CLI", "size": "2", "grip": "no_resin"}
    )
    retired = COMMANDS["handball ball-retire"].handler(
        ctx_factory("operator"), {"id": str(ball["id"])}
    )
    assert retired["status"] == "retired"
    kinds = COMMANDS["handball kinds"].handler(ctx_factory("manager"), {})
    assert kinds["goals_by_kind"]["open_play"] == 0
