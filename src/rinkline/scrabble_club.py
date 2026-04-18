"""Scrabble club: tile premiums, bingos, challenges, ratings.

Rules unique to this slice:
- A play scores from stated letter premiums and a word
  multiplier, blanks scoring zero on any square; using all
  seven rack tiles adds the fifty-point bingo after the
  multiplier, and the score is pinned on the row.
- A challenge either takes the play and its points off the
  board or costs the challenger five points; finishing
  deducts unplayed rack tiles and ten points per started
  overtime minute, with the empty-rack double swing.
- Player names and emails make the registers manager-only,
  while recording plays and rulings is operator work and
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.scrabble_club_domain import (
    BOARD_KINDS,
    CHALLENGE_SPEC,
    DIVISIONS,
    GAME_SPEC,
    MEMBER_KINDS,
    PLAY_SPEC,
    PLAYER_SPEC,
    SET_SPEC,
    SPECS,
    cancellation_refund_cents,
    clock_penalty_points,
    division_for_rating,
    game_fee_cents,
    play_score,
    quote_scrabble,
    rack_points,
    rating_delta,
)
from rinkline.scrabble_club_services import (
    add_player,
    add_set,
    cancel_game,
    challenge_play,
    finish_game,
    player_position,
    record_play,
    schedule_game,
    scrabble_summary,
    start_game,
)

__all__ = [
    "BOARD_KINDS",
    "CHALLENGE_SPEC",
    "COMMANDS",
    "DIVISIONS",
    "GAME_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "PLAY_SPEC",
    "SET_SPEC",
    "SPECS",
    "add_player",
    "add_set",
    "cancel_game",
    "cancellation_refund_cents",
    "challenge_play",
    "clock_penalty_points",
    "division_for_rating",
    "finish_game",
    "game_fee_cents",
    "play_score",
    "player_position",
    "quote_scrabble",
    "rack_points",
    "rating_delta",
    "record_play",
    "schedule_game",
    "scrabble_summary",
    "start_game",
]

catalogue = commands.catalogue_of(divisions=DIVISIONS, board_kinds=BOARD_KINDS)
list_players = commands.lister("scrabble_players", order="rating", filters=("division", "status"))
list_sets = commands.lister("scrabble_sets", filters=("board_kind", "status"))
list_games = commands.lister("scrabble_games", order="starts_at", filters=("division", "status"))
list_plays = commands.lister(
    "scrabble_plays", order="played_at", filters=("status",), int_filters=("game_id",)
)
player_add = commands.delegate(add_player, "code", "name", "email", "rating:int")
player_suspend = commands.transitioner("scrabble_players", "suspended")
player_reinstate = commands.transitioner("scrabble_players", "active")
player_retire = commands.transitioner("scrabble_players", "retired")
set_add = commands.delegate(add_set, "code", "board_kind")
set_sideline = commands.transitioner("scrabble_sets", "out_of_service")
set_return = commands.transitioner("scrabble_sets", "in_service")
set_retire = commands.transitioner("scrabble_sets", "retired")
game_schedule = commands.delegate(
    schedule_game,
    "player_one_id:int",
    "player_two_id:int",
    "division",
    "member_kind",
    "starts_at",
)
game_start = commands.delegate(start_game, "id:int")
play = commands.delegate(
    record_play,
    "game_id:int",
    "player_id:int",
    "word",
    "blank_letters",
    "letter_premiums",
    "word_multiplier:int",
    "tiles_used:int",
    "played_at",
)
challenge = commands.delegate(
    challenge_play, "play_id:int", "challenger_id:int", "upheld:flag", "decided_at"
)
game_finish = commands.delegate(
    finish_game,
    "id:int",
    "rack_one",
    "rack_two",
    "overtime_one_seconds:int",
    "overtime_two_seconds:int",
)
game_cancel = commands.delegate(cancel_game, "id:int", "cancelled_at")
position = commands.delegate(player_position, "id:int")
quote = commands.calculator(quote_scrabble, "division", "member_kind", "word", "tiles_used:int")
summary = commands.delegate(scrabble_summary, "window")

COMMANDS = commands.registry(
    "scrabble",
    ("catalogue", "Divisions and board kinds.", catalogue),
    ("quote", "Exact game fee and plain word score.", quote),
    ("players", "Players with ratings and emails (manager).", list_players),
    ("sets", "Tile sets with board kinds (manager).", list_sets),
    ("games", "Games with scores (manager).", list_games),
    ("plays", "Plays with words and scores (manager).", list_plays),
    ("position", "Player wins, bingos, best play (manager).", position),
    ("summary", "Scrabble summary (manager).", summary),
    ("player-add", "Register a player by rating.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("set-add", "Register a full tile set.", set_add),
    ("set-sideline", "Sideline a tile set.", set_sideline),
    ("set-return", "Return a tile set to service.", set_return),
    ("set-retire", "Retire a tile set for good.", set_retire),
    ("game-schedule", "Schedule a game between two players.", game_schedule),
    ("game-start", "Start a scheduled game.", game_start),
    ("play", "Record one play with its premiums.", play),
    ("challenge", "Rule on a challenged play.", challenge),
    ("game-finish", "Finish with racks and overtime.", game_finish),
    ("game-cancel", "Cancel a game for a ladder refund.", game_cancel),
)
