"""Service layer for scrabble_club: transactional domain logic.

Tile values, premiums, penalties, and specs live in
``scrabble_club_domain``; this module keeps players, sets,
games, plays, and challenges, with every score movement inside
the transaction that records its cause.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.scrabble_club_domain import (
    BOARD_KINDS,
    CHALLENGE_PENALTY_POINTS,
    DIVISIONS,
    GAME_STATUSES,
    MEMBER_KINDS,
    PLAYER_STATUSES,
    cancellation_refund_cents,
    clock_penalty_points,
    division_for_rating,
    game_fee_cents,
    play_score,
    rack_points,
    rating_delta,
)
from rinkline.store import Record, Store


def add_player(store: Store, code: str, name: str, email: str, rating: int) -> Record:
    """Register a player; the division follows the rating."""
    return store.add(
        "scrabble_players",
        code=code,
        name=name,
        email=email,
        rating=rating,
        division=division_for_rating(rating),
    )


def add_set(store: Store, code: str, board_kind: str) -> Record:
    """Register a full hundred-tile set with two blanks."""
    if board_kind not in BOARD_KINDS:
        raise ValidationError(f"board_kind must be one of {', '.join(BOARD_KINDS)}")
    return store.add(
        "scrabble_sets", code=code, board_kind=board_kind, tiles_count=100, blank_count=2
    )


def schedule_game(
    store: Store,
    player_one_id: int,
    player_two_id: int,
    division: str,
    member_kind: str,
    starts_at: str,
) -> Record:
    """Schedule a game; both players must stand active."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "scrabble_games",
            player_one_id=player_one_id,
            player_two_id=player_two_id,
            division=division,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=game_fee_cents(division, member_kind),
        )


def start_game(store: Store, game_id: int) -> Record:
    """Move a scheduled game onto the board."""
    with store.transaction():
        game = store.get("scrabble_games", game_id)
        if game["status"] != "scheduled":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        return store.transition("scrabble_games", game_id, "playing")


def _score_key(game: Record, player_id: int) -> str:
    return "score_one" if int(game["player_one_id"]) == player_id else "score_two"


def record_play(
    store: Store,
    game_id: int,
    player_id: int,
    word: str,
    blank_letters: str,
    letter_premiums: str,
    word_multiplier: int,
    tiles_used: int,
    played_at: str,
) -> Record:
    """Record one play; the game score moves in the same transaction."""
    parse_ts(played_at, "played_at")
    cleaned = word.strip().upper()
    score = play_score(cleaned, blank_letters, letter_premiums, word_multiplier, tiles_used)
    with store.transaction():
        row = store.add(
            "scrabble_plays",
            game_id=game_id,
            player_id=player_id,
            word=cleaned,
            blank_letters=blank_letters.strip().upper(),
            letter_premiums=letter_premiums,
            word_multiplier=word_multiplier,
            tiles_used=tiles_used,
            score_points=score,
            bingo=1 if tiles_used == 7 else 0,
            played_at=played_at,
        )
        game = store.get("scrabble_games", game_id)
        key = _score_key(game, player_id)
        store.patch("scrabble_games", game_id, **{key: int(game[key]) + score})
    row["game_score"] = int(game[key]) + score
    return row


def challenge_play(
    store: Store, play_id: int, challenger_id: int, upheld: bool, decided_at: str
) -> Record:
    """Rule on a challenge against the latest recorded play.

    Upheld, the play comes off the board and its points with it.
    Refused, the challenger pays the five-point penalty instead.
    Either way the score movement and the ruling commit together.
    """
    parse_ts(decided_at, "decided_at")
    with store.transaction():
        play = store.get("scrabble_plays", play_id)
        if play["status"] != "recorded":
            raise ConflictError(f"play #{play_id} is {play['status']}")
        game = store.get("scrabble_games", int(play["game_id"]))
        if game["status"] != "playing":
            raise ConflictError(f"game #{game['id']} is {game['status']}")
        if challenger_id == int(play["player_id"]):
            raise ValidationError("a player cannot challenge their own play")
        if challenger_id not in (int(game["player_one_id"]), int(game["player_two_id"])):
            raise ValidationError("the challenger is not in this game")
        already = store.count("scrabble_challenges", {"play_id": play_id, "status": "recorded"})
        if already:
            raise ConflictError(f"play #{play_id} already carries a ruling")
        penalty = 0 if upheld else CHALLENGE_PENALTY_POINTS
        row = store.add(
            "scrabble_challenges",
            play_id=play_id,
            challenger_id=challenger_id,
            upheld=1 if upheld else 0,
            penalty_points=penalty,
            decided_at=decided_at,
        )
        if upheld:
            key = _score_key(game, int(play["player_id"]))
            store.patch(
                "scrabble_games",
                int(game["id"]),
                **{key: int(game[key]) - int(play["score_points"])},
            )
            store.transition("scrabble_plays", play_id, "void")
        else:
            key = _score_key(game, challenger_id)
            store.patch("scrabble_games", int(game["id"]), **{key: int(game[key]) - penalty})
    row["play_score_removed"] = int(play["score_points"]) if upheld else 0
    return row


def finish_game(
    store: Store,
    game_id: int,
    rack_one: str,
    rack_two: str,
    overtime_one_seconds: int,
    overtime_two_seconds: int,
) -> Record:
    """Close a game: rack and clock penalties, then ratings move.

    Unplayed tiles come off their owner's score; when one rack is
    empty its owner also gains the other rack's value, the double
    swing. A tie moves no rating and records no winner.
    """
    rack_one_points = rack_points(rack_one)
    rack_two_points = rack_points(rack_two)
    with store.transaction():
        game = store.get("scrabble_games", game_id)
        if game["status"] != "playing":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        final_one = (
            int(game["score_one"])
            - rack_one_points
            - clock_penalty_points(overtime_one_seconds)
            + (rack_two_points if rack_one_points == 0 and not rack_one.strip() else 0)
        )
        final_two = (
            int(game["score_two"])
            - rack_two_points
            - clock_penalty_points(overtime_two_seconds)
            + (rack_one_points if rack_two_points == 0 and not rack_two.strip() else 0)
        )
        winner_id = 0
        delta = 0
        if final_one != final_two:
            one_won = final_one > final_two
            winner_id = int(game["player_one_id"] if one_won else game["player_two_id"])
            loser_id = int(game["player_two_id"] if one_won else game["player_one_id"])
            winner = store.get("scrabble_players", winner_id)
            loser = store.get("scrabble_players", loser_id)
            delta = rating_delta(
                int(winner["rating"]), int(loser["rating"]), abs(final_one - final_two)
            )
            for player, move in ((winner, delta), (loser, -delta)):
                rating = max(0, min(2_500, int(player["rating"]) + move))
                store.patch(
                    "scrabble_players",
                    int(player["id"]),
                    rating=rating,
                    division=division_for_rating(rating),
                )
        row = store.transition(
            "scrabble_games",
            game_id,
            "finished",
            {"score_one": final_one, "score_two": final_two, "winner_id": winner_id},
        )
    row["rating_delta"] = delta
    row["margin"] = abs(final_one - final_two)
    return row


def cancel_game(store: Store, game_id: int, cancelled_at: str) -> Record:
    """Cancel a game for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        game = store.get("scrabble_games", game_id)
        if game["status"] not in ("scheduled", "playing"):
            raise ConflictError(f"game #{game_id} is {game['status']}")
        refund = cancellation_refund_cents(
            int(game["fee_cents"]), str(game["starts_at"]), cancelled_at
        )
        return store.transition("scrabble_games", game_id, "cancelled", {"refund_cents": refund})


def player_position(store: Store, player_id: int) -> Record:
    """One player's games, wins, bingos, and best play, in SQL."""
    player = store.get("scrabble_players", player_id)
    plays = {"player_id": player_id, "status": "recorded"}
    best = store.latest("scrabble_plays", where=plays, order="score_points")
    return {
        "player": player,
        "games_finished": store.count(
            "scrabble_games", {"player_one_id": player_id, "status": "finished"}
        )
        + store.count("scrabble_games", {"player_two_id": player_id, "status": "finished"}),
        "wins": store.count("scrabble_games", {"winner_id": player_id, "status": "finished"}),
        "plays": store.count("scrabble_plays", plays),
        "bingos": store.count("scrabble_plays", {**plays, "bingo": 1}),
        "play_points": store.sum_field("scrabble_plays", "score_points", plays),
        "best_play": best["word"] if best else None,
        "best_score": int(best["score_points"]) if best else 0,
    }


def scrabble_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Players, games, fees, and bingos in an explicit window."""
    window = store.window(start, end)
    return {
        "players_by_division": store.group_counts(
            "scrabble_players", "division", choices=DIVISIONS
        ),
        "players_by_status": store.group_counts(
            "scrabble_players", "status", choices=PLAYER_STATUSES
        ),
        "games": window.count("scrabble_games", "starts_at"),
        "games_by_status": store.group_counts("scrabble_games", "status", choices=GAME_STATUSES),
        "fees_cents": store.sum_field(
            "scrabble_games", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "bingos": window.count("scrabble_plays", "played_at", bingo=1),
        "challenges_upheld": window.count("scrabble_challenges", "decided_at", upheld=1),
        "sets_in_service": store.count("scrabble_sets", {"status": "in_service"}),
        "member_kinds": list(MEMBER_KINDS),
    }
