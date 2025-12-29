"""Service layer for indoor bowls: transactional logic.

Constants, pure scoring rules, validators, and specs live in
``indoor_bowls_domain``; this module keeps the functions that
read and write through the store.
Reports live in ``indoor_bowls_reports``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError
from rinkline.indoor_bowls_domain import (
    coaching_fee_cents,
    end_winner,
    match_minutes,
    match_points,
    rink_fee_cents,
    shot_difference,
)
from rinkline.indoor_bowls_reports import _match_totals as _match_totals
from rinkline.indoor_bowls_reports import bowls_summary as bowls_summary
from rinkline.indoor_bowls_reports import match_position as match_position
from rinkline.indoor_bowls_reports import matches_due as matches_due
from rinkline.indoor_bowls_reports import player_position as player_position
from rinkline.indoor_bowls_reports import quote_bowls as quote_bowls
from rinkline.indoor_bowls_reports import team_position as team_position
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
