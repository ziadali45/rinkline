"""Tournaments: seeding from the table, advancement, champion."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import leagues, tournaments
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]

TEAM_NAMES = ("Bears", "Wolves", "Foxes", "Owls")


def make_league(ctx: Ctx) -> tuple[Record, dict[str, Record]]:
    league = leagues.add_league(
        ctx("manager"),
        {
            "name": "Winter League",
            "division": "adult",
            "season_starts_at": "2027-01-01T00:00:00Z",
            "season_ends_at": "2027-03-31T00:00:00Z",
        },
    )
    teams = {
        name: leagues.add_team(
            ctx("manager"),
            {
                "league_id": str(league["id"]),
                "name": name,
                "captain_name": f"{name} Captain",
                "roster_size": "12",
            },
        )
        for name in TEAM_NAMES
    }
    return league, teams


def play(ctx: Ctx, league: Record, home: Record, away: Record, score: str, day: str) -> None:
    game = leagues.schedule_game(
        ctx("manager"),
        {
            "league_id": str(league["id"]),
            "home_team_id": str(home["id"]),
            "away_team_id": str(away["id"]),
            "starts_at": f"2027-01-{day}T19:00:00Z",
        },
    )
    home_goals, away_goals = score.split("-")
    leagues.record_result(
        ctx("operator"),
        {"id": str(game["id"]), "home_goals": home_goals, "away_goals": away_goals},
    )


def finished_league(ctx: Ctx) -> tuple[Record, dict[str, Record]]:
    """Bears 9pts, Wolves 6, Foxes 3, Owls 0: a clean seed order."""
    league, teams = make_league(ctx)
    play(ctx, league, teams["Bears"], teams["Wolves"], "3-1", "05")
    play(ctx, league, teams["Bears"], teams["Foxes"], "3-1", "12")
    play(ctx, league, teams["Bears"], teams["Owls"], "3-1", "19")
    play(ctx, league, teams["Wolves"], teams["Foxes"], "3-1", "06")
    play(ctx, league, teams["Wolves"], teams["Owls"], "3-1", "13")
    play(ctx, league, teams["Foxes"], teams["Owls"], "3-1", "20")
    return league, teams


def create(ctx: Ctx, league: Record, team_count: str = "4") -> Record:
    return tournaments.create_tournament(
        ctx("manager"),
        {
            "league_id": str(league["id"]),
            "name": "Winter Cup",
            "starts_at": "2027-04-05T19:00:00Z",
            "team_count": team_count,
        },
    )


def test_seed_pairings_exact() -> None:
    assert tournaments.seed_order(4) == ((1, 4), (2, 3))
    assert tournaments.seed_order(8) == ((1, 8), (4, 5), (2, 7), (3, 6))
    with pytest.raises(ValidationError, match="must be 4 or 8"):
        tournaments.seed_order(6)


def test_create_seeds_strongest_against_weakest(ctx_factory: Ctx) -> None:
    league, teams = finished_league(ctx_factory)
    cup = create(ctx_factory, league)
    assert [seed["team"] for seed in cup["seeds"]] == list(TEAM_NAMES)
    first, second = cup["matches"]
    assert first["round_name"] == "semifinal"
    assert (first["home_team_id"], first["away_team_id"]) == (
        teams["Bears"]["id"],
        teams["Owls"]["id"],
    )
    assert (second["home_team_id"], second["away_team_id"]) == (
        teams["Wolves"]["id"],
        teams["Foxes"]["id"],
    )
    assert cup["status"] == "seeded"


def test_create_refused_while_games_remain(ctx_factory: Ctx) -> None:
    league, teams = make_league(ctx_factory)
    leagues.schedule_game(
        ctx_factory("manager"),
        {
            "league_id": str(league["id"]),
            "home_team_id": str(teams["Bears"]["id"]),
            "away_team_id": str(teams["Owls"]["id"]),
            "starts_at": "2027-01-05T19:00:00Z",
        },
    )
    with pytest.raises(ConflictError, match="table is not final"):
        create(ctx_factory, league)


def test_winner_advances_and_champion_crowned(ctx_factory: Ctx) -> None:
    league, teams = finished_league(ctx_factory)
    cup = create(ctx_factory, league)
    first, second = cup["matches"]
    with pytest.raises(ValidationError, match="cannot draw"):
        tournaments.record_bracket_result(
            ctx_factory("operator"),
            {"id": str(first["id"]), "home_goals": "2", "away_goals": "2"},
        )
    played = tournaments.record_bracket_result(
        ctx_factory("operator"),
        {"id": str(first["id"]), "home_goals": "4", "away_goals": "1"},
    )
    assert played["winner_team_id"] == teams["Bears"]["id"]
    assert played["next_match_id"] is None
    assert played["tournament_status"] == "in_progress"
    played = tournaments.record_bracket_result(
        ctx_factory("operator"),
        {"id": str(second["id"]), "home_goals": "1", "away_goals": "2"},
    )
    assert played["winner_team_id"] == teams["Foxes"]["id"]
    final_id = played["next_match_id"]
    assert final_id is not None
    shown = tournaments.show_tournament(ctx_factory("viewer"), {"id": str(cup["id"])})
    final = next(match for match in shown["matches"] if match["id"] == final_id)
    assert final["round_name"] == "final"
    assert (final["home_team"], final["away_team"]) == ("Bears", "Foxes")
    decided = tournaments.record_bracket_result(
        ctx_factory("operator"),
        {"id": str(final_id), "home_goals": "3", "away_goals": "2"},
    )
    assert decided["champion_team_id"] == teams["Bears"]["id"]
    assert decided["tournament_status"] == "completed"
    shown = tournaments.show_tournament(ctx_factory("viewer"), {"id": str(cup["id"])})
    assert shown["champion_team"] == "Bears"
    assert Actor(id=1, name="vic", role="viewer").can("tournaments show")
    assert not Actor(id=1, name="vic", role="viewer").can("tournaments create")
