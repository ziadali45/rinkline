"""Backgammon club: pip counts, the cube, and Crawford.

Rules unique to this slice:
- A game's kind is read off the loser's checkers — borne off,
  on the bar, or still in the winner's home board — and its
  points are cube times multiplier, recomputed in the
  validator so a typed total cannot flatter the winner.
- Pip counts are parsed from a point-by-point position that
  must account for all fifteen checkers; the opening position
  counts 167 and a checker on the bar counts twenty-five.
- The first game after a player reaches one short of the
  target is the Crawford game: the cube is dead at one, and
  only the game after it may double again.
- Player names, emails, and ratings make the registers
  manager-only, while recording games is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.backgammon_club_domain import (
    BOARD_MATERIALS,
    BOARD_SPEC,
    CHECKERS_PER_SIDE,
    CUBE_VALUES,
    DICE_SPEC,
    GAME_KINDS,
    GAME_SPEC,
    KIND_MULTIPLIER,
    MATCH_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    ROLL_SPEC,
    SPECS,
    anchor_points,
    bearoff_share_bp,
    blot_count,
    cancellation_refund_cents,
    cube_dead,
    cube_ok,
    dice_moves,
    doubled_cube,
    game_points,
    gammon_share_bp,
    is_crawford,
    kind_for,
    made_points,
    match_fee_cents,
    opening_pip_count,
    parse_position,
    pip_count,
    prime_length,
    quote_backgammon,
    race_lead,
)
from rinkline.backgammon_club_reports import (
    backgammon_summary,
    board_position,
    games_by_cube,
    leaderboard,
    match_position,
    matches_by_target,
    player_position,
    recent_games,
)
from rinkline.backgammon_club_services import (
    add_board,
    add_dice,
    add_player,
    cancel_match,
    offer_cube,
    record_game,
    record_roll,
    schedule_match,
    start_match,
    void_roll,
)

__all__ = [
    "BOARD_MATERIALS",
    "BOARD_SPEC",
    "CHECKERS_PER_SIDE",
    "COMMANDS",
    "CUBE_VALUES",
    "DICE_SPEC",
    "GAME_KINDS",
    "GAME_SPEC",
    "KIND_MULTIPLIER",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "ROLL_SPEC",
    "SPECS",
    "add_board",
    "add_dice",
    "add_player",
    "anchor_points",
    "backgammon_summary",
    "bearoff_share_bp",
    "blot_count",
    "board_position",
    "cancel_match",
    "cancellation_refund_cents",
    "cube_dead",
    "cube_ok",
    "dice_moves",
    "doubled_cube",
    "game_points",
    "games_by_cube",
    "gammon_share_bp",
    "is_crawford",
    "kind_for",
    "leaderboard",
    "made_points",
    "match_fee_cents",
    "match_position",
    "matches_by_target",
    "offer_cube",
    "opening_pip_count",
    "parse_position",
    "pip_count",
    "player_position",
    "prime_length",
    "quote_backgammon",
    "race_lead",
    "recent_games",
    "record_game",
    "record_roll",
    "schedule_match",
    "start_match",
    "void_roll",
]

catalogue = commands.catalogue_of(
    board_materials=BOARD_MATERIALS,
    cube_values=CUBE_VALUES,
    game_kinds=GAME_KINDS,
    member_kinds=MEMBER_KINDS,
)
list_boards = commands.lister("bg_boards", filters=("material", "status"))
list_players = commands.lister("bg_players", filters=("status",))
list_dice = commands.lister("bg_dice_sets", filters=("status",), int_filters=("precision",))
list_matches = commands.lister(
    "bg_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("board_id", "player_id", "opponent_id"),
)
list_games = commands.lister(
    "bg_games", order="played_at", filters=("status", "kind"), int_filters=("match_id",)
)
list_rolls = commands.lister(
    "bg_rolls", order="rolled_at", filters=("status",), int_filters=("match_id", "player_id")
)
board_add = commands.delegate(add_board, "code", "name", "material")
board_sideline = commands.transitioner("bg_boards", "out_of_service")
board_return = commands.transitioner("bg_boards", "in_service")
board_retire = commands.transitioner("bg_boards", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "rating:int")
player_suspend = commands.transitioner("bg_players", "suspended")
player_reinstate = commands.transitioner("bg_players", "active")
player_retire = commands.transitioner("bg_players", "retired")
dice_add = commands.delegate(add_dice, "code", "precision:int", "diameter_tenths_mm:int")
dice_sideline = commands.transitioner("bg_dice_sets", "out_of_service")
dice_return = commands.transitioner("bg_dice_sets", "in_service")
dice_retire = commands.transitioner("bg_dice_sets", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "board_id:int",
    "player_id:int",
    "opponent_id:int",
    "starts_at",
    "member_kind",
    "target_points:int",
)
match_start = commands.delegate(start_match, "id:int")
roll = commands.delegate(
    record_roll,
    "match_id:int",
    "player_id:int",
    "first_die:int",
    "second_die:int",
    "position",
    "rolled_at",
)
cube = commands.delegate(offer_cube, "match_id:int", "current_cube:int", "taken:int")
game = commands.delegate(
    record_game,
    "match_id:int",
    "winner_id:int",
    "cube_value:int",
    "loser_borne_off:int",
    "loser_on_bar:int",
    "loser_in_home:int",
    "played_at",
)
roll_void = commands.delegate(void_roll, "id:int")
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(match_position, "id:int")
player = commands.delegate(player_position, "id:int")
board = commands.delegate(board_position, "id:int")
leaderboard_cmd = commands.delegate(leaderboard, "limit:int")
quote = commands.calculator(quote_backgammon, "target_points:int", "member_kind")
recent = commands.delegate(recent_games, "limit:int")
cubes = commands.delegate(games_by_cube)
targets = commands.delegate(matches_by_target)
summary = commands.delegate(backgammon_summary, "window")

COMMANDS = commands.registry(
    "backgammon",
    ("catalogue", "Materials, cube values, game kinds.", catalogue),
    ("quote", "Opening pips, Crawford line, and fee.", quote),
    ("boards", "Boards by material (manager).", list_boards),
    ("players", "Players with ratings (manager).", list_players),
    ("dice-sets", "Dice sets (manager).", list_dice),
    ("matches", "Matches by status (manager).", list_matches),
    ("games", "Recorded games (manager).", list_games),
    ("rolls", "Recorded rolls (manager).", list_rolls),
    ("position", "Match score and Crawford standing (manager).", position),
    ("player-position", "Player games and points (manager).", player),
    ("board-position", "Board matches by status (manager).", board),
    ("leaderboard", "Players ranked by matches won (manager).", leaderboard_cmd),
    ("recent-games", "Latest games by kind and cube (manager).", recent),
    ("cubes", "Games by cube value and kind (manager).", cubes),
    ("targets", "Matches by target length (manager).", targets),
    ("summary", "Backgammon club summary (manager).", summary),
    ("board-add", "Register a board by material.", board_add),
    ("board-sideline", "Sideline a board.", board_sideline),
    ("board-return", "Return a board to service.", board_return),
    ("board-retire", "Retire a board for good.", board_retire),
    ("player-add", "Register a player at a rating.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("dice-add", "Register a dice set.", dice_add),
    ("dice-sideline", "Sideline a dice set.", dice_sideline),
    ("dice-return", "Return a dice set to service.", dice_return),
    ("dice-retire", "Retire a dice set for good.", dice_retire),
    ("match-schedule", "Book a match to a points target.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("roll", "Record a roll against its position.", roll),
    ("cube", "Price a double, taken or dropped.", cube),
    ("game", "Record one game and its cube.", game),
    ("roll-void", "Void a recorded roll.", roll_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
