"""Bowling club: tenpin frames, strike lookahead, handicap.

Rules unique to this slice:
- Frames one to nine share one rack of ten pins and a strike
  ends the frame; the tenth earns a third ball only with a
  strike or a spare, under its own rack-sharing rules.
- A strike scores ten plus the next two balls and a spare ten
  plus the next one, so frames stay pending — cumulative score
  zero — until the balls that settle them have been rolled.
- Handicap is ninety percent of the gap to a 220 average,
  floored and capped, derived from the bowler register and
  re-derived by the game validator rather than typed in.
- Bowler names, emails, and averages make the registers
  manager-only, while recording frames is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.bowling_club_domain import (
    BOWLER_SPEC,
    FRAME_SPEC,
    GAME_SPEC,
    LANE_SPEC,
    LEAGUE_SPEC,
    MEMBER_KINDS,
    OIL_PATTERNS,
    SHOE_SPEC,
    SPECS,
    cancellation_refund_cents,
    cumulative_scores,
    entry_fee_cents,
    game_total_pins,
    handicap_pins,
    quote_bowling,
    series_average,
    series_total,
    spare_conversion_bp,
    validate_frame_rolls,
)
from rinkline.bowling_club_services import (
    add_bowler,
    add_lane,
    add_league,
    add_shoes,
    bowler_position,
    bowling_summary,
    cancel_game,
    game_position,
    lane_position,
    league_position,
    record_frame,
    schedule_game,
    series_position,
    start_game,
)

__all__ = [
    "BOWLER_SPEC",
    "COMMANDS",
    "FRAME_SPEC",
    "GAME_SPEC",
    "LANE_SPEC",
    "LEAGUE_SPEC",
    "MEMBER_KINDS",
    "OIL_PATTERNS",
    "SHOE_SPEC",
    "SPECS",
    "add_bowler",
    "add_lane",
    "add_league",
    "add_shoes",
    "bowler_position",
    "bowling_summary",
    "cancel_game",
    "cancellation_refund_cents",
    "cumulative_scores",
    "entry_fee_cents",
    "game_position",
    "game_total_pins",
    "handicap_pins",
    "lane_position",
    "league_position",
    "quote_bowling",
    "record_frame",
    "schedule_game",
    "series_average",
    "series_position",
    "series_total",
    "spare_conversion_bp",
    "start_game",
    "validate_frame_rolls",
]

catalogue = commands.catalogue_of(oil_patterns=OIL_PATTERNS, member_kinds=MEMBER_KINDS)
list_lanes = commands.lister("bowl_lanes", filters=("oil_pattern", "status"))
list_bowlers = commands.lister("bowl_bowlers", filters=("status",))
list_shoes = commands.lister("bowl_shoes", filters=("status",), int_filters=("size_tenths",))
list_leagues = commands.lister("bowl_leagues", order="starts_at", filters=("status",))
list_games = commands.lister(
    "bowl_games",
    order="started_at",
    filters=("status",),
    int_filters=("lane_id", "bowler_id", "league_id"),
)
list_frames = commands.lister(
    "bowl_frames", order="rolled_at", filters=("status",), int_filters=("game_id",)
)
lane_add = commands.delegate(add_lane, "code", "name", "oil_pattern")
lane_sideline = commands.transitioner("bowl_lanes", "out_of_service")
lane_return = commands.transitioner("bowl_lanes", "in_service")
lane_retire = commands.transitioner("bowl_lanes", "retired")
bowler_add = commands.delegate(add_bowler, "code", "name", "email", "average_pins:int")
bowler_suspend = commands.transitioner("bowl_bowlers", "suspended")
bowler_reinstate = commands.transitioner("bowl_bowlers", "active")
bowler_retire = commands.transitioner("bowl_bowlers", "retired")
shoes_add = commands.delegate(add_shoes, "code", "size_tenths:int")
shoes_sideline = commands.transitioner("bowl_shoes", "out_of_service")
shoes_return = commands.transitioner("bowl_shoes", "in_service")
shoes_retire = commands.transitioner("bowl_shoes", "retired")
league_add = commands.delegate(add_league, "code", "name", "starts_at")
league_suspend = commands.transitioner("bowl_leagues", "suspended")
league_reinstate = commands.transitioner("bowl_leagues", "active")
league_retire = commands.transitioner("bowl_leagues", "retired")
game_schedule = commands.delegate(
    schedule_game,
    "lane_id:int",
    "bowler_id:int",
    "league_id:int",
    "started_at",
    "member_kind",
)
game_start = commands.delegate(start_game, "id:int")
frame = commands.delegate(
    record_frame, "game_id:int", "first_pins:int", "second_pins:int", "third_pins:int", "rolled_at"
)
game_cancel = commands.delegate(cancel_game, "id:int", "cancelled_at")
position = commands.delegate(game_position, "id:int")
bowler = commands.delegate(bowler_position, "id:int")
quote = commands.calculator(quote_bowling, "average_pins:int", "member_kind", "scratch_total:int")
summary = commands.delegate(bowling_summary, "window")
series = commands.delegate(series_position, "id:int")
league_pos = commands.delegate(league_position, "id:int")
lane_pos = commands.delegate(lane_position, "id:int")

COMMANDS = commands.registry(
    "bowling",
    ("catalogue", "Oil patterns and member kinds.", catalogue),
    ("quote", "Handicap, handicapped total, and game fee.", quote),
    ("lanes", "Lanes by oil pattern (manager).", list_lanes),
    ("bowlers", "Bowlers with averages (manager).", list_bowlers),
    ("shoes", "Hire shoes by size (manager).", list_shoes),
    ("leagues", "Leagues by status (manager).", list_leagues),
    ("games", "Games by status (manager).", list_games),
    ("frames", "Recorded frames (manager).", list_frames),
    ("position", "Game frames and running scores (manager).", position),
    ("bowler-position", "Bowler totals and strikes (manager).", bowler),
    ("summary", "Bowling club summary (manager).", summary),
    ("series-position", "Latest three-game series (manager).", series),
    ("league-position", "League games and pins (manager).", league_pos),
    ("lane-position", "Lane games and pins (manager).", lane_pos),
    ("lane-add", "Register a lane by oil pattern.", lane_add),
    ("lane-sideline", "Sideline a lane.", lane_sideline),
    ("lane-return", "Return a lane to service.", lane_return),
    ("lane-retire", "Retire a lane for good.", lane_retire),
    ("bowler-add", "Register a bowler at an average.", bowler_add),
    ("bowler-suspend", "Suspend a bowler.", bowler_suspend),
    ("bowler-reinstate", "Reinstate a suspended bowler.", bowler_reinstate),
    ("bowler-retire", "Retire a bowler for good.", bowler_retire),
    ("shoes-add", "Register hire shoes by size.", shoes_add),
    ("shoes-sideline", "Sideline a pair of shoes.", shoes_sideline),
    ("shoes-return", "Return shoes to service.", shoes_return),
    ("shoes-retire", "Retire shoes for good.", shoes_retire),
    ("league-add", "Register a league from its first night.", league_add),
    ("league-suspend", "Suspend a league.", league_suspend),
    ("league-reinstate", "Reinstate a suspended league.", league_reinstate),
    ("league-retire", "Retire a league for good.", league_retire),
    ("game-schedule", "Book a game on a lane.", game_schedule),
    ("game-start", "Start a scheduled game.", game_start),
    ("frame", "Record one frame of pins.", frame),
    ("game-cancel", "Cancel a game for a ladder refund.", game_cancel),
)
