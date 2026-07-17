"""Reports for baseball_club: standings, positions, summary.

Split from ``baseball_club_services`` at the read seam: wins
are counted in bound SQL per team, home and away, and only
the standings leave the database.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import baseball_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_spec import matches_by_surface, require_limit


def _team_totals(store: Store, team_id: int) -> dict[str, int]:
    """Played, won, and runs for one team, counted in SQL.

    A finished game cannot be level — extra innings run until
    it is decided — so wins are the finished games where this
    side outscored the other, compared in SQL.
    """
    played = store.count("bb_games", {"home_team_id": team_id, "status": "finished"}) + store.count(
        "bb_games", {"away_team_id": team_id, "status": "finished"}
    )
    # Wins need a column-to-column comparison, so they are
    # counted over the team's finished games only: a bounded
    # list by team and status, never the whole fixture list.
    wins = 0
    runs_for = 0
    runs_against = 0
    for side, other in (("home", "away"), ("away", "home")):
        games = store.list("bb_games", where={f"{side}_team_id": team_id, "status": "finished"})
        for game in games:
            runs_for += int(game[f"{side}_runs"])
            runs_against += int(game[f"{other}_runs"])
            if int(game[f"{side}_runs"]) > int(game[f"{other}_runs"]):
                wins += 1
    return {
        "played": played,
        "won": wins,
        "lost": played - wins,
        "runs_for": runs_for,
        "runs_against": runs_against,
    }


def team_position(store: Store, team_id: int) -> Record:
    """One team's standings inputs, counted in SQL."""
    team = store.get("bb_teams", team_id)
    totals = _team_totals(store, team_id)
    return {"team": team, **totals, "run_difference": totals["runs_for"] - totals["runs_against"]}


def game_position(store: Store, game_id: int) -> Record:
    """One game's halves, hits, and score so far."""
    game = store.get("bb_games", game_id)
    return {
        "game": game,
        "halves_recorded": store.count("bb_halves", {"game_id": game_id, "status": "recorded"}),
        "hits": store.sum_field("bb_halves", "hits", {"game_id": game_id, "status": "recorded"}),
        "pitching_lines": store.count("bb_pitching", {"game_id": game_id, "status": "recorded"}),
        "pitches": store.sum_field(
            "bb_pitching", "pitches", {"game_id": game_id, "status": "recorded"}
        ),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's batting average and pitching, in SQL."""
    player = store.get("bb_players", player_id)
    return {
        "player": player,
        "batting_average_thousandths": domain.batting_average_thousandths(
            int(player["hits"]), int(player["at_bats"])
        ),
        "pitching_lines": store.count(
            "bb_pitching", {"player_id": player_id, "status": "recorded"}
        ),
        "pitches": store.sum_field(
            "bb_pitching", "pitches", {"player_id": player_id, "status": "recorded"}
        ),
        "earned_runs": store.sum_field(
            "bb_pitching", "earned_runs", {"player_id": player_id, "status": "recorded"}
        ),
    }


def standings(store: Store, limit: int) -> list[Record]:
    """Teams ranked by wins, then run difference, bounded.

    Played, runs, and wins come from grouped finished-game
    axes (wins by a column comparison in SQL), assembled in
    Python; the query count is fixed however many teams rank.
    """
    require_limit(limit, 100)
    teams = store.list("bb_teams", where={"status": "active"}, order="code")
    choices = tuple(str(int(team["id"])) for team in teams)
    finished = {"status": "finished"}
    played = {
        side: store.group_counts("bb_games", f"{side}_team_id", where=finished, choices=choices)
        for side in ("home", "away")
    }
    runs = {
        (side, field): store.group_totals(
            "bb_games", f"{side}_team_id", field, choices=choices, where=finished
        )
        for side in ("home", "away")
        for field in ("home_runs", "away_runs")
    }
    wins = {
        side: store.group_counts_column_compared(
            "bb_games",
            f"{side}_team_id",
            f"{side}_runs",
            ">",
            f"{'away' if side == 'home' else 'home'}_runs",
            where=finished,
            choices=choices,
        )
        for side in ("home", "away")
    }
    rows: list[Record] = []
    for team in teams:
        key = str(int(team["id"]))
        played_count = played["home"][key] + played["away"][key]
        won = wins["home"][key] + wins["away"][key]
        runs_for = runs[("home", "home_runs")][key] + runs[("away", "away_runs")][key]
        runs_against = runs[("home", "away_runs")][key] + runs[("away", "home_runs")][key]
        rows.append(
            {
                "code": team["code"],
                "played": played_count,
                "won": won,
                "lost": played_count - won,
                "runs_for": runs_for,
                "runs_against": runs_against,
                "run_difference": runs_for - runs_against,
            }
        )
    rows.sort(key=lambda row: (-row["won"], -row["run_difference"], -row["runs_for"], row["code"]))
    return rows[:limit]


def baseball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Diamonds, teams, games, halves, and pitching in a window."""
    window = store.window(start, end)
    return {
        "diamonds_in_service": store.count("bb_diamonds", {"status": "in_service"}),
        "teams_active": store.count("bb_teams", {"status": "active"}),
        "players_active": store.count("bb_players", {"status": "active"}),
        "games": window.count("bb_games", "starts_at"),
        "games_finished": store.count("bb_games", {"status": "finished"}),
        "games_by_age_band": store.group_counts("bb_games", "age_band", choices=domain.AGE_BANDS),
        "halves": window.count("bb_halves", "played_at"),
        "runs": store.sum_field("bb_halves", "runs", {"status": "recorded"}),
        "pitching_lines": window.count("bb_pitching", "recorded_at"),
        "fees_cents": store.sum_field(
            "bb_games",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
    }


def recent_games(store: Store, limit: int) -> list[Record]:
    """Latest finished games, newest first, bounded.

    The margin band is read off the final score, so a one-run
    game and a mercy blowout are told apart in the listing
    without loading a single half-inning.
    """
    require_limit(limit, 100)
    rows = store.list(
        "bb_games",
        where={"status": "finished"},
        order="starts_at",
        descending=True,
        limit=limit,
    )
    return [
        {
            "game_id": row["id"],
            "home_team_id": row["home_team_id"],
            "away_team_id": row["away_team_id"],
            "home_runs": row["home_runs"],
            "away_runs": row["away_runs"],
            "margin": abs(int(row["home_runs"]) - int(row["away_runs"])),
            "starts_at": row["starts_at"],
        }
        for row in rows
    ]


def runs_by_half(store: Store) -> Record:
    """Recorded runs grouped by half and age band, in SQL."""
    return {
        "by_half": {
            half: store.sum_field("bb_halves", "runs", {"status": "recorded", "half": half})
            for half in ("top", "bottom")
        },
        "hits_by_half": {
            half: store.sum_field("bb_halves", "hits", {"status": "recorded", "half": half})
            for half in ("top", "bottom")
        },
        "games_by_age_band": store.group_counts("bb_games", "age_band", choices=domain.AGE_BANDS),
        "pitching_lines": store.count("bb_pitching", {"status": "recorded"}),
    }


def games_by_surface(store: Store) -> Record:
    """Games grouped by diamond surface, one grouped join in SQL."""
    return {
        "by_surface": matches_by_surface(
            store, "bb_diamonds", "bb_games", "diamond_id", domain.DIAMOND_SURFACES
        )
    }
