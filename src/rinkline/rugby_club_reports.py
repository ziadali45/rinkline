"""Reports for rugby_club: table, positions, and summary.

Split from ``rugby_club_services`` at the read seam: league
points are summed in bound SQL per team, home and away, and
only the finished-fixture standings leave the database.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import rugby_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_league import finished_axes
from rinkline.store_spec import matches_by_surface as _matches_by_surface
from rinkline.store_spec import require_limit


def _team_totals(store: Store, team_id: int) -> dict[str, int]:
    """League points, points, and tries for one team, in SQL."""
    finished = {"status": "finished"}
    return {
        "played": store.count("rug_matches", {"home_team_id": team_id, **finished})
        + store.count("rug_matches", {"away_team_id": team_id, **finished}),
        "league_points": store.sum_field(
            "rug_matches", "home_league_points", {"home_team_id": team_id, **finished}
        )
        + store.sum_field(
            "rug_matches", "away_league_points", {"away_team_id": team_id, **finished}
        ),
        "points_for": store.sum_field(
            "rug_matches", "home_points", {"home_team_id": team_id, **finished}
        )
        + store.sum_field("rug_matches", "away_points", {"away_team_id": team_id, **finished}),
        "points_against": store.sum_field(
            "rug_matches", "away_points", {"home_team_id": team_id, **finished}
        )
        + store.sum_field("rug_matches", "home_points", {"away_team_id": team_id, **finished}),
        "tries": store.sum_field("rug_matches", "home_tries", {"home_team_id": team_id, **finished})
        + store.sum_field("rug_matches", "away_tries", {"away_team_id": team_id, **finished}),
    }


def team_position(store: Store, team_id: int) -> Record:
    """One team's table standing inputs, summed in SQL."""
    team = store.get("rug_teams", team_id)
    totals = _team_totals(store, team_id)
    return {
        "team": team,
        **totals,
        "points_difference": totals["points_for"] - totals["points_against"],
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, scoring kinds, and cards so far."""
    match = store.get("rug_matches", match_id)
    return {
        "match": match,
        "scores_recorded": store.count("rug_scores", {"match_id": match_id, "status": "recorded"}),
        "scores_by_kind": store.group_counts(
            "rug_scores",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=tuple(domain.SCORE_POINTS),
        ),
        "cards": store.count("rug_cards", {"match_id": match_id, "status": "recorded"}),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's tries, points, and cards, in SQL."""
    player = store.get("rug_players", player_id)
    return {
        "player": player,
        "tries": int(player["tries"]),
        "points_scored": store.sum_field(
            "rug_scores", "points", {"player_id": player_id, "status": "recorded"}
        ),
        "cards": store.count("rug_cards", {"player_id": player_id, "status": "recorded"}),
    }


def league_table(store: Store, limit: int) -> list[Record]:
    """Standings by league points, then points difference.

    Only active teams are ranked, bounded by ``limit``; totals
    come from the grouped finished-fixture axes plus grouped
    tries, assembled in Python, and the sort is the table's
    own stated order.
    """
    require_limit(limit, 100)
    teams = store.list("rug_teams", where={"status": "active"}, order="code")
    choices = tuple(str(int(team["id"])) for team in teams)
    axes = finished_axes(store, "rug_matches", choices, "home_points", "away_points")
    tries = {
        side: store.group_totals(
            "rug_matches",
            f"{side}_team_id",
            f"{side}_tries",
            choices=choices,
            where={"status": "finished"},
        )
        for side in ("home", "away")
    }
    rows: list[Record] = []
    for team in teams:
        key = str(int(team["id"]))
        points_for = axes["for_home"][key] + axes["for_away"][key]
        points_against = axes["against_home"][key] + axes["against_away"][key]
        rows.append(
            {
                "code": team["code"],
                "played": axes["played_home"][key] + axes["played_away"][key],
                "league_points": axes["league_home"][key] + axes["league_away"][key],
                "points_for": points_for,
                "points_against": points_against,
                "tries": tries["home"][key] + tries["away"][key],
                "points_difference": points_for - points_against,
            }
        )
    rows.sort(
        key=lambda row: (
            -row["league_points"],
            -row["points_difference"],
            -row["tries"],
            row["code"],
        )
    )
    return rows[:limit]


def rugby_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pitches, teams, matches, scores, and cards in a window."""
    window = store.window(start, end)
    return {
        "pitches_in_service": store.count("rug_pitches", {"status": "in_service"}),
        "teams_active": store.count("rug_teams", {"status": "active"}),
        "players_active": store.count("rug_players", {"status": "active"}),
        "matches": window.count("rug_matches", "starts_at"),
        "matches_finished": store.count("rug_matches", {"status": "finished"}),
        "scores": window.count("rug_scores", "scored_at"),
        "scores_by_kind": store.group_counts(
            "rug_scores", "kind", where={"status": "recorded"}, choices=tuple(domain.SCORE_POINTS)
        ),
        "cards": window.count("rug_cards", "carded_at"),
        "fees_cents": store.sum_field(
            "rug_matches",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
    }


def recent_scores(store: Store, limit: int) -> list[Record]:
    """Latest scoring events, newest first, bounded."""
    require_limit(limit, 100)
    rows = store.list(
        "rug_scores",
        where={"status": "recorded"},
        order="scored_at",
        descending=True,
        limit=limit,
    )
    return [
        {
            "match_id": row["match_id"],
            "team_id": row["team_id"],
            "player_id": row["player_id"],
            "kind": row["kind"],
            "points": row["points"],
            "minute": row["minute"],
            "scored_at": row["scored_at"],
        }
        for row in rows
    ]


def scores_by_kind(store: Store) -> Record:
    """Recorded scoring events grouped by kind, in SQL.

    Points are summed per kind over the recorded events, so
    the share of a season's scoring that came from tries
    against the boot is one bound aggregate per kind.
    """
    counts = store.group_counts(
        "rug_scores", "kind", where={"status": "recorded"}, choices=tuple(domain.SCORE_POINTS)
    )
    return {
        "by_kind": counts,
        "points_by_kind": {
            kind: store.sum_field("rug_scores", "points", {"status": "recorded", "kind": kind})
            for kind in domain.SCORE_POINTS
        },
        "cards": store.count("rug_cards", {"status": "recorded"}),
    }


def matches_by_surface(store: Store) -> Record:
    """Matches grouped by pitch surface, one grouped join in SQL."""
    return {
        "by_surface": _matches_by_surface(
            store, "rug_pitches", "rug_matches", "pitch_id", domain.PITCH_SURFACES
        )
    }
