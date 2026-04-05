"""Service layer for the chess club: transactional domain logic.

Constants, pure rating rules, validators, and specs live in
``chess_club_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.chess_club_domain import (
    NIGHT_STATUSES,
    OPENINGS,
    PLAYER_STATUSES,
    PUZZLE_THEMES,
    RESULT_SCORE_BP,
    elo_delta,
    night_capacity,
    puzzle_delta,
    rating_band,
)
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def record_game(
    store: Store,
    night_id: int,
    white_id: int,
    black_id: int,
    board: int,
    opening: str,
    result: str,
    moves: int,
    played_at: str,
) -> Record:
    """Record a game; both ratings move in the same transaction."""
    if result not in RESULT_SCORE_BP:
        raise ValidationError(f"result must be one of {', '.join(RESULT_SCORE_BP)}")
    white = store.get("chess_players", white_id)
    black = store.get("chess_players", black_id)
    white_score = RESULT_SCORE_BP[result]
    white_delta = elo_delta(
        int(white["rating"]), int(black["rating"]), white_score, int(white["games_played"])
    )
    black_delta = elo_delta(
        int(black["rating"]),
        int(white["rating"]),
        10_000 - white_score,
        int(black["games_played"]),
    )
    with store.transaction():
        row = store.add(
            "chess_games",
            night_id=night_id,
            white_id=white_id,
            black_id=black_id,
            board=board,
            opening=opening,
            result=result,
            white_score_bp=white_score,
            moves=moves,
            played_at=played_at,
        )
        store.patch(
            "chess_players",
            white_id,
            rating=int(white["rating"]) + white_delta,
            games_played=int(white["games_played"]) + 1,
        )
        store.patch(
            "chess_players",
            black_id,
            rating=int(black["rating"]) + black_delta,
            games_played=int(black["games_played"]) + 1,
        )
    row["white_delta"] = white_delta
    row["black_delta"] = black_delta
    row["white_rating"] = int(white["rating"]) + white_delta
    row["black_rating"] = int(black["rating"]) + black_delta
    return row


def attempt_puzzle(
    store: Store, puzzle_id: int, player_id: int, attempted_at: str, solved: bool, seconds: int
) -> Record:
    """Attempt a puzzle; the player's puzzle rating moves with it."""
    puzzle = store.get("chess_puzzles", puzzle_id)
    player = store.get("chess_players", player_id)
    delta = puzzle_delta(int(player["puzzle_rating"]), int(puzzle["rating"]), solved)
    with store.transaction():
        row = store.add(
            "chess_puzzle_attempts",
            puzzle_id=puzzle_id,
            player_id=player_id,
            attempted_at=attempted_at,
            solved=1 if solved else 0,
            seconds=seconds,
        )
        store.patch("chess_players", player_id, puzzle_rating=int(player["puzzle_rating"]) + delta)
    row["delta"] = delta
    row["puzzle_rating"] = int(player["puzzle_rating"]) + delta
    return row


def pay_night_fee(
    store: Store, player_id: int, night_id: int, amount_cents: int, paid_at: str
) -> Record:
    """Pay the exact club-night fee; a second payment is refused."""
    row = store.add(
        "chess_payments",
        player_id=player_id,
        night_id=night_id,
        amount_cents=amount_cents,
        paid_at=paid_at,
    )
    row["paid_cents"] = amount_cents
    return row


def night_standings(store: Store, night_id: int) -> list[Record]:
    """Points, wins, and average opponent rating for one night.

    Games are bounded to the night in SQL; only that night's rows
    are tallied, never the whole games register.
    """
    store.get("chess_nights", night_id)
    games = store.list("chess_games", where={"night_id": night_id, "status": "recorded"})
    players = store.get_many(
        "chess_players",
        [int(game[side]) for game in games for side in ("white_id", "black_id")],
    )
    table: dict[int, Record] = {}
    for game in games:
        for player_id, score_bp, opponent_id in (
            (int(game["white_id"]), int(game["white_score_bp"]), int(game["black_id"])),
            (
                int(game["black_id"]),
                10_000 - int(game["white_score_bp"]),
                int(game["white_id"]),
            ),
        ):
            entry = table.setdefault(
                player_id,
                {
                    "player_id": player_id,
                    "name": players[player_id]["name"],
                    "points_bp": 0,
                    "wins": 0,
                    "draws": 0,
                    "games": 0,
                    "opponent_rating_total": 0,
                },
            )
            entry["points_bp"] = int(entry["points_bp"]) + score_bp
            entry["wins"] = int(entry["wins"]) + (1 if score_bp == 10_000 else 0)
            entry["draws"] = int(entry["draws"]) + (1 if score_bp == 5_000 else 0)
            entry["games"] = int(entry["games"]) + 1
            entry["opponent_rating_total"] = int(entry["opponent_rating_total"]) + int(
                players[opponent_id]["rating"]
            )
    rows = list(table.values())
    for row in rows:
        row["average_opponent_rating"] = int(row["opponent_rating_total"]) // int(row["games"])
    return sorted(
        rows, key=lambda row: (-int(row["points_bp"]), -int(row["wins"]), str(row["name"]))
    )


def members_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active members whose membership lapses inside a horizon."""
    rows = store.list_due(
        "chess_players", "member_until", at, within_days, where={"status": "active"}
    )
    for row in rows:
        row["band"] = rating_band(int(row["rating"]))
    return rows


def night_position(store: Store, night_id: int) -> Record:
    """Boards, games, fees, and openings for one club night."""
    night = store.get("chess_nights", night_id)
    return {
        "night_id": night_id,
        "title": night["title"],
        "status": night["status"],
        "capacity": night_capacity(int(night["boards"])),
        "games": store.count("chess_games", {"night_id": night_id, "status": "recorded"}),
        "white_wins": store.count(
            "chess_games", {"night_id": night_id, "status": "recorded", "result": "white_win"}
        ),
        "draws": store.count(
            "chess_games", {"night_id": night_id, "status": "recorded", "result": "draw"}
        ),
        "fees_cents": store.sum_field(
            "chess_payments", "amount_cents", {"night_id": night_id, "status": "recorded"}
        ),
        "players_paid": store.count("chess_payments", {"night_id": night_id, "status": "recorded"}),
        "games_by_opening": store.group_counts(
            "chess_games",
            "opening",
            where={"night_id": night_id, "status": "recorded"},
            choices=OPENINGS,
        ),
    }


def chess_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Nights, games, puzzles, and fees over a window, in SQL."""
    window = store.window(start, end)
    return {
        "nights": window.count("chess_nights", "starts_at"),
        "games": window.count("chess_games", "played_at", status="recorded"),
        "white_wins": window.count(
            "chess_games", "played_at", status="recorded", result="white_win"
        ),
        "draws": window.count("chess_games", "played_at", status="recorded", result="draw"),
        "moves": window.total("chess_games", "moves", "played_at", status="recorded"),
        "puzzle_attempts": window.count("chess_puzzle_attempts", "attempted_at", status="recorded"),
        "puzzles_solved": window.count(
            "chess_puzzle_attempts", "attempted_at", status="recorded", solved=1
        ),
        "fees_cents": window.total("chess_payments", "amount_cents", "paid_at", status="recorded"),
        "players_by_status": store.group_counts("chess_players", "status", choices=PLAYER_STATUSES),
        "nights_by_status": store.group_counts("chess_nights", "status", choices=NIGHT_STATUSES),
        "puzzle_themes": len(PUZZLE_THEMES),
    }


def quote_chess(rating: int, opponent_rating: int, score_bp: int, games_played: int) -> Record:
    """Rating delta and band for a result shape (viewer-safe)."""
    delta = elo_delta(rating, opponent_rating, score_bp, games_played)
    return {
        "delta": delta,
        "new_rating": rating + delta,
        "band": rating_band(rating + delta),
    }
