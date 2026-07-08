"""Reports for hockey_club: table, positions, and summary.

Split from ``hockey_club_services`` at the read seam: league
points are summed in bound SQL per team, home and away, and
penalty corner conversion is one bound aggregate per outcome.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import hockey_club_domain as domain
from rinkline.store import Record, Store
from rinkline.store_aggregates import goal_league_table, goal_team_totals
from rinkline.store_spec import club_summary, recent_rows
from rinkline.store_spec import matches_by_surface as _matches_by_surface


def team_position(store: Store, team_id: int) -> Record:
    """One team's table standing inputs, summed in SQL."""
    team = store.get("hoc_teams", team_id)
    totals = goal_team_totals(store, "hoc_matches", team_id)
    corners = store.count("hoc_penalty_corners", {"team_id": team_id, "status": "recorded"})
    converted = store.count(
        "hoc_penalty_corners",
        {"team_id": team_id, "outcome": "goal", "status": "recorded"},
    )
    return {
        "team": team,
        **totals,
        "goal_difference": totals["goals_for"] - totals["goals_against"],
        "penalty_corners": corners,
        "penalty_corners_converted": converted,
        "penalty_corner_bp": domain.penalty_corner_bp(converted, corners),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, goal kinds, cards, and corners."""
    match = store.get("hoc_matches", match_id)
    return {
        "match": match,
        "goals_by_kind": store.group_counts(
            "hoc_goals",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.GOAL_KINDS,
        ),
        "cards_by_kind": store.group_counts(
            "hoc_cards",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.CARD_KINDS,
        ),
        "penalty_corners": store.count(
            "hoc_penalty_corners", {"match_id": match_id, "status": "recorded"}
        ),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's goals and cards, counted in SQL."""
    player = store.get("hoc_players", player_id)
    return {
        "player": player,
        "goals": int(player["goals"]),
        "cards_by_kind": store.group_counts(
            "hoc_cards",
            "kind",
            where={"player_id": player_id, "status": "recorded"},
            choices=domain.CARD_KINDS,
        ),
    }


def league_table(store: Store, limit: int) -> list[Record]:
    """Standings by league points, then goal difference."""
    return goal_league_table(store, "hoc", limit, 80)


def hockey_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pitches, teams, goals, cards, and corners in a window."""
    return club_summary(
        store,
        start=start,
        end=end,
        prefix="hoc",
        venue_table="hoc_pitches",
        venue_key="pitches_in_service",
        extras={
            "goals_by_kind": store.group_counts(
                "hoc_goals", "kind", where={"status": "recorded"}, choices=domain.GOAL_KINDS
            ),
            "cards": store.window(start, end).count("hoc_cards", "carded_at"),
            "penalty_corners": store.window(start, end).count("hoc_penalty_corners", "recorded_at"),
        },
    )


def recent_goals(store: Store, limit: int) -> list[Record]:
    """Latest hockey goals, newest first, bounded."""
    return recent_rows(
        store,
        "hoc_goals",
        "scored_at",
        limit,
        80,
        ("match_id", "team_id", "scorer_id", "kind", "minute", "quarter", "scored_at"),
    )


def goals_by_kind(store: Store) -> Record:
    """Recorded goals and cards grouped by kind, in SQL."""
    return {
        "goals_by_kind": store.group_counts(
            "hoc_goals", "kind", where={"status": "recorded"}, choices=domain.GOAL_KINDS
        ),
        "cards_by_kind": store.group_counts(
            "hoc_cards", "kind", where={"status": "recorded"}, choices=domain.CARD_KINDS
        ),
        "corners_by_outcome": store.group_counts(
            "hoc_penalty_corners",
            "outcome",
            where={"status": "recorded"},
            choices=("goal", "no_goal"),
        ),
    }


def matches_by_surface(store: Store) -> Record:
    """Matches grouped by pitch surface, counted per pitch in SQL."""
    return {
        "by_surface": _matches_by_surface(
            store, "hoc_pitches", "hoc_matches", "pitch_id", domain.PITCH_SURFACES
        )
    }
