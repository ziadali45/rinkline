"""Service layer for table_tennis: transactional domain logic.

Deuce, serve rotation, expedite, and specs live in
``table_tennis_domain``; this module keeps tables, players,
bats, matches, and games, closing a match in the transaction
that records its deciding game.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.table_tennis_domain import (
    MATCH_STATUSES,
    MEMBER_KINDS,
    NET_HEIGHT_TENTHS_MM,
    PLAYER_STATUSES,
    RUBBER_COLOURS,
    RUBBER_KINDS,
    STYLES,
    cancellation_refund_cents,
    expedite_applies,
    games_to_win,
    match_fee_cents,
    rating_delta,
    valid_final_score,
)


def add_table(store: Store, code: str, name: str, top_thickness_mm: int) -> Record:
    """Register a table; the net stands at competition height."""
    return store.add(
        "tt_tables",
        code=code,
        name=name,
        top_thickness_mm=top_thickness_mm,
        net_height_tenths_mm=NET_HEIGHT_TENTHS_MM,
    )


def add_player(store: Store, code: str, name: str, email: str, rating: int, style: str) -> Record:
    """Register a player by rating and grip style."""
    if style not in STYLES:
        raise ValidationError(f"style must be one of {', '.join(STYLES)}")
    return store.add("tt_players", code=code, name=name, email=email, rating=rating, style=style)


def add_bat(
    store: Store,
    code: str,
    owner_name: str,
    rubber_kind: str,
    forehand_colour: str,
    backhand_colour: str,
    covering_tenths_mm: int,
    blade_plies: int,
) -> Record:
    """Register a bat; covering legality is checked on the row."""
    if rubber_kind not in RUBBER_KINDS:
        raise ValidationError(f"rubber_kind must be one of {', '.join(RUBBER_KINDS)}")
    for colour in (forehand_colour, backhand_colour):
        if colour not in RUBBER_COLOURS:
            raise ValidationError(f"rubber colour must be one of {', '.join(RUBBER_COLOURS)}")
    return store.add(
        "tt_bats",
        code=code,
        owner_name=owner_name,
        rubber_kind=rubber_kind,
        forehand_colour=forehand_colour,
        backhand_colour=backhand_colour,
        covering_tenths_mm=covering_tenths_mm,
        blade_plies=blade_plies,
    )


def schedule_match(
    store: Store,
    table_id: int,
    player_one_id: int,
    player_two_id: int,
    member_kind: str,
    best_of: int,
    starts_at: str,
) -> Record:
    """Schedule a match on an in-service table."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "tt_matches",
            table_id=table_id,
            player_one_id=player_one_id,
            player_two_id=player_two_id,
            member_kind=member_kind,
            best_of=best_of,
            starts_at=starts_at,
            fee_cents=match_fee_cents(best_of, member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """Move a scheduled match to the table."""
    with store.transaction():
        match = store.get("tt_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("tt_matches", match_id, "playing")


def record_game(
    store: Store,
    match_id: int,
    points_one: int,
    points_two: int,
    minutes_played: int,
    played_at: str,
) -> Record:
    """Record a finished game; a deciding game closes the match.

    The final score must be a score a game can end on, games
    arrive in number order, and when either player reaches the
    games needed the match finishes and ratings move, all in
    one transaction.
    """
    parse_ts(played_at, "played_at")
    if not valid_final_score(points_one, points_two):
        raise ValidationError(f"{points_one}-{points_two} is not a finished game score")
    with store.transaction():
        match = store.get("tt_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        played = store.count("tt_games", {"match_id": match_id, "status": "recorded"})
        winner_id = int(
            match["player_one_id"] if points_one > points_two else match["player_two_id"]
        )
        row = store.add(
            "tt_games",
            match_id=match_id,
            game_number=played + 1,
            points_one=points_one,
            points_two=points_two,
            winner_id=winner_id,
            minutes_played=minutes_played,
            expedite=1 if expedite_applies(points_one, points_two, minutes_played) else 0,
            played_at=played_at,
        )
        games_one = int(match["games_one"]) + (1 if points_one > points_two else 0)
        games_two = int(match["games_two"]) + (1 if points_two > points_one else 0)
        needed = games_to_win(int(match["best_of"]))
        delta = 0
        if max(games_one, games_two) >= needed:
            loser_id = int(
                match["player_two_id"]
                if winner_id == int(match["player_one_id"])
                else match["player_one_id"]
            )
            winner = store.get("tt_players", winner_id)
            loser = store.get("tt_players", loser_id)
            delta = rating_delta(int(winner["rating"]), int(loser["rating"]))
            store.patch("tt_players", winner_id, rating=min(3_000, int(winner["rating"]) + delta))
            store.patch("tt_players", loser_id, rating=max(0, int(loser["rating"]) - delta))
            store.transition(
                "tt_matches",
                match_id,
                "finished",
                {"games_one": games_one, "games_two": games_two, "winner_id": winner_id},
            )
        else:
            store.patch("tt_matches", match_id, games_one=games_one, games_two=games_two)
    row["games_one"] = games_one
    row["games_two"] = games_two
    row["match_winner_id"] = winner_id if delta else 0
    row["rating_delta"] = delta
    return row


def cancel_tt_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel a table-tennis match for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("tt_matches", match_id)
        if match["status"] in ("finished", "cancelled"):
            raise ConflictError(f"match #{match_id} already {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("tt_matches", match_id, "cancelled", {"refund_cents": refund})


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, wins, games, and deuce games, in SQL."""
    player = store.get("tt_players", player_id)
    as_one = tuple(
        int(row["id"]) for row in store.list("tt_matches", where={"player_one_id": player_id})
    )
    as_two = tuple(
        int(row["id"]) for row in store.list("tt_matches", where={"player_two_id": player_id})
    )
    points_won = (
        store.sum_field("tt_games", "points_one", {"match_id": as_one, "status": "recorded"})
        if as_one
        else 0
    ) + (
        store.sum_field("tt_games", "points_two", {"match_id": as_two, "status": "recorded"})
        if as_two
        else 0
    )
    return {
        "player": player,
        "matches_finished": store.count(
            "tt_matches", {"player_one_id": player_id, "status": "finished"}
        )
        + store.count("tt_matches", {"player_two_id": player_id, "status": "finished"}),
        "wins": store.count("tt_matches", {"winner_id": player_id, "status": "finished"}),
        "games_won": store.count("tt_games", {"winner_id": player_id, "status": "recorded"}),
        "points_won": points_won,
        "expedite_games": store.count(
            "tt_games", {"winner_id": player_id, "expedite": 1, "status": "recorded"}
        ),
    }


def table_position(store: Store, table_id: int) -> Record:
    """One table's matches, games, and fees, counted in SQL."""
    table = store.get("tt_tables", table_id)
    match_ids = tuple(
        int(row["id"]) for row in store.list("tt_matches", where={"table_id": table_id})
    )
    return {
        "table": table,
        "matches_finished": store.count("tt_matches", {"table_id": table_id, "status": "finished"}),
        "matches_scheduled": store.count(
            "tt_matches", {"table_id": table_id, "status": "scheduled"}
        ),
        "games": store.count("tt_games", {"match_id": match_ids, "status": "recorded"})
        if match_ids
        else 0,
        "fees_cents": store.sum_field(
            "tt_matches",
            "fee_cents",
            {"table_id": table_id, "status": ("scheduled", "playing", "finished")},
        ),
    }


def table_tennis_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tables, matches, fees, and expedite games in a window."""
    window = store.window(start, end)
    return {
        "tables_in_service": store.count("tt_tables", {"status": "in_service"}),
        "players_by_style": store.group_counts("tt_players", "style", choices=STYLES),
        "players_by_status": store.group_counts("tt_players", "status", choices=PLAYER_STATUSES),
        "matches": window.count("tt_matches", "starts_at"),
        "matches_by_status": store.group_counts("tt_matches", "status", choices=MATCH_STATUSES),
        "fees_cents": store.sum_field(
            "tt_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "games": window.count("tt_games", "played_at"),
        "expedite_games": window.count("tt_games", "played_at", expedite=1),
        "bats_in_bag": store.count("tt_bats", {"status": "in_bag"}),
        "member_kinds": list(MEMBER_KINDS),
    }
