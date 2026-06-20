"""Reports for backgammon_club: positions and summary.

Split from ``backgammon_club_services`` at the read seam: every
count is a bound SQL aggregate, and the leaderboard is a
bounded ordered list, never a whole register folded in Python.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import backgammon_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, games, and points, in SQL."""
    player = store.get("bg_players", player_id)
    return {
        "player": player,
        "matches": store.count("bg_matches", {"player_id": player_id})
        + store.count("bg_matches", {"opponent_id": player_id}),
        "matches_won": int(player["matches_won"]),
        "games_won": store.count("bg_games", {"winner_id": player_id, "status": "recorded"}),
        "points_scored": store.sum_field(
            "bg_games", "points", {"winner_id": player_id, "status": "recorded"}
        ),
        "gammons": store.count(
            "bg_games",
            {"winner_id": player_id, "kind": ("gammon", "backgammon"), "status": "recorded"},
        ),
        "rolls": store.count("bg_rolls", {"player_id": player_id, "status": "recorded"}),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's score, Crawford standing, and game kinds."""
    match = store.get("bg_matches", match_id)
    return {
        "match": match,
        "games_recorded": store.count("bg_games", {"match_id": match_id, "status": "recorded"}),
        "games_by_kind": store.group_counts(
            "bg_games",
            "kind",
            where={"match_id": match_id, "status": "recorded"},
            choices=domain.GAME_KINDS,
        ),
        "next_is_crawford": 1
        if domain.is_crawford(
            int(match["player_points"]),
            int(match["opponent_points"]),
            int(match["target_points"]),
        )
        and not int(match["crawford_played"])
        else 0,
        "points_to_target": {
            "player": max(0, int(match["target_points"]) - int(match["player_points"])),
            "opponent": max(0, int(match["target_points"]) - int(match["opponent_points"])),
        },
    }


def board_position(store: Store, board_id: int) -> Record:
    """One board's matches by status, grouped in SQL."""
    board = store.get("bg_boards", board_id)
    return {
        "board": board,
        "matches_by_status": store.group_counts(
            "bg_matches",
            "status",
            where={"board_id": board_id},
            choices=("scheduled", "playing", "finished", "cancelled"),
        ),
        "fees_cents": store.sum_field(
            "bg_matches",
            "fee_cents",
            {"board_id": board_id, "status": ("scheduled", "playing", "finished")},
        ),
    }


def leaderboard(store: Store, limit: int) -> list[Record]:
    """Players ranked by matches won, best first, bounded."""
    if not 1 <= limit <= 100:
        raise ValidationError("limit runs 1-100")
    rows = store.list(
        "bg_players",
        where={"status": "active"},
        order="matches_won",
        descending=True,
        limit=limit,
    )
    return [
        {"code": row["code"], "rating": row["rating"], "matches_won": row["matches_won"]}
        for row in rows
    ]


def backgammon_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Boards, players, matches, games, and rolls in a window."""
    window = store.window(start, end)
    return {
        "boards_in_service": store.count("bg_boards", {"status": "in_service"}),
        "players_active": store.count("bg_players", {"status": "active"}),
        "dice_sets_in_service": store.count("bg_dice_sets", {"status": "in_service"}),
        "matches": window.count("bg_matches", "starts_at"),
        "matches_finished": store.count("bg_matches", {"status": "finished"}),
        "games": window.count("bg_games", "played_at"),
        "games_by_kind": store.group_counts(
            "bg_games", "kind", where={"status": "recorded"}, choices=domain.GAME_KINDS
        ),
        "rolls": window.count("bg_rolls", "rolled_at"),
        "fees_cents": store.sum_field(
            "bg_matches",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
    }


def recent_games(store: Store, limit: int) -> list[Record]:
    """Latest recorded games, newest first, bounded."""
    if not 1 <= limit <= 100:
        raise ValidationError("limit runs 1-100")
    rows = store.list(
        "bg_games",
        where={"status": "recorded"},
        order="played_at",
        descending=True,
        limit=limit,
    )
    return [
        {
            "match_id": row["match_id"],
            "game_number": row["game_number"],
            "winner_id": row["winner_id"],
            "kind": row["kind"],
            "cube_value": row["cube_value"],
            "points": row["points"],
            "crawford": row["crawford"],
            "played_at": row["played_at"],
        }
        for row in rows
    ]


def games_by_cube(store: Store) -> Record:
    """Recorded games grouped by cube value and kind, in SQL."""
    return {
        "by_cube": store.group_counts(
            "bg_games",
            "cube_value",
            where={"status": "recorded"},
            choices=tuple(str(value) for value in (1, 2, 4, 8, 16, 32, 64)),
        ),
        "by_kind": store.group_counts(
            "bg_games", "kind", where={"status": "recorded"}, choices=domain.GAME_KINDS
        ),
        "crawford_games": store.count("bg_games", {"status": "recorded", "crawford": 1}),
        "points_scored": store.sum_field("bg_games", "points", {"status": "recorded"}),
    }


def matches_by_target(store: Store) -> Record:
    """Matches grouped by target length and status, in SQL."""
    return {
        "by_target": store.group_counts(
            "bg_matches",
            "target_points",
            choices=tuple(str(target) for target in (3, 5, 7, 9, 11, 13, 15, 17, 21, 25)),
        ),
        "by_status": store.group_counts(
            "bg_matches",
            "status",
            choices=("scheduled", "playing", "finished", "cancelled"),
        ),
    }
