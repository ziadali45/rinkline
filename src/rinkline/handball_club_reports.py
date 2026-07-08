"""Reports for handball_club: table, positions, and summary.

Split from ``handball_club_services`` at the read seam:
league points are summed in bound SQL per team, home and
away, and seven-metre conversion is one bound aggregate
per outcome.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import handball_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_aggregates import goal_league_table, goal_team_totals
from rinkline.store_spec import club_summary, recent_rows
from rinkline.store_spec import matches_by_surface as _matches_by_surface


def team_position(store: Store, team_id: int) -> Record:
    """One team's standing inputs and throw record, in SQL."""
    team = store.get("han_teams", team_id)
    totals = goal_team_totals(store, "han_matches", team_id)
    taken = store.count("han_throws", {"team_id": team_id, "status": "recorded"})
    scored = store.count(
        "han_throws", {"team_id": team_id, "outcome": "goal", "status": "recorded"}
    )
    return {
        "team": team,
        **totals,
        "goal_difference": totals["goals_for"] - totals["goals_against"],
        "throws_taken": taken,
        "throws_scored": scored,
        "throw_conversion_bp": domain.throw_conversion_bp(scored, taken),
        "timeouts_taken": store.count("han_timeouts", {"team_id": team_id, "status": "recorded"}),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, goal kinds, sanctions, and timeouts."""
    match = store.get("han_matches", match_id)
    return {
        "match": match,
        "goals_by_kind": store.group_counts(
            "han_goals",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.GOAL_KINDS,
        ),
        "sanctions_by_kind": store.group_counts(
            "han_sanctions",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.SANCTION_KINDS,
        ),
        "throws_by_outcome": store.group_counts(
            "han_throws",
            "outcome",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.THROW_OUTCOMES,
        ),
        "timeouts": store.count("han_timeouts", {"match_id": match_id, "status": "recorded"}),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's goals, throws, and sanctions, in SQL."""
    player = store.get("han_players", player_id)
    return {
        "player": player,
        "goals": int(player["goals"]),
        "throws_taken": store.count("han_throws", {"shooter_id": player_id, "status": "recorded"}),
        "sanctions_by_kind": store.group_counts(
            "han_sanctions",
            "kind",
            where={"player_id": player_id, "status": "recorded"},
            choices=domain.SANCTION_KINDS,
        ),
    }


def league_table(store: Store, limit: int) -> list[Record]:
    """Standings by league points, then goal difference."""
    return goal_league_table(store, "han", limit, 40)


def handball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, teams, goals, throws, and sanctions in a window."""
    return club_summary(
        store,
        start=start,
        end=end,
        prefix="han",
        venue_table="han_courts",
        venue_key="courts_in_service",
        extras={
            "goals_by_kind": store.group_counts(
                "han_goals", "kind", where={"status": "recorded"}, choices=domain.GOAL_KINDS
            ),
            "throws": store.window(start, end).count("han_throws", "taken_at"),
            "sanctions": store.window(start, end).count("han_sanctions", "sanctioned_at"),
        },
    )


def recent_goals(store: Store, limit: int) -> list[Record]:
    """Latest handball goals, newest first, bounded."""
    return recent_rows(
        store,
        "han_goals",
        "scored_at",
        limit,
        40,
        ("match_id", "team_id", "scorer_id", "kind", "minute", "half", "scored_at"),
    )


def goals_by_kind(store: Store) -> Record:
    """Recorded goals, throws, and sanctions grouped, in SQL."""
    return {
        "goals_by_kind": store.group_counts(
            "han_goals", "kind", where={"status": "recorded"}, choices=domain.GOAL_KINDS
        ),
        "throws_by_outcome": store.group_counts(
            "han_throws",
            "outcome",
            where={"status": "recorded"},
            choices=domain.THROW_OUTCOMES,
        ),
        "sanctions_by_kind": store.group_counts(
            "han_sanctions",
            "kind",
            where={"status": "recorded"},
            choices=domain.SANCTION_KINDS,
        ),
    }


def matches_by_surface(store: Store) -> Record:
    """Matches grouped by court surface, counted per court in SQL."""
    return {
        "by_surface": _matches_by_surface(
            store, "han_courts", "han_matches", "court_id", domain.COURT_SURFACES
        )
    }
