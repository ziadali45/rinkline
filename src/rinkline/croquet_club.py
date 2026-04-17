"""Croquet club: hoop order, stroke sequence, bisques.

Rules unique to this slice:
- Six hoops run twice with penult and rover closing the
  circuit, then the peg: thirteen points, and a hoop only
  counts when it is the hoop that ball runs for next.
- A roquet obliges its croquet stroke and that its
  continuation from the same player; a finished turn passes
  over unless a bisque, counted against the handicap gap,
  buys exactly one extra turn.
- Player names and emails make the registers manager-only,
  while recording strokes is operator work and catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.croquet_club_domain import (
    BISQUE_SPEC,
    HOOP_SEQUENCE,
    LAWN_SPEC,
    MATCH_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    SPECS,
    STROKE_KINDS,
    SURFACES,
    TURN_SPEC,
    allowed_strokes,
    bisques_for,
    cancellation_refund_cents,
    index_delta,
    lawn_wear_bp,
    match_fee_cents,
    next_hoop,
    quote_croquet,
)
from rinkline.croquet_club_services import (
    add_lawn,
    add_player,
    cancel_match,
    croquet_summary,
    finish_match,
    lawn_position,
    player_position,
    record_turn,
    schedule_match,
    start_match,
    take_bisque,
)

__all__ = [
    "BISQUE_SPEC",
    "COMMANDS",
    "HOOP_SEQUENCE",
    "LAWN_SPEC",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "SPECS",
    "STROKE_KINDS",
    "SURFACES",
    "TURN_SPEC",
    "add_lawn",
    "add_player",
    "allowed_strokes",
    "bisques_for",
    "cancel_match",
    "cancellation_refund_cents",
    "croquet_summary",
    "finish_match",
    "index_delta",
    "lawn_position",
    "lawn_wear_bp",
    "match_fee_cents",
    "next_hoop",
    "player_position",
    "quote_croquet",
    "record_turn",
    "schedule_match",
    "start_match",
    "take_bisque",
]

catalogue = commands.catalogue_of(surfaces=SURFACES, stroke_kinds=STROKE_KINDS)
list_lawns = commands.lister("croquet_lawns", filters=("surface", "status"))
list_players = commands.lister("croquet_players", order="handicap", filters=("status",))
list_matches = commands.lister(
    "croquet_matches", order="starts_at", filters=("status",), int_filters=("lawn_id",)
)
list_turns = commands.lister(
    "croquet_turns",
    order="played_at",
    filters=("stroke_kind", "status"),
    int_filters=("match_id",),
)
lawn_add = commands.delegate(add_lawn, "code", "name", "surface")
lawn_sideline = commands.transitioner("croquet_lawns", "out_of_service")
lawn_return = commands.transitioner("croquet_lawns", "in_service")
lawn_retire = commands.transitioner("croquet_lawns", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "handicap:int")
player_suspend = commands.transitioner("croquet_players", "suspended")
player_reinstate = commands.transitioner("croquet_players", "active")
player_retire = commands.transitioner("croquet_players", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "lawn_id:int",
    "player_one_id:int",
    "player_two_id:int",
    "member_kind",
    "starts_at",
)
match_start = commands.delegate(start_match, "id:int")
turn = commands.delegate(
    record_turn, "match_id:int", "player_id:int", "stroke_kind", "succeeded:flag", "played_at"
)
bisque = commands.delegate(take_bisque, "match_id:int", "player_id:int", "taken_at")
match_finish = commands.delegate(finish_match, "id:int", "golden_hoop_winner_id:int=0")
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(lawn_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(
    quote_croquet, "surface", "member_kind", "handicap_one:int", "handicap_two:int"
)
summary = commands.delegate(croquet_summary, "window")

COMMANDS = commands.registry(
    "croquet",
    ("catalogue", "Lawn surfaces and stroke kinds.", catalogue),
    ("quote", "Exact match fee and bisques.", quote),
    ("lawns", "Lawns with surfaces (manager).", list_lawns),
    ("players", "Players with handicaps and emails (manager).", list_players),
    ("matches", "Matches with hoops and bisques (manager).", list_matches),
    ("turns", "Strokes with hoop labels (manager).", list_turns),
    ("position", "Lawn matches, hoops, and wear (manager).", position),
    ("player-position", "Player wins, hoops, bisques (manager).", player),
    ("summary", "Croquet summary (manager).", summary),
    ("lawn-add", "Register a six-hoop lawn.", lawn_add),
    ("lawn-sideline", "Sideline a lawn.", lawn_sideline),
    ("lawn-return", "Return a lawn to service.", lawn_return),
    ("lawn-retire", "Retire a lawn for good.", lawn_retire),
    ("player-add", "Register a player by handicap.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("match-schedule", "Schedule a match on a lawn.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("turn", "Record one stroke in sequence.", turn),
    ("bisque", "Spend a bisque for an extra turn.", bisque),
    ("match-finish", "Finish on hoops or a golden hoop.", match_finish),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
