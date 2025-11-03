"""Service layer for indoor bowls: transactional logic.

Constants, pure scoring rules, validators, and specs live in
``indoor_bowls_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ConflictError
from rinkline.indoor_bowls_domain import (
    BIASES,
    COACHING_STATUSES,
    DIVISIONS,
    MATCH_STATUSES,
    PLAYER_STATUSES,
    SURFACES,
    coaching_fee_cents,
    end_winner,
    ends_share_bp,
    handicap_adjusted,
    match_minutes,
    match_points,
    rink_fee_cents,
    shot_difference,
)
from rinkline.store import Record, Store


def schedule_match(
    store: Store,
    rink_id: int,
    home_team_id: int,
    away_team_id: int,
    starts_at: str,
    ends_at: str,
    ends_planned: int,
) -> Record:
    """Schedule a match; rink and team clashes refused live."""
    home = store.get("bowls_teams", home_team_id)
    minutes = match_minutes(starts_at, ends_at)
    fee = rink_fee_cents(minutes, str(home["division"]))
    row = store.add(
        "bowls_matches",
        rink_id=rink_id,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        starts_at=starts_at,
        ends_at=ends_at,
        ends_planned=ends_planned,
        fee_cents=fee,
    )
    row["fee_cents"] = fee
    row["minutes"] = minutes
    row["home_code"] = home["code"]
    row["away_code"] = store.get("bowls_teams", away_team_id)["code"]
    return row


def start_match(store: Store, match_id: int) -> Record:
    """Start a scheduled match; its rink moves to in use."""
    match = store.get_in("bowls_matches", match_id, ("scheduled",), "bowls match")
    with store.transaction():
        row = store.transition("bowls_matches", match_id, "in_play")
        rink = store.get("bowls_rinks", int(match["rink_id"]))
        if rink["status"] == "available":
            store.transition("bowls_rinks", int(match["rink_id"]), "in_use")
    return row


def record_end(
    store: Store, match_id: int, home_shots: int, away_shots: int, recorded_at: str
) -> Record:
    """Record the next end; sequence and winner computed exact."""
    match = store.get_in("bowls_matches", match_id, ("scheduled", "in_play"), "bowls match")
    played = store.count("bowls_ends", {"match_id": match_id, "status": "recorded"})
    winner = end_winner(home_shots, away_shots)
    with store.transaction():
        if match["status"] == "scheduled":
            store.transition("bowls_matches", match_id, "in_play")
        row = store.add(
            "bowls_ends",
            match_id=match_id,
            end_number=played + 1,
            home_shots=home_shots,
            away_shots=away_shots,
            winner=winner,
            recorded_at=recorded_at,
        )
    totals = _match_totals(store, match_id)
    row["winner"] = winner
    row["home_total"] = totals["home_shots"]
    row["away_total"] = totals["away_shots"]
    row["ends_left"] = int(match["ends_planned"]) - played - 1
    return row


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


def finish_match(store: Store, match_id: int) -> Record:
    """Finish a match once every planned end is recorded."""
    match = store.get_in("bowls_matches", match_id, ("in_play",), "bowls match")
    totals = _match_totals(store, match_id)
    if int(totals["ends_played"]) < int(match["ends_planned"]):
        raise ConflictError(f"match holds {totals['ends_played']} of {match['ends_planned']} ends")
    home_points, away_points = match_points(
        int(totals["home_shots"]),
        int(totals["away_shots"]),
        int(totals["home_ends"]),
        int(totals["away_ends"]),
    )
    with store.transaction():
        row = store.transition("bowls_matches", match_id, "completed")
        rink = store.get("bowls_rinks", int(match["rink_id"]))
        if rink["status"] == "in_use":
            store.transition("bowls_rinks", int(match["rink_id"]), "available")
    row.update(totals)
    row["home_points"] = home_points
    row["away_points"] = away_points
    row["shot_difference"] = shot_difference(int(totals["home_shots"]), int(totals["away_shots"]))
    return row


def abandon_match(store: Store, match_id: int) -> Record:
    """Abandon an in-play match; the rink is freed either way."""
    match = store.get_in("bowls_matches", match_id, ("in_play",), "bowls match")
    with store.transaction():
        row = store.transition("bowls_matches", match_id, "abandoned")
        rink = store.get("bowls_rinks", int(match["rink_id"]))
        if rink["status"] == "in_use":
            store.transition("bowls_rinks", int(match["rink_id"]), "available")
    return row


def book_coaching(
    store: Store,
    player_id: int,
    coach_name: str,
    starts_at: str,
    ends_at: str,
    players: int,
) -> Record:
    """Book coaching; the fee splits across the sharing players."""
    minutes = match_minutes(starts_at, ends_at)
    fee = coaching_fee_cents(minutes, players)
    row = store.add(
        "bowls_coaching",
        player_id=player_id,
        coach_name=coach_name,
        starts_at=starts_at,
        ends_at=ends_at,
        players=players,
        fee_cents=fee,
    )
    row["fee_cents"] = fee
    row["minutes"] = minutes
    row["player_name"] = store.get("bowls_players", player_id)["name"]
    return row


def hold_coaching(store: Store, coaching_id: int) -> Record:
    """Mark a booked coaching session as held."""
    return store.transition("bowls_coaching", coaching_id, "held")


def loan_set(store: Store, set_id: int) -> Record:
    """Loan a set of bowls from the club rack."""
    return store.transition("bowls_sets", set_id, "on_loan")


def return_set(store: Store, set_id: int) -> Record:
    """Return a loaned set of bowls to the rack."""
    return store.transition("bowls_sets", set_id, "available")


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
