"""Leagues slice: season window, per-league names, standings math."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import leagues
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def make_league(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "name": "Winter Adult",
        "division": "adult",
        "season_starts_at": "2027-01-01T00:00:00Z",
        "season_ends_at": "2027-03-31T00:00:00Z",
    }
    args.update(overrides)
    return leagues.add_league(ctx("manager"), args)


def make_team(ctx: Ctx, league: Record, name: str, **overrides: str) -> Record:
    args = {
        "league_id": str(league["id"]),
        "name": name,
        "captain_name": f"{name} captain",
        "roster_size": "14",
    }
    args.update(overrides)
    return leagues.add_team(ctx("manager"), args)


def schedule(ctx: Ctx, league: Record, home: Record, away: Record, day: str) -> Record:
    return leagues.schedule_game(
        ctx("manager"),
        {
            "league_id": str(league["id"]),
            "home_team_id": str(home["id"]),
            "away_team_id": str(away["id"]),
            "starts_at": f"2027-01-{day}T19:00:00Z",
        },
    )


def test_team_names_unique_per_league_only(ctx_factory: Ctx) -> None:
    first = make_league(ctx_factory)
    second = make_league(ctx_factory, name="Winter Youth", division="youth")
    make_team(ctx_factory, first, "Polar Bears")
    make_team(ctx_factory, second, "Polar Bears")  # different league: fine
    with pytest.raises(ConflictError, match="already exists in league"):
        make_team(ctx_factory, first, "polar bears")


def test_roster_bounds(ctx_factory: Ctx) -> None:
    league = make_league(ctx_factory)
    with pytest.raises(ValidationError, match="roster_size must be >= 6"):
        make_team(ctx_factory, league, "Short Bench", roster_size="5")
    with pytest.raises(ValidationError, match="roster_size must be <= 25"):
        make_team(ctx_factory, league, "Crowded", roster_size="26")


def test_game_rules(ctx_factory: Ctx) -> None:
    league = make_league(ctx_factory)
    other = make_league(ctx_factory, name="Other", division="mixed")
    home = make_team(ctx_factory, league, "Home")
    away = make_team(ctx_factory, league, "Away")
    outsider = make_team(ctx_factory, other, "Outsider")
    with pytest.raises(ValidationError, match="cannot play itself"):
        schedule(ctx_factory, league, home, home, "10")
    with pytest.raises(ValidationError, match="not in this league"):
        schedule(ctx_factory, league, home, outsider, "10")
    with pytest.raises(ValidationError, match="outside the league season"):
        leagues.schedule_game(
            ctx_factory("manager"),
            {
                "league_id": str(league["id"]),
                "home_team_id": str(home["id"]),
                "away_team_id": str(away["id"]),
                "starts_at": "2027-06-01T19:00:00Z",
            },
        )


def test_standings_exact_with_forfeit_and_tiebreak(ctx_factory: Ctx) -> None:
    league = make_league(ctx_factory)
    bears = make_team(ctx_factory, league, "Bears")
    wolves = make_team(ctx_factory, league, "Wolves")
    foxes = make_team(ctx_factory, league, "Foxes")
    # Bears 4-1 Wolves, Wolves 2-2 Foxes, Foxes forfeit at Bears (0-3).
    game1 = schedule(ctx_factory, league, bears, wolves, "10")
    leagues.record_result(
        ctx_factory("operator"),
        {
            "id": str(game1["id"]),
            "home_goals": "4",
            "away_goals": "1",
        },
    )
    game2 = schedule(ctx_factory, league, wolves, foxes, "17")
    leagues.record_result(
        ctx_factory("operator"),
        {
            "id": str(game2["id"]),
            "home_goals": "2",
            "away_goals": "2",
        },
    )
    game3 = schedule(ctx_factory, league, bears, foxes, "24")
    forfeited = leagues.forfeit_game(
        ctx_factory("operator"), {"id": str(game3["id"]), "forfeited_by": "away"}
    )
    assert (forfeited["home_goals"], forfeited["away_goals"]) == (3, 0)
    table = leagues.standings(ctx_factory("viewer"), {"league_id": str(league["id"])})
    assert [(row["team"], row["points"], row["goal_difference"]) for row in table] == [
        ("Bears", 6, 6),
        ("Wolves", 1, -3),
        ("Foxes", 1, -3),
    ]
    # Wolves ahead of Foxes on goals for (3 vs 2) at equal points and GD.
    assert table[1]["goals_for"] == 3 and table[2]["goals_for"] == 2
    assert [row["position"] for row in table] == [1, 2, 3]


def test_result_recorded_once(ctx_factory: Ctx) -> None:
    league = make_league(ctx_factory)
    game = schedule(
        ctx_factory,
        league,
        make_team(ctx_factory, league, "A"),
        make_team(ctx_factory, league, "B"),
        "10",
    )
    leagues.record_result(
        ctx_factory("operator"), {"id": str(game["id"]), "home_goals": "1", "away_goals": "0"}
    )
    with pytest.raises(ConflictError, match="already played"):
        leagues.record_result(
            ctx_factory("operator"),
            {"id": str(game["id"]), "home_goals": "9", "away_goals": "9"},
        )


def test_short_season_refused(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="at least 28 days"):
        make_league(ctx_factory, season_ends_at="2027-01-20T00:00:00Z")
