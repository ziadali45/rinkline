"""Snooker club: breaks, frames, and handicap starts.

Rules unique to this slice:
- A break alternates red and colour while reds remain; the
  colour is respotted, so black may follow every red. Once the
  reds are gone the colours close yellow to black in order, and
  a break that jumps that order is refused, not rescored.
- Break points are recomputed from the balls named, in the
  validator and the service alike, so a typed total cannot
  flatter the player who made it.
- The handicap start is the difference in registered handicaps,
  capped at forty points, derived from the player register.
- Player names, emails, and handicaps make the registers
  manager-only, while recording frames is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.snooker_club_domain import (
    BALL_POINTS,
    BREAK_SPEC,
    CLOTH_COLOURS,
    COLOUR_SEQUENCE,
    CUE_SPEC,
    FRAME_SPEC,
    MATCH_SPEC,
    MAXIMUM_BREAK,
    MEMBER_KINDS,
    PLAYER_SPEC,
    SPECS,
    TABLE_SPEC,
    ball_points,
    break_points,
    cancellation_refund_cents,
    foul_points,
    frame_winner,
    handicap_start_points,
    match_fee_cents,
    parse_break,
    quote_snooker,
    reds_remaining,
)
from rinkline.snooker_club_services import (
    add_cue,
    add_player,
    add_table,
    cancel_match,
    match_position,
    player_position,
    record_break,
    record_frame,
    schedule_match,
    snooker_summary,
    start_match,
)

__all__ = [
    "BALL_POINTS",
    "BREAK_SPEC",
    "CLOTH_COLOURS",
    "COLOUR_SEQUENCE",
    "COMMANDS",
    "CUE_SPEC",
    "FRAME_SPEC",
    "MATCH_SPEC",
    "MAXIMUM_BREAK",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "SPECS",
    "TABLE_SPEC",
    "add_cue",
    "add_player",
    "add_table",
    "ball_points",
    "break_points",
    "cancel_match",
    "cancellation_refund_cents",
    "foul_points",
    "frame_winner",
    "handicap_start_points",
    "match_fee_cents",
    "match_position",
    "parse_break",
    "player_position",
    "quote_snooker",
    "record_break",
    "record_frame",
    "reds_remaining",
    "schedule_match",
    "snooker_summary",
    "start_match",
]

catalogue = commands.catalogue_of(
    ball_points=BALL_POINTS, cloth_colours=CLOTH_COLOURS, member_kinds=MEMBER_KINDS
)
list_tables = commands.lister("snk_tables", filters=("cloth_colour", "status"))
list_players = commands.lister("snk_players", filters=("status",))
list_cues = commands.lister("snk_cues", filters=("status",))
list_matches = commands.lister(
    "snk_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("table_id", "player_id", "opponent_id"),
)
list_frames = commands.lister(
    "snk_frames", order="played_at", filters=("status",), int_filters=("match_id",)
)
list_breaks = commands.lister(
    "snk_breaks", order="made_at", filters=("status",), int_filters=("match_id", "player_id")
)
table_add = commands.delegate(add_table, "code", "name", "cloth_colour")
table_sideline = commands.transitioner("snk_tables", "out_of_service")
table_return = commands.transitioner("snk_tables", "in_service")
table_retire = commands.transitioner("snk_tables", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "handicap_points:int")
player_suspend = commands.transitioner("snk_players", "suspended")
player_reinstate = commands.transitioner("snk_players", "active")
player_retire = commands.transitioner("snk_players", "retired")
cue_add = commands.delegate(add_cue, "code", "weight_grams:int", "tip_tenths_mm:int")
cue_sideline = commands.transitioner("snk_cues", "out_of_service")
cue_return = commands.transitioner("snk_cues", "in_service")
cue_retire = commands.transitioner("snk_cues", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "table_id:int",
    "player_id:int",
    "opponent_id:int",
    "starts_at",
    "member_kind",
    "target_frames:int",
)
match_start = commands.delegate(start_match, "id:int")
frame = commands.delegate(
    record_frame,
    "match_id:int",
    "points:int",
    "opponent_points:int",
    "highest_break:int",
    "played_at",
)
break_record = commands.delegate(
    record_break, "match_id:int", "player_id:int", "colours", "made_at"
)
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(match_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(
    quote_snooker, "player_handicap:int", "opponent_handicap:int", "member_kind"
)
summary = commands.delegate(snooker_summary, "window")

COMMANDS = commands.registry(
    "snooker",
    ("catalogue", "Ball values, cloth colours, member kinds.", catalogue),
    ("quote", "Handicap start and match fee.", quote),
    ("tables", "Tables by cloth colour (manager).", list_tables),
    ("players", "Players with handicaps (manager).", list_players),
    ("cues", "House cues (manager).", list_cues),
    ("matches", "Matches by status (manager).", list_matches),
    ("frames", "Recorded frames (manager).", list_frames),
    ("breaks", "Recorded breaks (manager).", list_breaks),
    ("position", "Match frame score and highest break (manager).", position),
    ("player-position", "Player matches and breaks (manager).", player),
    ("summary", "Snooker club summary (manager).", summary),
    ("table-add", "Register a table by cloth colour.", table_add),
    ("table-sideline", "Sideline a table.", table_sideline),
    ("table-return", "Return a table to service.", table_return),
    ("table-retire", "Retire a table for good.", table_retire),
    ("player-add", "Register a player at a handicap.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("cue-add", "Register a house cue.", cue_add),
    ("cue-sideline", "Sideline a cue.", cue_sideline),
    ("cue-return", "Return a cue to service.", cue_return),
    ("cue-retire", "Retire a cue for good.", cue_retire),
    ("match-schedule", "Book a match on a table.", match_schedule),
    ("match-start", "Break off a scheduled match.", match_start),
    ("frame", "Record one frame of a match.", frame),
    ("break", "Record a break by its balls.", break_record),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
