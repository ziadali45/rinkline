"""Reports for lacrosse_club: table, positions, and summary.

Split from ``lacrosse_club_services`` at the read seam:
league points are summed in bound SQL per team, home and
away, and faceoff wins are counted per team in SQL.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import lacrosse_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_aggregates import finished_team_totals, league_table_rows
from rinkline.store_spec import club_summary, recent_rows
from rinkline.store_spec import matches_by_surface as _matches_by_surface


def team_position(store: Store, team_id: int) -> Record:
    """One team's standing inputs and faceoff record, in SQL."""
    team = store.get("lac_teams", team_id)
    totals = finished_team_totals(store, "lac_matches", team_id, "home_points", "away_points")
    return {
        "team": team,
        **totals,
        "point_difference": totals["points_for"] - totals["points_against"],
        "faceoffs_won": store.count(
            "lac_faceoffs", {"winner_team_id": team_id, "status": "recorded"}
        ),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, goal kinds, penalties, and faceoffs."""
    match = store.get("lac_matches", match_id)
    return {
        "match": match,
        "goals_by_kind": store.group_counts(
            "lac_goals",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=tuple(domain.GOAL_POINTS),
        ),
        "penalties_by_kind": store.group_counts(
            "lac_penalties",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.PENALTY_KINDS,
        ),
        "faceoffs": store.count("lac_faceoffs", {"match_id": match_id, "status": "recorded"}),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's goals, assists, points, and penalties."""
    player = store.get("lac_players", player_id)
    return {
        "player": player,
        "goals": int(player["goals"]),
        "assists": int(player["assists"]),
        "points_scored": store.sum_field(
            "lac_goals", "points", {"scorer_id": player_id, "status": "recorded"}
        ),
        "personal_fouls": store.count(
            "lac_penalties",
            {"player_id": player_id, "kind": "personal", "status": "recorded"},
        ),
        "faceoffs_won": store.count(
            "lac_faceoffs", {"winner_player_id": player_id, "status": "recorded"}
        ),
    }


def league_table(store: Store, limit: int) -> list[Record]:
    """Standings by league points, then point difference.

    Only active teams are ranked, bounded by ``limit``; each
    team's totals are SQL sums, and the sort is the table's
    own stated order.
    """
    return league_table_rows(
        store,
        "lac_teams",
        "lac_matches",
        "home_points",
        "away_points",
        limit,
        50,
        "points_for",
        "points_against",
        "point_difference",
    )


def lacrosse_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fields, teams, goals, penalties, and faceoffs in a window."""
    return club_summary(
        store,
        start,
        end,
        "lac",
        "lac_fields",
        "fields_in_service",
        {
            "goals_by_kind": store.group_counts(
                "lac_goals",
                "kind",
                where={"status": "recorded"},
                choices=tuple(domain.GOAL_POINTS),
            ),
            "penalties": store.window(start, end).count("lac_penalties", "called_at"),
            "faceoffs": store.window(start, end).count("lac_faceoffs", "taken_at"),
        },
    )


def recent_goals(store: Store, limit: int) -> list[Record]:
    """Latest lacrosse goals, newest first, bounded."""
    return recent_rows(
        store,
        "lac_goals",
        "scored_at",
        limit,
        50,
        (
            "match_id",
            "team_id",
            "scorer_id",
            "assist_player_id",
            "kind",
            "points",
            "minute",
            "scored_at",
        ),
    )


def goals_by_kind(store: Store) -> Record:
    """Recorded goals grouped by kind, points summed in SQL."""
    return {
        "by_kind": store.group_counts(
            "lac_goals", "kind", where={"status": "recorded"}, choices=tuple(domain.GOAL_POINTS)
        ),
        "points_by_kind": {
            kind: store.sum_field("lac_goals", "points", {"status": "recorded", "kind": kind})
            for kind in domain.GOAL_POINTS
        },
        "penalties_by_kind": store.group_counts(
            "lac_penalties", "kind", where={"status": "recorded"}, choices=domain.PENALTY_KINDS
        ),
    }


def matches_by_surface(store: Store) -> Record:
    """Matches grouped by field surface, counted per field in SQL."""
    return {
        "by_surface": _matches_by_surface(
            store, "lac_fields", "lac_matches", "field_id", domain.FIELD_SURFACES
        )
    }
