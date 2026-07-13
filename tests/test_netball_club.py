"""Netball club: centre passes, shooters, quarters, bonus."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import netball_club as net
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-16T15:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int, int, int]:
    court = net.add_court(store, "CRT-1", "Main court", "wood", 1)
    home = net.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = net.add_team(store, "AWY", "Awayford", "Andy Away")
    home_shooter = net.add_player(
        store, "PLR-1", "Shooter Sue", "sue@example.org", int(home["id"]), "goal_shooter"
    )
    away_shooter = net.add_player(
        store, "PLR-2", "Attacker Ana", "ana@example.org", int(away["id"]), "goal_attack"
    )
    home_wing = net.add_player(
        store, "PLR-3", "Wing Wren", "wren@example.org", int(home["id"]), "wing_attack"
    )
    match = net.schedule_match(
        store,
        int(court["id"]),
        int(home["id"]),
        int(away["id"]),
        int(home["id"]),
        START,
        "member",
    )
    assert match["fee_cents"] == 900
    net.start_match(store, int(match["id"]))
    return (
        int(match["id"]),
        int(home["id"]),
        int(away["id"]),
        int(home_shooter["id"]),
        int(away_shooter["id"]),
        int(home_wing["id"]),
    )


def _goal(
    store: Store, match_id: int, team_id: int, shooter_id: int, pass_team_id: int, minute: int
) -> dict[str, object]:
    return net.record_goal(
        store,
        match_id,
        team_id,
        shooter_id,
        pass_team_id,
        minute,
        f"2027-01-16T15:{minute:02d}:00Z",
    )


def test_quarters_and_centre_pass_sequence() -> None:
    assert net.quarter_of(0) == 1
    assert net.quarter_of(14) == 1
    assert net.quarter_of(15) == 2
    assert net.quarter_of(44) == 3
    assert net.quarter_of(45) == 4
    assert net.quarter_of(60) == 4  # the whistle itself
    with pytest.raises(ValidationError, match="minute sits"):
        net.quarter_of(61)
    # First pass home (1): passes run home, away, home, away.
    assert net.expected_centre_pass(1, 0, 1, 2) == 1
    assert net.expected_centre_pass(1, 1, 1, 2) == 2
    assert net.expected_centre_pass(1, 2, 1, 2) == 1
    assert net.expected_centre_pass(2, 1, 1, 2) == 1
    with pytest.raises(ValidationError, match="first centre pass"):
        net.expected_centre_pass(3, 0, 1, 2)


def test_league_points_and_close_defeat_bonus() -> None:
    assert net.league_points(42, 38) == (3, 0)
    assert net.league_points(35, 35) == (1, 0)
    assert net.league_points(38, 42) == (1, 1)  # inside five
    assert net.league_points(37, 42) == (1, 1)  # exactly five
    assert net.league_points(36, 42) == (0, 0)  # six: nothing
    with pytest.raises(ValidationError, match="cannot be negative"):
        net.league_points(-1, 0)


def test_fees_refund_and_quote() -> None:
    assert net.match_fee_cents("guest") == 1_400
    with pytest.raises(ValidationError, match="member_kind"):
        net.match_fee_cents("pro")
    # 240 hours of notice is the top tier: 90% of 900.
    assert net.cancellation_refund_cents(900, START, "2027-01-06T15:00:00Z") == 810
    # 120 hours is the middle tier: 60% of 1400.
    assert net.cancellation_refund_cents(1_400, START, "2027-01-11T15:00:00Z") == 840
    assert net.quote_netball(42, 38, "member") == {
        "home_league_points": 3,
        "away_league_points": 1,
        "home_losing_bonus": 0,
        "away_losing_bonus": 1,
        "quarters": 4,
        "fee_cents": 900,
    }


def test_goals_restate_totals_and_credit_shooter(store: Store) -> None:
    match_id, home_id, away_id, home_shooter, away_shooter, _wing = _match(store)
    first = _goal(store, match_id, home_id, home_shooter, home_id, 3)
    assert (first["home_goals"], first["quarter"]) == (1, 1)
    second = _goal(store, match_id, away_id, away_shooter, away_id, 16)
    assert (second["home_goals"], second["away_goals"], second["quarter"]) == (1, 1, 2)
    third = _goal(store, match_id, home_id, home_shooter, home_id, 20)
    assert third["home_goals"] == 2
    assert store.get("net_players", home_shooter)["goals"] == 2
    position = net.match_position(store, match_id)
    assert position["goals_by_quarter"] == {"1": 1, "2": 2, "3": 0, "4": 0}
    assert position["goals_recorded"] == 3


def test_shooter_and_centre_pass_rules(store: Store) -> None:
    match_id, home_id, away_id, home_shooter, away_shooter, wing = _match(store)
    # The wing attack may not shoot, however good the chance.
    with pytest.raises(ValidationError, match="may score"):
        _goal(store, match_id, home_id, wing, home_id, 2)
    # The first centre pass is the home team's, as scheduled.
    with pytest.raises(ValidationError, match="alternate"):
        _goal(store, match_id, home_id, home_shooter, away_id, 2)
    _goal(store, match_id, home_id, home_shooter, home_id, 3)
    # After a home goal the pass still alternates to away.
    with pytest.raises(ValidationError, match="alternate"):
        _goal(store, match_id, home_id, home_shooter, home_id, 5)
    _goal(store, match_id, away_id, away_shooter, away_id, 6)
    with pytest.raises(ValidationError, match="backwards"):
        _goal(store, match_id, home_id, home_shooter, home_id, 4)
    with pytest.raises(ValidationError, match="scoring team"):
        _goal(store, match_id, home_id, away_shooter, home_id, 8)


def test_finish_settles_points_and_table(store: Store) -> None:
    match_id, home_id, away_id, home_shooter, away_shooter, _wing = _match(store)
    _goal(store, match_id, home_id, home_shooter, home_id, 3)
    _goal(store, match_id, away_id, away_shooter, away_id, 10)
    _goal(store, match_id, home_id, home_shooter, home_id, 20)
    _goal(store, match_id, home_id, home_shooter, away_id, 30)
    finished = net.finish_match(store, match_id)
    assert (finished["home_goals"], finished["away_goals"]) == (3, 1)
    assert finished["home_league_points"] == 3
    assert finished["away_league_points"] == 1  # lost by two: bonus
    assert finished["away_losing_bonus"] == 1
    with pytest.raises(ConflictError, match="finished"):
        net.finish_match(store, match_id)
    table = net.league_table(store, 2)
    assert table[0]["code"] == "HOM"
    assert table[0]["league_points"] == 3
    assert table[0]["goal_difference"] == 2
    assert table[1]["league_points"] == 1


def test_infringement_cancel_summary_permissions(store: Store, ctx_factory: Ctx) -> None:
    ball = net.add_ball(store, "BAL-1", 5, "match")
    assert ball["size"] == 5
    match_id, home_id, away_id, home_shooter, _away_shooter, wing = _match(store)
    call = net.record_infringement(store, match_id, wing, "obstruction", 33, "2027-01-16T15:33:00Z")
    assert call["quarter"] == 3
    court = net.add_court(store, "CRT-9", "Spare court", "acrylic", 0)
    booked = net.schedule_match(store, int(court["id"]), home_id, away_id, away_id, START, "guest")
    cancelled = net.cancel_match(store, int(booked["id"]), "2027-01-11T15:00:00Z")
    assert cancelled["refund_cents"] == 840
    _goal(store, match_id, home_id, home_shooter, home_id, 40)
    summary = net.netball_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["goals"] == 1
    assert summary["infringements"] == 1
    assert net.team_position(store, home_id)["played"] == 0
    assert net.player_position(store, wing)["infringements"] == 1
    with pytest.raises(ValidationError, match="limit"):
        net.league_table(store, 61)
    require_permission(ctx_factory("viewer").actor, "netball quote")
    require_permission(ctx_factory("operator").actor, "netball goal")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "netball players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["netball quote"].handler(
        ctx_factory("viewer"),
        {"home_goals": "42", "away_goals": "38", "member_kind": "member"},
    )
    assert quote["away_losing_bonus"] == 1
    catalogue = COMMANDS["netball catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["shooting_positions"] == ["goal_shooter", "goal_attack"]
    assert "email" not in str(catalogue)


def test_rates_bands_and_recent_goals(store: Store) -> None:
    assert net.shooting_bp(7, 10) == 7_000
    assert net.shooting_bp(0, 0) == 0
    assert net.goal_share_bp(21, 42) == 5_000
    assert net.goals_per_match_bp(84, 2) == 420_000
    assert net.quarter_share_bp(12, 48) == 2_500
    assert net.centre_pass_conversion_bp(30, 42) == 7_142
    assert net.infringement_rate_bp(9, 2) == 45_000
    assert net.margin_band(42, 38) == "win"
    assert net.margin_band(35, 35) == "draw"
    assert net.margin_band(38, 42) == "losing_bonus"
    assert net.margin_band(30, 42) == "defeat"
    match_id, home_id, away_id, home_shooter, away_shooter, _wing = _match(store)
    _goal(store, match_id, home_id, home_shooter, home_id, 3)
    _goal(store, match_id, away_id, away_shooter, away_id, 10)
    recent = net.recent_goals(store, 1)
    assert recent[0]["team_id"] == away_id
    assert net.goals_by_quarter(store)["by_quarter"]["1"] == 2
    assert net.matches_by_surface(store) == {"by_surface": {"wood": 1, "acrylic": 0, "asphalt": 0}}
    with pytest.raises(ValidationError, match="limit"):
        net.recent_goals(store, 0)


def test_void_latest_goal_restates_score(store: Store) -> None:
    match_id, home_id, away_id, home_shooter, away_shooter, _wing = _match(store)
    first = _goal(store, match_id, home_id, home_shooter, home_id, 3)
    second = _goal(store, match_id, away_id, away_shooter, away_id, 10)
    with pytest.raises(ConflictError, match="latest"):
        net.void_goal(store, int(str(first["id"])))
    voided = net.void_goal(store, int(str(second["id"])))
    assert (voided["home_goals"], voided["away_goals"]) == (1, 0)
    assert store.get("net_players", away_shooter)["goals"] == 0
    # The pass sequence rewinds with the voided goal.
    again = _goal(store, match_id, away_id, away_shooter, away_id, 12)
    assert again["away_goals"] == 1


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    court = COMMANDS["netball court-add"].handler(
        ctx_factory("operator"),
        {"code": "CRT-CLI", "name": "CLI court", "surface": "asphalt", "indoor": "0"},
    )
    sidelined = COMMANDS["netball court-sideline"].handler(
        ctx_factory("operator"), {"id": str(court["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    team = COMMANDS["netball team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI NC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["netball player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "CLI-1",
            "name": "Cli",
            "email": "cli@example.org",
            "team_id": str(team["id"]),
            "position": "centre",
        },
    )
    assert player["position"] == "centre"
    quarters = COMMANDS["netball quarters"].handler(ctx_factory("manager"), {})
    assert quarters["by_quarter"] == {"1": 0, "2": 0, "3": 0, "4": 0}
