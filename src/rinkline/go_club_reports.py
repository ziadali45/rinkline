"""Reports for go_club: positions, ladder, and summary.

Split from ``go_club_services`` at the read seam: every count
here is a bound SQL aggregate or a bounded list, never a whole
register folded in Python.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import go_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, wins, and captures, in SQL."""
    player = store.get("go_players", player_id)
    as_black = store.count("go_matches", {"black_id": player_id})
    as_white = store.count("go_matches", {"white_id": player_id})
    finished = store.count(
        "go_matches", {"black_id": player_id, "status": "finished"}
    ) + store.count("go_matches", {"white_id": player_id, "status": "finished"})
    return {
        "player": player,
        "matches": as_black + as_white,
        "matches_finished": finished,
        "wins": int(player["wins"]),
        "handicap_matches": store.count_compared(
            "go_matches", "handicap_stones", ">", 0, where={"black_id": player_id}
        ),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's move count, captures, and clock so far."""
    match = store.get("go_matches", match_id)
    captures = {
        colour: store.sum_field(
            "go_moves",
            "captures",
            {"match_id": match_id, "colour": colour, "status": "recorded"},
        )
        for colour in ("black", "white")
    }
    latest = store.latest(
        "go_moves", where={"match_id": match_id, "status": "recorded"}, order="move_number"
    )
    return {
        "match": match,
        "moves_recorded": store.count("go_moves", {"match_id": match_id, "status": "recorded"}),
        "captures": captures,
        "last_move": latest["coordinate"] if latest else None,
        "thinking_seconds_each": domain.thinking_seconds(
            int(match["main_minutes"]),
            int(match["byoyomi_periods"]),
            int(match["byoyomi_seconds"]),
        ),
    }


def board_position(store: Store, board_id: int) -> Record:
    """One board's matches by status, grouped in SQL."""
    board = store.get("go_boards", board_id)
    return {
        "board": board,
        "matches_by_status": store.group_counts(
            "go_matches",
            "status",
            where={"board_id": board_id},
            choices=("scheduled", "playing", "finished", "cancelled"),
        ),
        "handicap_matches": store.count_compared(
            "go_matches", "handicap_stones", ">", 0, where={"board_id": board_id}
        ),
    }


def ladder(store: Store, limit: int) -> list[Record]:
    """Players ranked by registered wins, best first, bounded."""
    if not 1 <= limit <= 100:
        raise ValidationError("limit runs 1-100")
    rows = store.list(
        "go_players", where={"status": "active"}, order="wins", descending=True, limit=limit
    )
    return [{"code": row["code"], "rank": row["rank"], "wins": row["wins"]} for row in rows]


def go_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Boards, players, matches, moves, and results in a window."""
    window = store.window(start, end)
    return {
        "boards_by_size": {
            str(size): store.count("go_boards", {"board_size": size}) for size in domain.BOARD_SIZES
        },
        "players_active": store.count("go_players", {"status": "active"}),
        "stone_sets_in_service": store.count("go_stone_sets", {"status": "in_service"}),
        "matches": window.count("go_matches", "starts_at"),
        "matches_finished": store.count("go_matches", {"status": "finished"}),
        "moves": window.count("go_moves", "played_at"),
        "results": window.count("go_results", "recorded_at"),
        "results_by_kind": store.group_counts(
            "go_results",
            "kind",
            where={"status": "recorded"},
            choices=("score", "resignation", "timeout", "forfeit"),
        ),
        "fees_cents": store.sum_field(
            "go_matches",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
    }


def recent_results(store: Store, limit: int) -> list[Record]:
    """Latest recorded results, newest first, bounded.

    The result text is derived from kind, winner, and margin
    in half-points, so the club book reads B+1.5 or W+R
    exactly as the count settled it.
    """
    if not 1 <= limit <= 100:
        raise ValidationError("limit runs 1-100")
    rows = store.list(
        "go_results",
        where={"status": "recorded"},
        order="recorded_at",
        descending=True,
        limit=limit,
    )
    return [
        {
            "match_id": row["match_id"],
            "kind": row["kind"],
            "result": domain.result_text(
                str(row["kind"]), str(row["winner_colour"]), int(row["margin_half_points"])
            ),
            "recorded_at": row["recorded_at"],
        }
        for row in rows
    ]


def results_by_winner(store: Store) -> Record:
    """Recorded results grouped by winner and kind, in SQL."""
    return {
        "by_winner": store.group_counts(
            "go_results",
            "winner_colour",
            where={"status": "recorded"},
            choices=("black", "white"),
        ),
        "by_kind": store.group_counts(
            "go_results",
            "kind",
            where={"status": "recorded"},
            choices=("score", "resignation", "timeout", "forfeit"),
        ),
        "margin_half_points": store.sum_field(
            "go_results", "margin_half_points", {"status": "recorded", "kind": "score"}
        ),
    }


def matches_by_board_size(store: Store) -> Record:
    """Matches grouped by goban size, counted per board in SQL.

    Boards are few and named; each board's match count is a
    bound count, summed into its size bucket here.
    """
    by_size: dict[str, int] = {str(size): 0 for size in domain.BOARD_SIZES}
    for board in store.list("go_boards", order="code"):
        by_size[str(board["board_size"])] += store.count(
            "go_matches", {"board_id": int(board["id"])}
        )
    return {"by_board_size": by_size}
