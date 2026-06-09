"""Cricket club: legal balls, extras, and run rates.

Rules unique to this slice:
- An over is six legal balls. A wide or no-ball adds its
  penalty run without consuming a ball, so the next delivery
  is bowled at the same ball number, and the book derives
  over and ball from the legal-ball count in SQL.
- No bowler bowls consecutive overs or more than a fifth of
  the innings, and an innings ends at ten wickets or the
  last legal ball, whichever the delivery reaches first.
- Run rates are exact hundredths: the current rate floors,
  the required rate rounds up, because a chase must reach it.
- Player names and emails make the registers manager-only,
  while scoring deliveries is operator work and the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.cricket_club_domain import (
    BALL_SPEC,
    EXTRAS_KINDS,
    KIT_SPEC,
    MATCH_SPEC,
    MEMBER_KINDS,
    PITCH_SPEC,
    PLAYER_ROLES,
    PLAYER_SPEC,
    SPECS,
    SURFACES,
    TEAM_SPEC,
    bowler_over_limit,
    cancellation_refund_cents,
    delivery_runs,
    is_legal_ball,
    league_points,
    match_fee_cents,
    over_notation,
    quote_cricket,
    required_rate_hundredths,
    run_rate_hundredths,
)
from rinkline.cricket_club_services import (
    add_kit_bag,
    add_pitch,
    add_player,
    add_team,
    cancel_match,
    cricket_summary,
    match_position,
    player_position,
    record_ball,
    schedule_match,
    start_match,
)

__all__ = [
    "BALL_SPEC",
    "COMMANDS",
    "EXTRAS_KINDS",
    "KIT_SPEC",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PITCH_SPEC",
    "PLAYER_ROLES",
    "PLAYER_SPEC",
    "SPECS",
    "SURFACES",
    "TEAM_SPEC",
    "add_kit_bag",
    "add_pitch",
    "add_player",
    "add_team",
    "bowler_over_limit",
    "cancel_match",
    "cancellation_refund_cents",
    "cricket_summary",
    "delivery_runs",
    "is_legal_ball",
    "league_points",
    "match_fee_cents",
    "match_position",
    "over_notation",
    "player_position",
    "quote_cricket",
    "record_ball",
    "required_rate_hundredths",
    "run_rate_hundredths",
    "schedule_match",
    "start_match",
]

catalogue = commands.catalogue_of(
    surfaces=SURFACES, extras_kinds=EXTRAS_KINDS, player_roles=PLAYER_ROLES
)
list_pitches = commands.lister("cri_pitches", filters=("surface", "status"))
list_players = commands.lister("cri_players", filters=("role", "status"))
list_teams = commands.lister("cri_teams", filters=("status",))
list_matches = commands.lister(
    "cri_matches", order="starts_at", filters=("status",), int_filters=("pitch_id", "team_id")
)
list_balls = commands.lister(
    "cri_balls",
    order="bowled_at",
    filters=("extras_kind", "status"),
    int_filters=("match_id", "bowler_id", "batter_id"),
)
list_kit = commands.lister("cri_kit_bags", filters=("status",))
pitch_add = commands.delegate(add_pitch, "code", "name", "surface")
pitch_sideline = commands.transitioner("cri_pitches", "out_of_service")
pitch_return = commands.transitioner("cri_pitches", "in_service")
pitch_retire = commands.transitioner("cri_pitches", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "role")
player_suspend = commands.transitioner("cri_players", "suspended")
player_reinstate = commands.transitioner("cri_players", "active")
player_retire = commands.transitioner("cri_players", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("cri_teams", "suspended")
team_reinstate = commands.transitioner("cri_teams", "active")
team_retire = commands.transitioner("cri_teams", "retired")
kit_add = commands.delegate(add_kit_bag, "code", "pads_pairs:int", "helmets:int")
kit_sideline = commands.transitioner("cri_kit_bags", "out_of_service")
kit_return = commands.transitioner("cri_kit_bags", "in_service")
kit_retire = commands.transitioner("cri_kit_bags", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "pitch_id:int",
    "team_id:int",
    "opponent_name",
    "starts_at",
    "overs_limit:int",
    "member_kind",
)
match_start = commands.delegate(start_match, "id:int")
ball = commands.delegate(
    record_ball,
    "match_id:int",
    "bowler_id:int",
    "batter_id:int",
    "runs_off_bat:int",
    "extras_kind",
    "extra_runs:int",
    "wicket:int",
    "bowled_at",
)
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(match_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(quote_cricket, "overs_limit:int", "member_kind", "target_runs:int")
summary = commands.delegate(cricket_summary, "window")

COMMANDS = commands.registry(
    "cricket",
    ("catalogue", "Surfaces, extras kinds, player roles.", catalogue),
    ("quote", "Bowler limit, fee, and chase rate.", quote),
    ("pitches", "Pitches by surface (manager).", list_pitches),
    ("players", "Players by role (manager).", list_players),
    ("teams", "Teams and captains (manager).", list_teams),
    ("matches", "Matches by status (manager).", list_matches),
    ("balls", "Scored deliveries (manager).", list_balls),
    ("kit", "Shared kit bags (manager).", list_kit),
    ("position", "Innings score and run rate (manager).", position),
    ("player-position", "Player runs and wickets (manager).", player),
    ("summary", "Cricket club summary (manager).", summary),
    ("pitch-add", "Register a pitch by surface.", pitch_add),
    ("pitch-sideline", "Sideline a pitch.", pitch_sideline),
    ("pitch-return", "Return a pitch to service.", pitch_return),
    ("pitch-retire", "Retire a pitch for good.", pitch_retire),
    ("player-add", "Register a player by role.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("team-add", "Register a side under its captain.", team_add),
    ("team-suspend", "Suspend a team.", team_suspend),
    ("team-reinstate", "Reinstate a suspended team.", team_reinstate),
    ("team-retire", "Retire a team for good.", team_retire),
    ("kit-add", "Register a shared kit bag.", kit_add),
    ("kit-sideline", "Sideline a kit bag.", kit_sideline),
    ("kit-return", "Return a kit bag to service.", kit_return),
    ("kit-retire", "Retire a kit bag for good.", kit_retire),
    ("match-schedule", "Book a limited-overs match.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("ball", "Score one delivery.", ball),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
