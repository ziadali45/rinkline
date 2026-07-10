"""Reports for netball_club: table, positions, and summary.

Split from ``netball_club_services`` at the read seam: league
points are summed in bound SQL per team, home and away, and
only the finished-fixture standings leave the database.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import netball_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_aggregates import goal_league_table, goal_team_totals
from rinkline.store_spec import club_summary, recent_rows
from rinkline.store_spec import matches_by_surface as _matches_by_surface

QUARTER_CHOICES = ("1", "2", "3", "4")


def team_position(store: Store, team_id: int) -> Record:
    """One team's table standing inputs, summed in SQL."""
    team = store.get("net_teams", team_id)
    totals = goal_team_totals(store, "net_matches", team_id)
    return {
        "team": team,
        **totals,
        "goal_difference": totals["goals_for"] - totals["goals_against"],
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, goals by quarter, and infringements."""
    match = store.get("net_matches", match_id)
    return {
        "match": match,
        "goals_recorded": store.count("net_goals", {"match_id": match_id, "status": "recorded"}),
        "goals_by_quarter": store.group_counts(
            "net_goals",
            "quarter",
            where={"match_id": match_id, "status": "recorded"},
            choices=QUARTER_CHOICES,
        ),
        "infringements": store.count(
            "net_infringements", {"match_id": match_id, "status": "recorded"}
        ),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's goals and infringements, counted in SQL."""
    player = store.get("net_players", player_id)
    return {
        "player": player,
        "goals": int(player["goals"]),
        "infringements": store.count(
            "net_infringements", {"player_id": player_id, "status": "recorded"}
        ),
    }


def league_table(store: Store, limit: int) -> list[Record]:
    """Standings by league points, then goal difference."""
    return goal_league_table(store, "net", limit, 60)


def netball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, teams, goals by quarter, and infringements in a window."""
    return club_summary(
        store,
        start,
        end,
        "net",
        "net_courts",
        "courts_in_service",
        {
            "goals_by_quarter": store.group_counts(
                "net_goals", "quarter", where={"status": "recorded"}, choices=QUARTER_CHOICES
            ),
            "infringements": store.window(start, end).count("net_infringements", "recorded_at"),
        },
    )


def recent_goals(store: Store, limit: int) -> list[Record]:
    """Latest netball goals, newest first, bounded."""
    return recent_rows(
        store,
        "net_goals",
        "scored_at",
        limit,
        60,
        (
            "match_id",
            "team_id",
            "shooter_id",
            "centre_pass_team_id",
            "minute",
            "quarter",
            "scored_at",
        ),
    )


def goals_by_quarter(store: Store) -> Record:
    """Recorded goals grouped by quarter, counted in SQL."""
    counts = store.group_counts(
        "net_goals", "quarter", where={"status": "recorded"}, choices=QUARTER_CHOICES
    )
    return {
        "by_quarter": counts,
        "infringements_by_kind": store.group_counts(
            "net_infringements",
            "kind",
            where={"status": "recorded"},
            choices=domain.INFRINGEMENT_KINDS,
        ),
    }


def matches_by_surface(store: Store) -> Record:
    """Matches grouped by court surface, counted per court in SQL."""
    return {
        "by_surface": _matches_by_surface(
            store, "net_courts", "net_matches", "court_id", domain.COURT_SURFACES
        )
    }
