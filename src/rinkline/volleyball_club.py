"""Volleyball club: net heights, rally sets, substitution cap.

Rules unique to this slice:
- Sets run to twenty-five with a two-point margin and no cap,
  the fifth to fifteen; a score a set could never end on, like
  26-23, is refused on the row.
- The net stands at the division height — 2430 mm men, 2240 mm
  women — and both teams must match the court's division and
  field a full squad before a match is scheduled.
- Six substitutions a team a set; libero swaps are free and are
  read off the players, never asserted by the caller.
- Player names and emails make the registers manager-only, while
  recording sets and substitutions is operator work and the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.volleyball_club_domain import (
    COURT_SPEC,
    DIVISIONS,
    MATCH_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    POSITIONS,
    SET_SPEC,
    SPECS,
    SUBSTITUTION_SPEC,
    TEAM_SPEC,
    cancellation_refund_cents,
    match_fee_cents,
    points_ratio_bp,
    quote_volleyball,
    set_target,
    set_winner,
    sets_ratio_bp,
    valid_final_set,
)
from rinkline.volleyball_club_services import (
    add_court,
    add_player,
    add_team,
    court_position,
    record_set,
    record_substitution,
    schedule_match,
    start_match,
    team_position,
    volleyball_summary,
)
from rinkline.volleyball_club_services import cancel_volleyball_match as cancel_match

__all__ = [
    "COMMANDS",
    "COURT_SPEC",
    "DIVISIONS",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "POSITIONS",
    "SET_SPEC",
    "SPECS",
    "SUBSTITUTION_SPEC",
    "TEAM_SPEC",
    "add_court",
    "add_player",
    "add_team",
    "cancel_match",
    "cancellation_refund_cents",
    "court_position",
    "match_fee_cents",
    "points_ratio_bp",
    "quote_volleyball",
    "record_set",
    "record_substitution",
    "schedule_match",
    "set_target",
    "set_winner",
    "sets_ratio_bp",
    "start_match",
    "team_position",
    "valid_final_set",
    "volleyball_summary",
]

catalogue = commands.catalogue_of(divisions=DIVISIONS, positions=POSITIONS)
list_courts = commands.lister("vb_courts", filters=("division", "status"))
list_teams = commands.lister("vb_teams", filters=("division", "status"))
list_players = commands.lister(
    "vb_players", filters=("position", "status"), int_filters=("team_id",)
)
list_matches = commands.lister(
    "vb_matches", order="starts_at", filters=("status",), int_filters=("court_id",)
)
list_sets = commands.lister(
    "vb_sets", order="played_at", filters=("status",), int_filters=("match_id",)
)
list_substitutions = commands.lister(
    "vb_substitutions", order="made_at", filters=("status",), int_filters=("match_id", "team_id")
)
court_add = commands.delegate(add_court, "code", "name", "division")
court_sideline = commands.transitioner("vb_courts", "out_of_service")
court_return = commands.transitioner("vb_courts", "in_service")
court_retire = commands.transitioner("vb_courts", "retired")
team_add = commands.delegate(add_team, "code", "name", "division")
team_suspend = commands.transitioner("vb_teams", "suspended")
team_reinstate = commands.transitioner("vb_teams", "active")
team_retire = commands.transitioner("vb_teams", "retired")
player_add = commands.delegate(
    add_player,
    "code",
    "name",
    "email",
    "team_id:int",
    "position",
    "shirt_number:int",
    "is_captain:int",
)
player_suspend = commands.transitioner("vb_players", "suspended")
player_reinstate = commands.transitioner("vb_players", "active")
player_retire = commands.transitioner("vb_players", "retired")
match_schedule = commands.delegate(
    schedule_match, "court_id:int", "team_one_id:int", "team_two_id:int", "member_kind", "starts_at"
)
match_start = commands.delegate(start_match, "id:int")
set_record = commands.delegate(
    record_set,
    "match_id:int",
    "points_one:int",
    "points_two:int",
    "minutes:int",
    "at",
)
substitution = commands.delegate(
    record_substitution,
    "match_id:int",
    "team_id:int",
    "set_number:int",
    "player_off_id:int",
    "player_on_id:int",
    "score_one:int",
    "score_two:int",
    "made_at",
)
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(court_position, "id:int")
team = commands.delegate(team_position, "id:int")
quote = commands.calculator(
    quote_volleyball, "division", "member_kind", "points_won:int", "points_lost:int"
)
summary = commands.delegate(volleyball_summary, "window")

COMMANDS = commands.registry(
    "volleyball",
    ("catalogue", "Divisions and court positions.", catalogue),
    ("quote", "Exact fee, net height, points ratio.", quote),
    ("courts", "Courts with net heights (manager).", list_courts),
    ("teams", "Teams by division (manager).", list_teams),
    ("players", "Players with emails (manager).", list_players),
    ("matches", "Matches with set scores (manager).", list_matches),
    ("sets", "Sets with point scores (manager).", list_sets),
    ("substitutions", "Substitutions and libero swaps (manager).", list_substitutions),
    ("position", "Court matches, sets, fees (manager).", position),
    ("team-position", "Team sets, points, ratios (manager).", team),
    ("summary", "Volleyball club summary (manager).", summary),
    ("court-add", "Register a court by division.", court_add),
    ("court-sideline", "Sideline a court.", court_sideline),
    ("court-return", "Return a court to service.", court_return),
    ("court-retire", "Retire a court for good.", court_retire),
    ("team-add", "Register a team by division.", team_add),
    ("team-suspend", "Suspend a team.", team_suspend),
    ("team-reinstate", "Reinstate a suspended team.", team_reinstate),
    ("team-retire", "Retire a team for good.", team_retire),
    ("player-add", "Register a player by position.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("match-schedule", "Schedule a match between full squads.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("set", "Record one finished set.", set_record),
    ("substitution", "Record a substitution or libero swap.", substitution),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
