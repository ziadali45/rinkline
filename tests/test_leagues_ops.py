"""League outcomes: table points, tiebreaks, and playoff seeds.
League-ops tests, split verbatim from the grouped programme file."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import leagues_ops
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _league(store: Store) -> tuple[Record, dict[str, Record]]:
    league = store.add(
        "leagues",
        name="Winter League",
        division="adult",
        season_starts_at="2027-01-01T00:00:00Z",
        season_ends_at="2027-03-31T23:59:59Z",
    )
    teams: dict[str, Record] = {}
    for name in ("Alpha", "Bravo", "Charlie", "Delta"):
        teams[name] = store.add(
            "teams",
            league_id=league["id"],
            name=name,
            captain_name=f"Cap {name}",
            roster_size=6,
        )
    return league, teams


def _game(
    store: Store,
    league: Record,
    home: Record,
    away: Record,
    at: str,
    score: tuple[int, int] | None = None,
) -> Record:
    game = store.add(
        "games",
        league_id=league["id"],
        home_team_id=home["id"],
        away_team_id=away["id"],
        starts_at=at,
    )
    if score is None:
        return game
    home_goals, away_goals = score
    return store.transition(
        "games", int(game["id"]), "played", {"home_goals": home_goals, "away_goals": away_goals}
    )


def test_league_table_points_tiebreaks_form_and_playoff_seeds(
    ctx_factory: Ctx, store: Store
) -> None:
    league, teams = _league(store)
    a, b, c, d = (teams[name] for name in ("Alpha", "Bravo", "Charlie", "Delta"))
    _game(store, league, a, b, "2027-01-05T19:00:00Z", (3, 0))
    _game(store, league, c, d, "2027-01-06T19:00:00Z", (1, 1))
    _game(store, league, a, c, "2027-01-12T19:00:00Z", (2, 2))
    _game(store, league, b, d, "2027-01-13T19:00:00Z", (1, 0))
    pending = _game(store, league, a, d, "2027-01-20T19:00:00Z")
    ctx = ctx_factory("viewer")
    table = leagues_ops.standings(ctx, {"league_id": str(league["id"])})
    assert [row["team"] for row in table] == ["Alpha", "Bravo", "Charlie", "Delta"]
    alpha = table[0]
    assert (alpha["points"], alpha["goal_difference"], alpha["form"]) == (4, 3, "WD")
    assert (alpha["home_points"], alpha["away_points"], alpha["clean_sheets"]) == (4, 0, 1)
    assert table[1]["points"] == 3 and table[1]["form"] == "LW"
    assert table[3]["points"] == 1 and table[3]["clean_sheets"] == 0
    # Playoffs refuse while a fixture can still move the table.
    with pytest.raises(ConflictError, match="1 scheduled game"):
        leagues_ops.playoffs(ctx, {"league_id": str(league["id"])})
    store.transition("games", int(pending["id"]), "cancelled")
    playoffs = leagues_ops.playoffs(ctx, {"league_id": str(league["id"])})
    assert playoffs["champion_seed"] == "Alpha"
    assert [(s["semifinal"], s["home_team"], s["away_team"]) for s in playoffs["semifinals"]] == [
        ("1v4", "Alpha", "Delta"),
        ("2v3", "Bravo", "Charlie"),
    ]


def test_league_roster_health_reschedule_rules_and_withdrawal(
    ctx_factory: Ctx, store: Store
) -> None:
    league, teams = _league(store)
    alpha, bravo, charlie, delta = (teams[name] for name in ("Alpha", "Bravo", "Charlie", "Delta"))
    players = []
    for name, position, jersey in (
        ("Gail Goalie", "goalie", 1),
        ("Fred Forward", "forward", 9),
        ("Dee Defence", "defence", 4),
    ):
        players.append(
            store.create(
                "team_players",
                {
                    "team_id": alpha["id"],
                    "player_name": name,
                    "position": position,
                    "jersey_number": jersey,
                    "registered_at": "2027-01-02T09:00:00Z",
                },
            )
        )
    store.transition("team_players", int(players[0]["id"]), "injured")
    store.transition("team_players", int(players[2]["id"]), "released")
    roster = leagues_ops.roster(ctx_factory("operator"), {"team_id": str(alpha["id"])})
    assert roster["registered"] == 2  # released players free the place
    assert roster["places_left"] == 4
    assert (roster["active"], roster["injured"], roster["released"]) == (1, 1, 1)
    assert roster["active_goalies"] == 0
    assert roster["needs_goalie"] is True
    assert [p["jersey_number"] for p in roster["players"]] == [1, 4, 9]
    game = _game(store, league, alpha, bravo, "2027-02-01T19:00:00Z")
    _game(store, league, charlie, alpha, "2027-02-03T19:00:00Z")
    manager = ctx_factory("manager")
    with pytest.raises(ValidationError, match="outside the league season"):
        leagues_ops.reschedule_game(
            manager, {"id": str(game["id"]), "starts_at": "2027-04-01T19:00:00Z"}
        )
    with pytest.raises(ConflictError, match="already plays game"):
        leagues_ops.reschedule_game(
            manager, {"id": str(game["id"]), "starts_at": "2027-02-03T21:00:00Z"}
        )
    moved = leagues_ops.reschedule_game(
        manager, {"id": str(game["id"]), "starts_at": "2027-02-05T19:00:00Z"}
    )
    assert moved["starts_at"] == "2027-02-05T19:00:00Z"
    delta_game = _game(store, league, delta, charlie, "2027-02-10T19:00:00Z")
    with pytest.raises(ConflictError, match="still has 1 scheduled game"):
        leagues_ops.withdraw_team(manager, {"id": str(delta["id"])})
    store.transition("games", int(delta_game["id"]), "cancelled")
    assert leagues_ops.withdraw_team(manager, {"id": str(delta["id"])})["status"] == "withdrawn"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "teams withdraw")
    require_permission(ctx_factory("viewer").actor, "leagues standings")
