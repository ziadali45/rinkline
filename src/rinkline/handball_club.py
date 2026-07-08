"""Handball club: seven-metre throws, sanctions, timeouts.

Rules unique to this slice:
- A scored seven-metre throw is entered on the scoresheet
  as a seven-metre goal in the same transaction, so the
  throw register and the score can never disagree.
- A team takes three warnings at most, a suspension runs
  two minutes, and a third suspension must be shown as a
  disqualification; the validator refuses each step past
  the ladder.
- Team timeouts are capped at two a half and three a match,
  counted in SQL inside the validator.
- Player names and emails stay manager-only; recording
  goals, throws, and sanctions is operator work, and the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands as commands
from rinkline.command_delegates import CLUB_EXPORTS as CLUB_EXPORTS
from rinkline.command_delegates import finish_void_cancel_delegates as _finish_void_cancel_delegates
from rinkline.command_delegates import player_lifecycle_rows as player_lifecycle_rows
from rinkline.command_delegates import position_delegates as position_delegates
from rinkline.command_delegates import team_lifecycle_rows as team_lifecycle_rows
from rinkline.handball_club_domain import BALL_SPEC as BALL_SPEC
from rinkline.handball_club_domain import COURT_SPEC as COURT_SPEC
from rinkline.handball_club_domain import COURT_SURFACES as COURT_SURFACES
from rinkline.handball_club_domain import DRAW_POINTS as DRAW_POINTS
from rinkline.handball_club_domain import GOAL_KINDS as GOAL_KINDS
from rinkline.handball_club_domain import GOAL_SPEC as GOAL_SPEC
from rinkline.handball_club_domain import HALF_MINUTES as HALF_MINUTES
from rinkline.handball_club_domain import HALVES as HALVES
from rinkline.handball_club_domain import MATCH_MINUTES as MATCH_MINUTES
from rinkline.handball_club_domain import MATCH_SPEC as MATCH_SPEC
from rinkline.handball_club_domain import MEMBER_KINDS as MEMBER_KINDS
from rinkline.handball_club_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.handball_club_domain import POSITIONS as POSITIONS
from rinkline.handball_club_domain import SANCTION_KINDS as SANCTION_KINDS
from rinkline.handball_club_domain import SANCTION_SPEC as SANCTION_SPEC
from rinkline.handball_club_domain import SPECS as SPECS
from rinkline.handball_club_domain import SUSPENSION_LIMIT as SUSPENSION_LIMIT
from rinkline.handball_club_domain import SUSPENSION_MINUTES as SUSPENSION_MINUTES
from rinkline.handball_club_domain import TEAM_SPEC as TEAM_SPEC
from rinkline.handball_club_domain import THROW_OUTCOMES as THROW_OUTCOMES
from rinkline.handball_club_domain import THROW_SPEC as THROW_SPEC
from rinkline.handball_club_domain import TIMEOUT_HALF_LIMIT as TIMEOUT_HALF_LIMIT
from rinkline.handball_club_domain import TIMEOUT_LIMIT as TIMEOUT_LIMIT
from rinkline.handball_club_domain import TIMEOUT_SPEC as TIMEOUT_SPEC
from rinkline.handball_club_domain import WARNING_LIMIT as WARNING_LIMIT
from rinkline.handball_club_domain import WIN_POINTS as WIN_POINTS
from rinkline.handball_club_domain import cancellation_refund_cents as cancellation_refund_cents
from rinkline.handball_club_domain import fast_break_share_bp as fast_break_share_bp
from rinkline.handball_club_domain import half_of as half_of
from rinkline.handball_club_domain import league_points as league_points
from rinkline.handball_club_domain import match_fee_cents as match_fee_cents
from rinkline.handball_club_domain import quote_handball as quote_handball
from rinkline.handball_club_domain import sanction_rate_bp as sanction_rate_bp
from rinkline.handball_club_domain import sanction_return_minute as sanction_return_minute
from rinkline.handball_club_domain import scoring_rate_bp as scoring_rate_bp
from rinkline.handball_club_domain import second_half_share_bp as second_half_share_bp
from rinkline.handball_club_domain import throw_conversion_bp as throw_conversion_bp
from rinkline.handball_club_domain import timeout_use_bp as timeout_use_bp
from rinkline.handball_club_reports import goals_by_kind as goals_by_kind
from rinkline.handball_club_reports import handball_summary as handball_summary
from rinkline.handball_club_reports import league_table as _league_table
from rinkline.handball_club_reports import match_position as match_position
from rinkline.handball_club_reports import matches_by_surface as matches_by_surface
from rinkline.handball_club_reports import player_position as player_position
from rinkline.handball_club_reports import recent_goals as recent_goals
from rinkline.handball_club_reports import team_position as team_position
from rinkline.handball_club_services import add_ball as add_ball
from rinkline.handball_club_services import add_court as add_court
from rinkline.handball_club_services import add_player as _add_player
from rinkline.handball_club_services import add_team as add_team
from rinkline.handball_club_services import cancel_match as cancel_match
from rinkline.handball_club_services import finish_match as finish_match
from rinkline.handball_club_services import record_goal as record_goal
from rinkline.handball_club_services import record_sanction as record_sanction
from rinkline.handball_club_services import record_throw as record_throw
from rinkline.handball_club_services import record_timeout as record_timeout
from rinkline.handball_club_services import schedule_match as schedule_match
from rinkline.handball_club_services import start_match as start_match
from rinkline.handball_club_services import void_goal as void_goal

add_player = _add_player
league_table = _league_table

__all__ = sorted(
    [
        *CLUB_EXPORTS,
        "BALL_SPEC",
        "COURT_SPEC",
        "COURT_SURFACES",
        "GOAL_KINDS",
        "HALF_MINUTES",
        "HALVES",
        "SANCTION_KINDS",
        "SANCTION_SPEC",
        "SUSPENSION_LIMIT",
        "SUSPENSION_MINUTES",
        "THROW_OUTCOMES",
        "THROW_SPEC",
        "TIMEOUT_HALF_LIMIT",
        "TIMEOUT_LIMIT",
        "TIMEOUT_SPEC",
        "WARNING_LIMIT",
        "add_ball",
        "add_court",
        "fast_break_share_bp",
        "goals_by_kind",
        "half_of",
        "handball_summary",
        "quote_handball",
        "record_sanction",
        "record_throw",
        "record_timeout",
        "sanction_rate_bp",
        "sanction_return_minute",
        "scoring_rate_bp",
        "second_half_share_bp",
        "throw_conversion_bp",
        "timeout_use_bp",
    ]
)

catalogue = commands.catalogue_of(
    member_kinds=MEMBER_KINDS,
    court_surfaces=COURT_SURFACES,
    positions=POSITIONS,
    goal_kinds=GOAL_KINDS,
    throw_outcomes=THROW_OUTCOMES,
    sanction_kinds=SANCTION_KINDS,
)
list_courts = commands.lister("han_courts", filters=("surface", "status"))
list_teams = commands.lister("han_teams", filters=("status",))
list_players = commands.lister(
    "han_players", filters=("status", "position"), int_filters=("team_id",)
)
list_balls = commands.lister("han_balls", filters=("grip", "status"), int_filters=("size",))
list_matches = commands.lister(
    "han_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("court_id", "home_team_id", "away_team_id"),
)
list_goals = commands.lister(
    "han_goals",
    order="scored_at",
    filters=("status", "kind"),
    int_filters=("match_id", "team_id", "scorer_id"),
)
list_throws = commands.lister(
    "han_throws",
    order="taken_at",
    filters=("status", "outcome"),
    int_filters=("match_id", "team_id", "shooter_id"),
)
list_sanctions = commands.lister(
    "han_sanctions",
    order="sanctioned_at",
    filters=("status", "kind"),
    int_filters=("match_id", "player_id"),
)
list_timeouts = commands.lister(
    "han_timeouts",
    order="called_at",
    filters=("status",),
    int_filters=("match_id", "team_id", "half"),
)
court_add = commands.delegate(add_court, "code", "name", "surface")
court_sideline = commands.transitioner("han_courts", "out_of_service")
court_return = commands.transitioner("han_courts", "in_service")
court_retire = commands.transitioner("han_courts", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("han_teams", "suspended")
team_reinstate = commands.transitioner("han_teams", "active")
team_retire = commands.transitioner("han_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("han_players", "suspended")
player_reinstate = commands.transitioner("han_players", "active")
player_retire = commands.transitioner("han_players", "retired")
ball_add = commands.delegate(add_ball, "code", "size:int", "grip")
ball_sideline = commands.transitioner("han_balls", "out_of_service")
ball_return = commands.transitioner("han_balls", "in_service")
ball_retire = commands.transitioner("han_balls", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "court_id:int",
    "home_team_id:int",
    "starts_at",
    "away_team_id:int",
    "member_kind",
)
match_start = commands.delegate(start_match, "id:int")
goal = commands.delegate(
    record_goal, "match_id:int", "team_id:int", "scorer_id:int", "minute:int", "kind", "scored_at"
)
throw = commands.delegate(
    record_throw,
    "match_id:int",
    "team_id:int",
    "shooter_id:int",
    "outcome",
    "minute:int",
    "taken_at",
)
sanction = commands.delegate(
    record_sanction,
    "match_id:int",
    "player_id:int",
    "kind",
    "minute:int",
    "offence",
    "sanctioned_at",
)
timeout = commands.delegate(
    record_timeout, "match_id:int", "team_id:int", "minute:int", "called_at"
)
match_finish, goal_void, match_cancel = _finish_void_cancel_delegates(
    finish_match, void_goal, cancel_match
)
position, team, player, table = position_delegates(
    match_position, team_position, player_position, _league_table
)
quote = commands.calculator(quote_handball, "home_goals:int", "away_goals:int", "member_kind")
recent = commands.delegate(recent_goals, "limit:int")
kinds = commands.delegate(goals_by_kind)
surfaces = commands.delegate(matches_by_surface)
summary = commands.delegate(handball_summary, "window")

COMMANDS = commands.registry(
    "handball",
    ("catalogue", "Surfaces, positions, goal and sanction kinds.", catalogue),
    ("quote", "League points if the score stood, and fee.", quote),
    ("courts", "Courts by surface (manager).", list_courts),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("balls", "Match balls (manager).", list_balls),
    ("matches", "Matches by status (manager).", list_matches),
    ("goals", "Recorded goals (manager).", list_goals),
    ("throws", "Seven-metre throws (manager).", list_throws),
    ("sanctions", "Sanctions shown (manager).", list_sanctions),
    ("timeouts", "Team timeouts (manager).", list_timeouts),
    ("position", "Match score and sanctions (manager).", position),
    ("team-position", "Team league and throw totals (manager).", team),
    ("player-position", "Player goals and sanctions (manager).", player),
    ("table", "League standings (manager).", table),
    ("recent-goals", "Latest goals (manager).", recent),
    ("kinds", "Goals and throws grouped (manager).", kinds),
    ("surfaces", "Matches by court surface (manager).", surfaces),
    ("summary", "Handball club summary (manager).", summary),
    ("court-add", "Register a handball court by surface.", court_add),
    ("court-sideline", "Sideline a handball court.", court_sideline),
    ("court-return", "Return a handball court to service.", court_return),
    ("court-retire", "Retire a handball court for good.", court_retire),
    *team_lifecycle_rows(team_add, team_suspend, team_reinstate, team_retire),
    *player_lifecycle_rows(player_add, player_suspend, player_reinstate, player_retire),
    ("ball-add", "Register a match ball.", ball_add),
    ("ball-sideline", "Sideline a ball.", ball_sideline),
    ("ball-return", "Return a ball to service.", ball_return),
    ("ball-retire", "Retire a ball for good.", ball_retire),
    ("match-schedule", "Book a fixture on a court.", match_schedule),
    ("match-start", "Throw off a scheduled match.", match_start),
    ("goal", "Record one goal.", goal),
    ("throw", "Register a seven-metre throw.", throw),
    ("sanction", "Sanction a player.", sanction),
    ("timeout", "Call a team timeout.", timeout),
    ("match-finish", "Full time: settle league points.", match_finish),
    ("goal-void", "Void the latest goal.", goal_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
