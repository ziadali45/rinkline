"""Netball club: centre passes, shooters, and quarters.

Rules unique to this slice:
- The centre pass alternates after every goal whichever side
  scored it, and each goal row names the team whose pass
  preceded it; the validator refuses a pass out of sequence.
- Only goal shooter and goal attack may score, and the
  quarter is derived from the minute in the validator, with
  match totals re-counted in SQL per goal.
- League points settle at full time from the recorded goals:
  three for a win, one for a draw, and a bonus for losing by
  five or fewer.
- Player names and emails make the registers manager-only,
  while recording goals is operator work and the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands as commands
from rinkline.command_delegates import CLUB_EXPORTS as CLUB_EXPORTS
from rinkline.command_delegates import finish_void_cancel_delegates as finish_void_cancel_delegates
from rinkline.command_delegates import player_lifecycle_rows as player_lifecycle_rows
from rinkline.command_delegates import position_delegates as position_delegates
from rinkline.command_delegates import team_lifecycle_rows as team_lifecycle_rows
from rinkline.netball_club_domain import BALL_SPEC as BALL_SPEC
from rinkline.netball_club_domain import COURT_SPEC as COURT_SPEC
from rinkline.netball_club_domain import COURT_SURFACES as COURT_SURFACES
from rinkline.netball_club_domain import DRAW_POINTS as DRAW_POINTS
from rinkline.netball_club_domain import GOAL_SPEC as GOAL_SPEC
from rinkline.netball_club_domain import INFRINGEMENT_KINDS as INFRINGEMENT_KINDS
from rinkline.netball_club_domain import INFRINGEMENT_SPEC as INFRINGEMENT_SPEC
from rinkline.netball_club_domain import LOSING_BONUS_MARGIN as LOSING_BONUS_MARGIN
from rinkline.netball_club_domain import MATCH_MINUTES as MATCH_MINUTES
from rinkline.netball_club_domain import MATCH_SPEC as MATCH_SPEC
from rinkline.netball_club_domain import MEMBER_KINDS as MEMBER_KINDS
from rinkline.netball_club_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.netball_club_domain import POSITIONS as POSITIONS
from rinkline.netball_club_domain import QUARTER_MINUTES as QUARTER_MINUTES
from rinkline.netball_club_domain import QUARTERS as QUARTERS
from rinkline.netball_club_domain import SHOOTING_POSITIONS as SHOOTING_POSITIONS
from rinkline.netball_club_domain import SPECS as SPECS
from rinkline.netball_club_domain import TEAM_SPEC as TEAM_SPEC
from rinkline.netball_club_domain import WIN_POINTS as WIN_POINTS
from rinkline.netball_club_domain import cancellation_refund_cents as cancellation_refund_cents
from rinkline.netball_club_domain import centre_pass_conversion_bp as centre_pass_conversion_bp
from rinkline.netball_club_domain import expected_centre_pass as expected_centre_pass
from rinkline.netball_club_domain import goal_share_bp as goal_share_bp
from rinkline.netball_club_domain import goals_per_match_bp as goals_per_match_bp
from rinkline.netball_club_domain import infringement_rate_bp as infringement_rate_bp
from rinkline.netball_club_domain import league_points as league_points
from rinkline.netball_club_domain import margin_band as margin_band
from rinkline.netball_club_domain import match_fee_cents as match_fee_cents
from rinkline.netball_club_domain import quarter_of as quarter_of
from rinkline.netball_club_domain import quarter_share_bp as quarter_share_bp
from rinkline.netball_club_domain import quote_netball as quote_netball
from rinkline.netball_club_domain import shooting_bp as shooting_bp
from rinkline.netball_club_reports import goals_by_quarter as goals_by_quarter
from rinkline.netball_club_reports import league_table as league_table
from rinkline.netball_club_reports import match_position as match_position
from rinkline.netball_club_reports import matches_by_surface as matches_by_surface
from rinkline.netball_club_reports import netball_summary as netball_summary
from rinkline.netball_club_reports import player_position as player_position
from rinkline.netball_club_reports import recent_goals as recent_goals
from rinkline.netball_club_reports import team_position as team_position
from rinkline.netball_club_services import add_ball as add_ball
from rinkline.netball_club_services import add_court as add_court
from rinkline.netball_club_services import add_player as add_player
from rinkline.netball_club_services import add_team as add_team
from rinkline.netball_club_services import cancel_match as cancel_match
from rinkline.netball_club_services import finish_match as finish_match
from rinkline.netball_club_services import record_goal as record_goal
from rinkline.netball_club_services import record_infringement as record_infringement
from rinkline.netball_club_services import schedule_match as schedule_match
from rinkline.netball_club_services import start_match as start_match
from rinkline.netball_club_services import void_goal as void_goal

__all__ = sorted(
    [
        *CLUB_EXPORTS,
        "BALL_SPEC",
        "COURT_SPEC",
        "COURT_SURFACES",
        "INFRINGEMENT_KINDS",
        "INFRINGEMENT_SPEC",
        "LOSING_BONUS_MARGIN",
        "QUARTERS",
        "QUARTER_MINUTES",
        "SHOOTING_POSITIONS",
        "add_ball",
        "add_court",
        "centre_pass_conversion_bp",
        "expected_centre_pass",
        "goal_share_bp",
        "goals_by_quarter",
        "goals_per_match_bp",
        "infringement_rate_bp",
        "margin_band",
        "netball_summary",
        "quarter_of",
        "quarter_share_bp",
        "quote_netball",
        "record_infringement",
        "shooting_bp",
    ]
)

catalogue = commands.catalogue_of(
    member_kinds=MEMBER_KINDS,
    court_surfaces=COURT_SURFACES,
    positions=POSITIONS,
    shooting_positions=SHOOTING_POSITIONS,
    infringement_kinds=INFRINGEMENT_KINDS,
)
list_courts = commands.lister("net_courts", filters=("surface", "status"))
list_teams = commands.lister("net_teams", filters=("status",))
list_players = commands.lister(
    "net_players", filters=("status", "position"), int_filters=("team_id",)
)
list_balls = commands.lister("net_balls", filters=("grip", "status"), int_filters=("size",))
list_matches = commands.lister(
    "net_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("court_id", "home_team_id", "away_team_id"),
)
list_goals = commands.lister(
    "net_goals",
    order="scored_at",
    filters=("status",),
    int_filters=("match_id", "team_id", "shooter_id", "quarter"),
)
list_infringements = commands.lister(
    "net_infringements",
    order="recorded_at",
    filters=("status", "kind"),
    int_filters=("match_id", "player_id"),
)
court_add = commands.delegate(add_court, "code", "name", "surface", "indoor:int")
court_sideline = commands.transitioner("net_courts", "out_of_service")
court_return = commands.transitioner("net_courts", "in_service")
court_retire = commands.transitioner("net_courts", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("net_teams", "suspended")
team_reinstate = commands.transitioner("net_teams", "active")
team_retire = commands.transitioner("net_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("net_players", "suspended")
player_reinstate = commands.transitioner("net_players", "active")
player_retire = commands.transitioner("net_players", "retired")
ball_add = commands.delegate(add_ball, "code", "size:int", "grip")
ball_sideline = commands.transitioner("net_balls", "out_of_service")
ball_return = commands.transitioner("net_balls", "in_service")
ball_retire = commands.transitioner("net_balls", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "court_id:int",
    "home_team_id:int",
    "away_team_id:int",
    "first_centre_pass_team_id:int",
    "starts_at",
    "member_kind",
)
match_start = commands.delegate(start_match, "id:int")
goal = commands.delegate(
    record_goal,
    "match_id:int",
    "team_id:int",
    "shooter_id:int",
    "centre_pass_team_id:int",
    "minute:int",
    "scored_at",
)
infringement = commands.delegate(
    record_infringement, "match_id:int", "player_id:int", "kind", "minute:int", "recorded_at"
)
match_finish, goal_void, match_cancel = finish_void_cancel_delegates(
    finish_match, void_goal, cancel_match
)
position, team, player, table = position_delegates(
    match_position, team_position, player_position, league_table
)
quote = commands.calculator(quote_netball, "home_goals:int", "away_goals:int", "member_kind")
recent = commands.delegate(recent_goals, "limit:int")
quarters = commands.delegate(goals_by_quarter)
surfaces = commands.delegate(matches_by_surface)
summary = commands.delegate(netball_summary, "window")

COMMANDS = commands.registry(
    "netball",
    ("catalogue", "Surfaces, positions, shooting positions.", catalogue),
    ("quote", "League points if the score stood, and fee.", quote),
    ("courts", "Courts by surface (manager).", list_courts),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("balls", "Match balls (manager).", list_balls),
    ("matches", "Matches by status (manager).", list_matches),
    ("goals", "Recorded goals (manager).", list_goals),
    ("infringements", "Infringement calls (manager).", list_infringements),
    ("position", "Match score and quarters (manager).", position),
    ("team-position", "Team league totals (manager).", team),
    ("player-position", "Player goals and calls (manager).", player),
    ("table", "League standings (manager).", table),
    ("recent-goals", "Latest goals (manager).", recent),
    ("quarters", "Goals by quarter (manager).", quarters),
    ("surfaces", "Matches by court surface (manager).", surfaces),
    ("summary", "Netball club summary (manager).", summary),
    ("court-add", "Register a netball court by surface.", court_add),
    ("court-sideline", "Sideline a netball court.", court_sideline),
    ("court-return", "Return a netball court to service.", court_return),
    ("court-retire", "Retire a netball court for good.", court_retire),
    *team_lifecycle_rows(team_add, team_suspend, team_reinstate, team_retire),
    *player_lifecycle_rows(player_add, player_suspend, player_reinstate, player_retire),
    ("ball-add", "Register a match ball.", ball_add),
    ("ball-sideline", "Sideline a ball.", ball_sideline),
    ("ball-return", "Return a ball to service.", ball_return),
    ("ball-retire", "Retire a ball for good.", ball_retire),
    ("match-schedule", "Book a fixture on a court.", match_schedule),
    ("match-start", "First centre pass of a scheduled match.", match_start),
    ("goal", "Record one goal.", goal),
    ("infringement", "Record an infringement call.", infringement),
    ("match-finish", "Full time: settle league points.", match_finish),
    ("goal-void", "Void the latest goal.", goal_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
