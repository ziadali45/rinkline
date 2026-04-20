"""Table tennis: deuce games, serve rotation, expedite.

Rules unique to this slice:
- A game closes at eleven with a two-point margin and runs
  past ten-all until the margin lands; a score a game could
  never end on, like 12-9, is refused on the row.
- Service changes every two points and every point from
  ten-all; ten minutes under eighteen points brings the
  expedite rule, flagged from the stated minutes.
- Player and bat-owner names make the registers
  manager-only, while recording games is operator work and
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.table_tennis_domain import (
    BAT_SPEC,
    BEST_OF,
    GAME_SPEC,
    MATCH_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    RUBBER_KINDS,
    SPECS,
    STYLES,
    TABLE_SPEC,
    cancellation_refund_cents,
    expedite_applies,
    game_winner,
    games_to_win,
    match_fee_cents,
    next_server,
    quote_table_tennis,
    rating_delta,
    valid_final_score,
)
from rinkline.table_tennis_services import (
    add_bat,
    add_player,
    add_table,
    player_position,
    record_game,
    schedule_match,
    start_match,
    table_position,
    table_tennis_summary,
)
from rinkline.table_tennis_services import cancel_tt_match as cancel_match

__all__ = [
    "BAT_SPEC",
    "BEST_OF",
    "COMMANDS",
    "GAME_SPEC",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "RUBBER_KINDS",
    "SPECS",
    "STYLES",
    "TABLE_SPEC",
    "add_bat",
    "add_player",
    "add_table",
    "cancel_match",
    "cancellation_refund_cents",
    "expedite_applies",
    "game_winner",
    "games_to_win",
    "match_fee_cents",
    "next_server",
    "player_position",
    "quote_table_tennis",
    "rating_delta",
    "record_game",
    "schedule_match",
    "start_match",
    "table_position",
    "table_tennis_summary",
    "valid_final_score",
]

catalogue = commands.catalogue_of(styles=STYLES, rubber_kinds=RUBBER_KINDS)
list_tables = commands.lister("tt_tables", filters=("status",))
list_players = commands.lister("tt_players", order="rating", filters=("style", "status"))
list_bats = commands.lister("tt_bats", filters=("rubber_kind", "status"))
list_matches = commands.lister(
    "tt_matches", order="starts_at", filters=("status",), int_filters=("table_id",)
)
list_games = commands.lister(
    "tt_games", order="played_at", filters=("status",), int_filters=("match_id",)
)
table_add = commands.delegate(add_table, "code", "name", "top_thickness_mm:int")
table_sideline = commands.transitioner("tt_tables", "out_of_service")
table_return = commands.transitioner("tt_tables", "in_service")
table_retire = commands.transitioner("tt_tables", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "rating:int", "style")
player_suspend = commands.transitioner("tt_players", "suspended")
player_reinstate = commands.transitioner("tt_players", "active")
player_retire = commands.transitioner("tt_players", "retired")
bat_add = commands.delegate(
    add_bat,
    "code",
    "owner_name",
    "rubber_kind",
    "forehand_colour",
    "backhand_colour",
    "covering_tenths_mm:int",
    "blade_plies:int",
)
bat_lost = commands.transitioner("tt_bats", "lost")
bat_found = commands.transitioner("tt_bats", "in_bag")
bat_retire = commands.transitioner("tt_bats", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "table_id:int",
    "player_one_id:int",
    "player_two_id:int",
    "member_kind",
    "best_of:int",
    "starts_at",
)
match_start = commands.delegate(start_match, "id:int")
game = commands.delegate(
    record_game,
    "match_id:int",
    "points_one:int",
    "points_two:int",
    "minutes_played:int",
    "played_at",
)
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(table_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(
    quote_table_tennis, "best_of:int", "member_kind", "points_one:int", "points_two:int"
)
summary = commands.delegate(table_tennis_summary, "window")

COMMANDS = commands.registry(
    "tabletennis",
    ("catalogue", "Grip styles and rubber kinds.", catalogue),
    ("quote", "Exact fee, games needed, next server.", quote),
    ("tables", "Tables with top thickness (manager).", list_tables),
    ("players", "Players with ratings and emails (manager).", list_players),
    ("bats", "Bats with owner names (manager).", list_bats),
    ("matches", "Matches with game scores (manager).", list_matches),
    ("games", "Games with point scores (manager).", list_games),
    ("position", "Table matches, games, fees (manager).", position),
    ("player-position", "Player wins and points (manager).", player),
    ("summary", "Table tennis summary (manager).", summary),
    ("table-add", "Register a competition table.", table_add),
    ("table-sideline", "Sideline a table.", table_sideline),
    ("table-return", "Return a table to service.", table_return),
    ("table-retire", "Retire a table for good.", table_retire),
    ("player-add", "Register a player by style.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("bat-add", "Register a bat by its covering.", bat_add),
    ("bat-lost", "Mark a bat lost.", bat_lost),
    ("bat-found", "Return a bat to the bag.", bat_found),
    ("bat-retire", "Retire a bat for good.", bat_retire),
    ("match-schedule", "Schedule a match on a table.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("game", "Record one finished game.", game),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
