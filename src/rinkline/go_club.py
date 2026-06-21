"""Go club: handicap stones, komi, coordinates, territory.

Rules unique to this slice:
- Handicap stones and komi are derived from the two registered
  ranks, in the validator and the service alike: a one-rank gap
  is an even game at 6.5 komi, a wider gap gives black stones
  and leaves only the half point that breaks the tie.
- Scores are exact half-points, so territory, prisoners, and
  komi decide a game without a float ever rounding the margin.
- Move coordinates skip the letter I, alternation follows the
  handicap (white first after stones are placed), and a ko
  recapture on the very next move is refused.
- Player names, emails, and ranks make the registers
  manager-only, while recording moves is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.go_club_domain import (
    BOARD_SIZES,
    BOARD_SPEC,
    BOARD_WOODS,
    COLUMNS,
    EVEN_KOMI_HALF_POINTS,
    HANDICAP_KOMI_HALF_POINTS,
    MATCH_SPEC,
    MAX_HANDICAP_STONES,
    MEMBER_KINDS,
    MOVE_SPEC,
    PLAYER_SPEC,
    RESULT_KINDS,
    RESULT_SPEC,
    SPECS,
    STONE_SET_SPEC,
    cancellation_refund_cents,
    clock_share_bp,
    coordinate_name,
    first_colour,
    handicap_placement,
    handicap_stones,
    komi_half_points,
    match_fee_cents,
    parse_coordinate,
    prisoner_swing,
    quote_go,
    rank_gap_text,
    rank_value,
    result_text,
    score_half_points,
    score_margin_band,
    territory_share_bp,
    thinking_seconds,
    winner_by_score,
)
from rinkline.go_club_reports import (
    board_position,
    go_summary,
    ladder,
    match_position,
    matches_by_board_size,
    player_position,
    recent_results,
    results_by_winner,
)
from rinkline.go_club_services import (
    add_board,
    add_player,
    add_stone_set,
    cancel_match,
    record_move,
    record_result,
    schedule_match,
    start_match,
    void_move,
)

__all__ = [
    "BOARD_SIZES",
    "BOARD_SPEC",
    "BOARD_WOODS",
    "COLUMNS",
    "COMMANDS",
    "EVEN_KOMI_HALF_POINTS",
    "HANDICAP_KOMI_HALF_POINTS",
    "MATCH_SPEC",
    "MAX_HANDICAP_STONES",
    "MEMBER_KINDS",
    "MOVE_SPEC",
    "PLAYER_SPEC",
    "RESULT_KINDS",
    "RESULT_SPEC",
    "SPECS",
    "STONE_SET_SPEC",
    "add_board",
    "add_player",
    "add_stone_set",
    "board_position",
    "cancel_match",
    "cancellation_refund_cents",
    "clock_share_bp",
    "coordinate_name",
    "first_colour",
    "go_summary",
    "handicap_placement",
    "handicap_stones",
    "komi_half_points",
    "ladder",
    "match_fee_cents",
    "match_position",
    "matches_by_board_size",
    "parse_coordinate",
    "player_position",
    "prisoner_swing",
    "quote_go",
    "rank_gap_text",
    "rank_value",
    "recent_results",
    "record_move",
    "record_result",
    "result_text",
    "results_by_winner",
    "schedule_match",
    "score_half_points",
    "score_margin_band",
    "start_match",
    "territory_share_bp",
    "thinking_seconds",
    "void_move",
    "winner_by_score",
]

catalogue = commands.catalogue_of(
    board_sizes=BOARD_SIZES,
    board_woods=BOARD_WOODS,
    columns=COLUMNS,
    member_kinds=MEMBER_KINDS,
    result_kinds=RESULT_KINDS,
)
list_boards = commands.lister("go_boards", filters=("wood", "status"), int_filters=("board_size",))
list_players = commands.lister("go_players", filters=("status", "rank"))
list_stone_sets = commands.lister("go_stone_sets", filters=("material", "status"))
list_matches = commands.lister(
    "go_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("board_id", "black_id", "white_id"),
)
list_moves = commands.lister(
    "go_moves", order="played_at", filters=("status", "colour"), int_filters=("match_id",)
)
list_results = commands.lister(
    "go_results", order="recorded_at", filters=("status", "kind"), int_filters=("match_id",)
)
board_add = commands.delegate(add_board, "code", "name", "board_size:int", "wood")
board_sideline = commands.transitioner("go_boards", "out_of_service")
board_return = commands.transitioner("go_boards", "in_service")
board_retire = commands.transitioner("go_boards", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "rank")
player_suspend = commands.transitioner("go_players", "suspended")
player_reinstate = commands.transitioner("go_players", "active")
player_retire = commands.transitioner("go_players", "retired")
stones_add = commands.delegate(add_stone_set, "code", "material", "diameter_tenths_mm:int")
stones_sideline = commands.transitioner("go_stone_sets", "out_of_service")
stones_return = commands.transitioner("go_stone_sets", "in_service")
stones_retire = commands.transitioner("go_stone_sets", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "board_id:int",
    "black_id:int",
    "white_id:int",
    "starts_at",
    "member_kind",
    "main_minutes:int",
    "byoyomi_periods:int",
    "byoyomi_seconds:int",
)
match_start = commands.delegate(start_match, "id:int")
move = commands.delegate(
    record_move, "match_id:int", "colour", "coordinate", "captures:int", "played_at"
)
result = commands.delegate(
    record_result,
    "match_id:int",
    "kind",
    "black_territory:int",
    "white_territory:int",
    "black_prisoners:int",
    "white_prisoners:int",
    "winner_colour",
    "recorded_at",
)
move_void = commands.delegate(void_move, "id:int")
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(match_position, "id:int")
player = commands.delegate(player_position, "id:int")
board = commands.delegate(board_position, "id:int")
ladder_cmd = commands.delegate(ladder, "limit:int")
quote = commands.calculator(quote_go, "black_rank", "white_rank", "member_kind")
recent = commands.delegate(recent_results, "limit:int")
winners = commands.delegate(results_by_winner)
sizes = commands.delegate(matches_by_board_size)
summary = commands.delegate(go_summary, "window")

COMMANDS = commands.registry(
    "go",
    ("catalogue", "Board sizes, woods, columns, member kinds.", catalogue),
    ("quote", "Handicap stones, komi, and match fee.", quote),
    ("boards", "Boards by size and wood (manager).", list_boards),
    ("players", "Players with ranks (manager).", list_players),
    ("stone-sets", "Stone sets (manager).", list_stone_sets),
    ("matches", "Matches by status (manager).", list_matches),
    ("moves", "Recorded moves (manager).", list_moves),
    ("results", "Recorded results (manager).", list_results),
    ("position", "Match moves and captures (manager).", position),
    ("player-position", "Player matches and wins (manager).", player),
    ("board-position", "Board matches by status (manager).", board),
    ("ladder", "Players ranked by wins (manager).", ladder_cmd),
    ("recent-results", "Latest results as scoresheet text (manager).", recent),
    ("winners", "Results by winner and kind (manager).", winners),
    ("sizes", "Matches by goban size (manager).", sizes),
    ("summary", "Go club summary (manager).", summary),
    ("board-add", "Register a board by size and wood.", board_add),
    ("board-sideline", "Sideline a board.", board_sideline),
    ("board-return", "Return a board to service.", board_return),
    ("board-retire", "Retire a board for good.", board_retire),
    ("player-add", "Register a player at a rank.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("stones-add", "Register a stone set.", stones_add),
    ("stones-sideline", "Sideline a stone set.", stones_sideline),
    ("stones-return", "Return a stone set to service.", stones_return),
    ("stones-retire", "Retire a stone set for good.", stones_retire),
    ("match-schedule", "Book a match on a board.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("move", "Record one move by coordinate.", move),
    ("result", "Record the result and close the match.", result),
    ("move-void", "Void the latest recorded move.", move_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
