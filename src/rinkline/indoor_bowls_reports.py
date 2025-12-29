"""Reports for indoor bowls: due lists and positions.

Matches due, match, team, and player positions, the window
summary, and the quote, split from the transactional
services in ``indoor_bowls_services``; the end totals helper
travels with the reports that read it."""

from __future__ import annotations

from datetime import datetime

from rinkline.indoor_bowls_domain import (
    BIASES,
    COACHING_STATUSES,
    DIVISIONS,
    MATCH_STATUSES,
    PLAYER_STATUSES,
    SURFACES,
    coaching_fee_cents,
    ends_share_bp,
    handicap_adjusted,
    match_points,
    rink_fee_cents,
    shot_difference,
)
from rinkline.store import Record, Store


def _match_totals(store: Store, match_id: int) -> Record:
    """Shots and ends won by each side across recorded ends."""
    ends = store.list("bowls_ends", where={"match_id": match_id, "status": "recorded"})
    return {
        "ends_played": len(ends),
        "home_shots": sum(int(row["home_shots"]) for row in ends),
        "away_shots": sum(int(row["away_shots"]) for row in ends),
        "home_ends": sum(1 for row in ends if row["winner"] == "home"),
        "away_ends": sum(1 for row in ends if row["winner"] == "away"),
        "tied_ends": sum(1 for row in ends if row["winner"] == "tied"),
    }


def matches_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled matches starting inside a stated horizon."""
    rows = store.list_due(
        "bowls_matches", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["rink_code"] = store.get("bowls_rinks", int(row["rink_id"]))["code"]
        row["home_code"] = store.get("bowls_teams", int(row["home_team_id"]))["code"]
        row["away_code"] = store.get("bowls_teams", int(row["away_team_id"]))["code"]
    return rows


def match_position(store: Store, match_id: int) -> Record:
    """Score, ends, and points so far for one match."""
    match = store.get("bowls_matches", match_id)
    totals = _match_totals(store, match_id)
    home_points, away_points = match_points(
        int(totals["home_shots"]),
        int(totals["away_shots"]),
        int(totals["home_ends"]),
        int(totals["away_ends"]),
    )
    return {
        "match_id": match_id,
        "status": match["status"],
        "rink_code": store.get("bowls_rinks", int(match["rink_id"]))["code"],
        "home_code": store.get("bowls_teams", int(match["home_team_id"]))["code"],
        "away_code": store.get("bowls_teams", int(match["away_team_id"]))["code"],
        "ends_planned": match["ends_planned"],
        **totals,
        "home_points": home_points,
        "away_points": away_points,
        "home_ends_share_bp": (
            ends_share_bp(int(totals["home_ends"]), int(totals["ends_played"]))
            if totals["ends_played"]
            else 0
        ),
    }


def team_position(store: Store, team_id: int) -> Record:
    """Players, matches, points, and shot difference for a team."""
    team = store.get("bowls_teams", team_id)
    matches = [
        row
        for row in store.list("bowls_matches", where={"status": "completed"})
        if team_id in (int(row["home_team_id"]), int(row["away_team_id"]))
    ]
    points = 0
    shots_for = 0
    shots_against = 0
    wins = 0
    for match in matches:
        totals = _match_totals(store, int(match["id"]))
        home_points, away_points = match_points(
            int(totals["home_shots"]),
            int(totals["away_shots"]),
            int(totals["home_ends"]),
            int(totals["away_ends"]),
        )
        if int(match["home_team_id"]) == team_id:
            points += home_points
            shots_for += int(totals["home_shots"])
            shots_against += int(totals["away_shots"])
            wins += 1 if int(totals["home_shots"]) > int(totals["away_shots"]) else 0
        else:
            points += away_points
            shots_for += int(totals["away_shots"])
            shots_against += int(totals["home_shots"])
            wins += 1 if int(totals["away_shots"]) > int(totals["home_shots"]) else 0
    return {
        "team_id": team_id,
        "code": team["code"],
        "name": team["name"],
        "division": team["division"],
        "status": team["status"],
        "players": store.count("bowls_players", {"team_id": team_id}),
        "players_active": store.count("bowls_players", {"team_id": team_id, "status": "active"}),
        "matches_completed": len(matches),
        "wins": wins,
        "points": points,
        "shots_for": shots_for,
        "shots_against": shots_against,
        "shot_difference": shots_for - shots_against,
    }


def player_position(store: Store, player_id: int) -> Record:
    """Team, handicap, and coaching for one player."""
    player = store.get("bowls_players", player_id)
    return {
        "player_id": player_id,
        "name": player["name"],
        "status": player["status"],
        "team_code": store.get("bowls_teams", int(player["team_id"]))["code"],
        "handicap": player["handicap"],
        "adjusted_12_shots": handicap_adjusted(12, int(player["handicap"])),
        "coaching_booked": store.count("bowls_coaching", {"player_id": player_id}),
        "coaching_fees_cents": store.sum_field(
            "bowls_coaching", "fee_cents", {"player_id": player_id, "status": "held"}
        ),
    }


def bowls_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Rinks, teams, matches, ends, and coaching in a window."""
    window = store.window(start, end)
    return {
        "rinks_by_surface": store.group_counts("bowls_rinks", "surface", choices=SURFACES),
        "teams_by_division": store.group_counts("bowls_teams", "division", choices=DIVISIONS),
        "players_by_status": store.group_counts("bowls_players", "status", choices=PLAYER_STATUSES),
        "matches": window.count("bowls_matches", "starts_at"),
        "matches_by_status": store.group_counts("bowls_matches", "status", choices=MATCH_STATUSES),
        "match_fees_cents": window.total(
            "bowls_matches", "fee_cents", "starts_at", status="completed"
        ),
        "ends": window.count("bowls_ends", "recorded_at", status="recorded"),
        "home_shots": window.total("bowls_ends", "home_shots", "recorded_at", status="recorded"),
        "away_shots": window.total("bowls_ends", "away_shots", "recorded_at", status="recorded"),
        "sets_by_bias": store.group_counts("bowls_sets", "bias", choices=BIASES),
        "coaching": window.count("bowls_coaching", "starts_at"),
        "coaching_by_status": store.group_counts(
            "bowls_coaching", "status", choices=COACHING_STATUSES
        ),
    }


def quote_bowls(
    division: str, minutes: int, home_shots: int, away_shots: int, players: int
) -> Record:
    """Rink fee, coaching share, and points for a match shape."""
    home_points, away_points = match_points(home_shots, away_shots, 10, 8)
    return {
        "rink_fee_cents": rink_fee_cents(minutes, division),
        "coaching_fee_cents": coaching_fee_cents(minutes, players),
        "home_points": home_points,
        "away_points": away_points,
        "shot_difference": shot_difference(home_shots, away_shots),
    }
