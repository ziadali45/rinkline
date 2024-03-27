"""League standings and playoff seeding: pure table computation.

Split from ``leagues``; points, tie-breaks, form, and semifinal seeds
are derived from game rows here and nowhere else.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import Record

POINTS_WIN = 3
POINTS_DRAW = 1
PLAYOFF_TEAMS = 4
FORM_GAMES = 5


def _blank_row(team: Record) -> Record:
    return {
        "team_id": int(team["id"]),
        "team": team["name"],
        "played": 0,
        "won": 0,
        "drawn": 0,
        "lost": 0,
        "goals_for": 0,
        "goals_against": 0,
        "points": 0,
        "home_points": 0,
        "away_points": 0,
        "clean_sheets": 0,
        "form": "",
    }


def _apply_result(row: Record, scored: int, conceded: int, venue_points: str) -> None:
    row["played"] += 1
    row["goals_for"] += scored
    row["goals_against"] += conceded
    if conceded == 0:
        row["clean_sheets"] += 1
    if scored > conceded:
        row["won"] += 1
        row["points"] += POINTS_WIN
        row[venue_points] += POINTS_WIN
        row["form"] += "W"
    elif scored < conceded:
        row["lost"] += 1
        row["form"] += "L"
    else:
        row["drawn"] += 1
        row["points"] += POINTS_DRAW
        row[venue_points] += POINTS_DRAW
        row["form"] += "D"


def compute_standings(teams: list[Record], games: list[Record]) -> list[Record]:
    """League table from played/forfeited games; pure and deterministic.

    Games apply in chronological order so each team's form string is
    its true last five results, oldest first.
    """
    table = {int(team["id"]): _blank_row(team) for team in teams}
    counted = [g for g in games if g["status"] in ("played", "forfeited")]
    for game in sorted(counted, key=lambda g: (str(g["starts_at"]), int(g["id"]))):
        home = table[int(game["home_team_id"])]
        away = table[int(game["away_team_id"])]
        _apply_result(home, int(game["home_goals"]), int(game["away_goals"]), "home_points")
        _apply_result(away, int(game["away_goals"]), int(game["home_goals"]), "away_points")
    rows = list(table.values())
    for row in rows:
        row["goal_difference"] = row["goals_for"] - row["goals_against"]
        row["form"] = row["form"][-FORM_GAMES:]
    rows.sort(key=lambda r: (-r["points"], -r["goal_difference"], -r["goals_for"], r["team"]))
    for position, row in enumerate(rows, start=1):
        row["position"] = position
    return rows


def playoff_pairings(table: list[Record]) -> list[Record]:
    """Semifinal seeds 1v4 and 2v3 from a finished standings table."""
    if len(table) < PLAYOFF_TEAMS:
        raise ValidationError(f"playoffs need at least {PLAYOFF_TEAMS} teams")
    seeds = table[:PLAYOFF_TEAMS]
    pairings = []
    for high, low in ((seeds[0], seeds[3]), (seeds[1], seeds[2])):
        pairings.append(
            {
                "semifinal": f"{high['position']}v{low['position']}",
                "home_team_id": high["team_id"],
                "home_team": high["team"],
                "away_team_id": low["team_id"],
                "away_team": low["team"],
            }
        )
    return pairings
