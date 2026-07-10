"""Lacrosse club: two-point arc, assists, and faceoffs.

Rules unique to this slice:
- A goal from beyond the two-point arc counts double, with
  points derived from the kind in the validator and match
  totals re-summed in SQL per goal.
- An assist names a team-mate of the scorer, never the
  scorer; an assist id of nought records an unassisted goal,
  and both registers move in the goal's transaction.
- Penalties are timed in seconds by kind, and five personal
  fouls foul a player out of further personal penalties.
- The player register names people and stays manager-only;
  goals, penalties, and faceoffs are operator work, while
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands as commands
from rinkline.command_delegates import CLUB_EXPORTS as CLUB_EXPORTS
from rinkline.command_delegates import FIXTURE_SPECS as FIXTURE_SPECS
from rinkline.command_delegates import finish_void_cancel_delegates as finish_void_cancel_delegates
from rinkline.command_delegates import player_lifecycle_rows as player_lifecycle_rows
from rinkline.command_delegates import position_delegates as position_delegates
from rinkline.command_delegates import team_lifecycle_rows as team_lifecycle_rows
from rinkline.lacrosse_club_domain import DRAW_POINTS as DRAW_POINTS
from rinkline.lacrosse_club_domain import FACEOFF_SPEC as FACEOFF_SPEC
from rinkline.lacrosse_club_domain import FIELD_SPEC as FIELD_SPEC
from rinkline.lacrosse_club_domain import FIELD_SURFACES as FIELD_SURFACES
from rinkline.lacrosse_club_domain import GOAL_POINTS as GOAL_POINTS
from rinkline.lacrosse_club_domain import GOAL_SPEC as GOAL_SPEC
from rinkline.lacrosse_club_domain import HELMET_SIZES as HELMET_SIZES
from rinkline.lacrosse_club_domain import HELMET_SPEC as HELMET_SPEC
from rinkline.lacrosse_club_domain import MATCH_MINUTES as MATCH_MINUTES
from rinkline.lacrosse_club_domain import MATCH_SPEC as MATCH_SPEC
from rinkline.lacrosse_club_domain import MEMBER_KINDS as MEMBER_KINDS
from rinkline.lacrosse_club_domain import PENALTY_KINDS as PENALTY_KINDS
from rinkline.lacrosse_club_domain import PENALTY_SPEC as PENALTY_SPEC
from rinkline.lacrosse_club_domain import PERSONAL_FOUL_LIMIT as PERSONAL_FOUL_LIMIT
from rinkline.lacrosse_club_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.lacrosse_club_domain import POSITIONS as POSITIONS
from rinkline.lacrosse_club_domain import QUARTER_MINUTES as QUARTER_MINUTES
from rinkline.lacrosse_club_domain import QUARTERS as QUARTERS
from rinkline.lacrosse_club_domain import SPECS as SPECS
from rinkline.lacrosse_club_domain import TEAM_SPEC as TEAM_SPEC
from rinkline.lacrosse_club_domain import TECHNICAL_SECONDS as TECHNICAL_SECONDS
from rinkline.lacrosse_club_domain import WIN_POINTS as WIN_POINTS
from rinkline.lacrosse_club_domain import assist_rate_bp as assist_rate_bp
from rinkline.lacrosse_club_domain import cancellation_refund_cents as cancellation_refund_cents
from rinkline.lacrosse_club_domain import faceoff_bp as faceoff_bp
from rinkline.lacrosse_club_domain import goal_points as goal_points
from rinkline.lacrosse_club_domain import league_points as league_points
from rinkline.lacrosse_club_domain import match_fee_cents as match_fee_cents
from rinkline.lacrosse_club_domain import penalty_rate_bp as penalty_rate_bp
from rinkline.lacrosse_club_domain import penalty_seconds as penalty_seconds
from rinkline.lacrosse_club_domain import points_per_match_bp as points_per_match_bp
from rinkline.lacrosse_club_domain import quarter_of as quarter_of
from rinkline.lacrosse_club_domain import quote_lacrosse as quote_lacrosse
from rinkline.lacrosse_club_domain import scoreline_band as scoreline_band
from rinkline.lacrosse_club_domain import two_point_share_bp as two_point_share_bp
from rinkline.lacrosse_club_reports import goals_by_kind as goals_by_kind
from rinkline.lacrosse_club_reports import lacrosse_summary as lacrosse_summary
from rinkline.lacrosse_club_reports import league_table as league_table
from rinkline.lacrosse_club_reports import match_position as match_position
from rinkline.lacrosse_club_reports import matches_by_surface as matches_by_surface
from rinkline.lacrosse_club_reports import player_position as player_position
from rinkline.lacrosse_club_reports import recent_goals as recent_goals
from rinkline.lacrosse_club_reports import team_position as team_position
from rinkline.lacrosse_club_services import add_field as add_field
from rinkline.lacrosse_club_services import add_helmet as add_helmet
from rinkline.lacrosse_club_services import add_player as _add_player
from rinkline.lacrosse_club_services import add_team as add_team
from rinkline.lacrosse_club_services import cancel_match as cancel_match
from rinkline.lacrosse_club_services import finish_match as finish_match
from rinkline.lacrosse_club_services import record_faceoff as record_faceoff
from rinkline.lacrosse_club_services import record_goal as record_goal
from rinkline.lacrosse_club_services import record_penalty as record_penalty
from rinkline.lacrosse_club_services import schedule_match as schedule_match
from rinkline.lacrosse_club_services import start_match as start_match
from rinkline.lacrosse_club_services import void_goal as void_goal

add_player = _add_player

__all__ = sorted(
    [
        *CLUB_EXPORTS,
        "FACEOFF_SPEC",
        "FIELD_SPEC",
        "FIELD_SURFACES",
        "GOAL_POINTS",
        "HELMET_SIZES",
        "HELMET_SPEC",
        "PENALTY_KINDS",
        "PENALTY_SPEC",
        "PERSONAL_FOUL_LIMIT",
        "QUARTERS",
        "QUARTER_MINUTES",
        "TECHNICAL_SECONDS",
        "add_field",
        "add_helmet",
        "assist_rate_bp",
        "faceoff_bp",
        "goal_points",
        "goals_by_kind",
        "lacrosse_summary",
        "penalty_rate_bp",
        "penalty_seconds",
        "points_per_match_bp",
        "quarter_of",
        "quote_lacrosse",
        "record_faceoff",
        "record_penalty",
        "scoreline_band",
        "two_point_share_bp",
    ]
)

catalogue = commands.catalogue_of(
    member_kinds=MEMBER_KINDS,
    field_surfaces=FIELD_SURFACES,
    positions=POSITIONS,
    goal_points=GOAL_POINTS,
    penalty_kinds=PENALTY_KINDS,
    helmet_sizes=HELMET_SIZES,
)
list_fields = commands.lister("lac_fields", filters=("surface", "status"))
list_teams = commands.lister("lac_teams", filters=("status",))
list_players = commands.lister(
    "lac_players", filters=("status", "position"), int_filters=("team_id",)
)
list_helmets = commands.lister("lac_helmets", filters=("size", "shell", "status"))
list_matches = commands.lister(
    "lac_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("field_id", "home_team_id", "away_team_id"),
)
list_goals = commands.lister(
    "lac_goals",
    order="scored_at",
    filters=("status", "kind"),
    int_filters=("match_id", "team_id", "scorer_id"),
)
list_penalties = commands.lister(
    "lac_penalties",
    order="called_at",
    filters=("status", "kind"),
    int_filters=("match_id", "player_id"),
)
list_faceoffs = commands.lister(
    "lac_faceoffs",
    order="taken_at",
    filters=("status",),
    int_filters=("match_id", "winner_team_id", "winner_player_id"),
)
field_add = commands.delegate(add_field, "code", "name", "surface")
field_sideline = commands.transitioner("lac_fields", "out_of_service")
field_return = commands.transitioner("lac_fields", "in_service")
field_retire = commands.transitioner("lac_fields", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("lac_teams", "suspended")
team_reinstate = commands.transitioner("lac_teams", "active")
team_retire = commands.transitioner("lac_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("lac_players", "suspended")
player_reinstate = commands.transitioner("lac_players", "active")
player_retire = commands.transitioner("lac_players", "retired")
helmet_add = commands.delegate(add_helmet, "code", "size", "shell")
helmet_sideline = commands.transitioner("lac_helmets", "out_of_service")
helmet_return = commands.transitioner("lac_helmets", "in_service")
helmet_retire = commands.transitioner("lac_helmets", "retired")
match_schedule = commands.delegate(schedule_match, "field_id:int", *FIXTURE_SPECS)
match_start = commands.delegate(start_match, "id:int")
goal = commands.delegate(
    record_goal,
    "match_id:int",
    "team_id:int",
    "scorer_id:int",
    "assist_player_id:int",
    "kind",
    "minute:int",
    "scored_at",
)
penalty = commands.delegate(
    record_penalty,
    "match_id:int",
    "player_id:int",
    "kind",
    "minutes:int",
    "minute:int",
    "offence",
    "called_at",
)
faceoff = commands.delegate(
    record_faceoff,
    "match_id:int",
    "winner_team_id:int",
    "winner_player_id:int",
    "minute:int",
    "taken_at",
)
match_finish, goal_void, match_cancel = finish_void_cancel_delegates(
    finish_match, void_goal, cancel_match
)
position, team, player, table = position_delegates(
    match_position, team_position, player_position, league_table
)
quote = commands.calculator(
    quote_lacrosse, "one_point_goals:int", "two_point_goals:int", "member_kind"
)
recent = commands.delegate(recent_goals, "limit:int")
kinds = commands.delegate(goals_by_kind)
surfaces = commands.delegate(matches_by_surface)
summary = commands.delegate(lacrosse_summary, "window")

COMMANDS = commands.registry(
    "lacrosse",
    ("catalogue", "Surfaces, positions, goal points.", catalogue),
    ("quote", "Points a hand of goals carries, and fee.", quote),
    ("fields", "Fields by surface (manager).", list_fields),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("helmets", "Helmets by size (manager).", list_helmets),
    ("matches", "Matches by status (manager).", list_matches),
    ("goals", "Recorded goals (manager).", list_goals),
    ("penalties", "Penalties called (manager).", list_penalties),
    ("faceoffs", "Faceoff wins (manager).", list_faceoffs),
    ("position", "Match score and penalties (manager).", position),
    ("team-position", "Team league and faceoff totals (manager).", team),
    ("player-position", "Player goals, assists, fouls (manager).", player),
    ("table", "League standings (manager).", table),
    ("recent-goals", "Latest goals (manager).", recent),
    ("kinds", "Goals by kind (manager).", kinds),
    ("surfaces", "Matches by field surface (manager).", surfaces),
    ("summary", "Lacrosse club summary (manager).", summary),
    ("field-add", "Register a lacrosse field by surface.", field_add),
    ("field-sideline", "Sideline a lacrosse field.", field_sideline),
    ("field-return", "Return a lacrosse field to service.", field_return),
    ("field-retire", "Retire a lacrosse field for good.", field_retire),
    *team_lifecycle_rows(team_add, team_suspend, team_reinstate, team_retire),
    *player_lifecycle_rows(player_add, player_suspend, player_reinstate, player_retire),
    ("helmet-add", "Register a helmet by size.", helmet_add),
    ("helmet-sideline", "Sideline a helmet.", helmet_sideline),
    ("helmet-return", "Return a helmet to service.", helmet_return),
    ("helmet-retire", "Retire a helmet for good.", helmet_retire),
    ("match-schedule", "Book a fixture on a field.", match_schedule),
    ("match-start", "Opening faceoff of a scheduled match.", match_start),
    ("goal", "Record one goal.", goal),
    ("penalty", "Penalise a player.", penalty),
    ("faceoff", "Record a faceoff win.", faceoff),
    ("match-finish", "Full time: settle league points.", match_finish),
    ("goal-void", "Void the latest goal.", goal_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
