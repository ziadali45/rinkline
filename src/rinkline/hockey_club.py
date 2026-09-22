"""Hockey club: penalty corners, cards, and quarters.

Rules unique to this slice:
- A green card sits a player out for two minutes and a
  yellow for five, with the return minute derived in the
  validator; a red card returns nobody before the hooter.
- A second yellow card for the same player in a match is
  refused: the umpire shows red instead, and a sent-off
  player takes no further card at all.
- Penalty corners are registered with their outcome, so
  conversion is a bound SQL aggregate, and league points
  settle at full time from the recorded goals.
- Player registers name people, so they stay manager-only;
  recording goals and cards is operator work, and the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.command_delegates import finish_void_cancel_delegates as _finish_void_cancel_delegates
from rinkline.command_delegates import (
    player_lifecycle_rows,
    position_delegates,
    team_lifecycle_rows,
)
from rinkline.hockey_club_domain import (
    CARD_KINDS,
    GOAL_KINDS,
    MEMBER_KINDS,
    PITCH_SURFACES,
    POSITIONS,
    SPECS,
    STICK_BOWS,
    cancellation_refund_cents,
    card_rate_bp,
    card_return_minute,
    corner_goal_share_bp,
    league_points,
    match_fee_cents,
    penalty_corner_bp,
    quarter_of,
    quote_hockey,
    result_band,
    scorer_share_bp,
    strike_rate_bp,
    suspension_minutes,
)
from rinkline.hockey_club_reports import (
    goals_by_kind,
    hockey_summary,
    league_table,
    match_position,
    matches_by_surface,
    player_position,
    recent_goals,
    team_position,
)
from rinkline.hockey_club_services import (
    add_pitch,
    add_player,
    add_stick,
    add_team,
    cancel_match,
    finish_match,
    record_card,
    record_corner,
    record_goal,
    schedule_match,
    start_match,
    void_goal,
)

# Public surface: the registry contract (SPECS, COMMANDS) plus the
# service/report/domain names callers actually use. Spec and
# constant re-exports nothing imported are gone; those live in
# ``hockey_club_domain`` for anyone who needs them.
__all__ = [
    "COMMANDS",
    "SPECS",
    "add_pitch",
    "add_player",
    "add_stick",
    "add_team",
    "cancel_match",
    "cancellation_refund_cents",
    "card_rate_bp",
    "card_return_minute",
    "corner_goal_share_bp",
    "finish_match",
    "goals_by_kind",
    "hockey_summary",
    "league_points",
    "league_table",
    "match_fee_cents",
    "match_position",
    "matches_by_surface",
    "penalty_corner_bp",
    "player_position",
    "quarter_of",
    "quote_hockey",
    "recent_goals",
    "record_card",
    "record_corner",
    "record_goal",
    "result_band",
    "schedule_match",
    "scorer_share_bp",
    "start_match",
    "strike_rate_bp",
    "suspension_minutes",
    "team_position",
    "void_goal",
]

catalogue = commands.catalogue_of(
    member_kinds=MEMBER_KINDS,
    pitch_surfaces=PITCH_SURFACES,
    positions=POSITIONS,
    goal_kinds=GOAL_KINDS,
    card_kinds=CARD_KINDS,
    stick_bows=STICK_BOWS,
)
list_pitches = commands.lister("hoc_pitches", filters=("surface", "status"))
list_teams = commands.lister("hoc_teams", filters=("status",))
list_players = commands.lister(
    "hoc_players", filters=("status", "position"), int_filters=("team_id",)
)
list_sticks = commands.lister("hoc_sticks", filters=("bow", "status"), int_filters=("length_cm",))
list_matches = commands.lister(
    "hoc_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("pitch_id", "home_team_id", "away_team_id"),
)
list_goals = commands.lister(
    "hoc_goals",
    order="scored_at",
    filters=("status", "kind"),
    int_filters=("match_id", "team_id", "scorer_id"),
)
list_cards = commands.lister(
    "hoc_cards",
    order="carded_at",
    filters=("status", "kind"),
    int_filters=("match_id", "player_id"),
)
list_corners = commands.lister(
    "hoc_penalty_corners",
    order="recorded_at",
    filters=("status", "outcome"),
    int_filters=("match_id", "team_id"),
)
pitch_add = commands.delegate(add_pitch, "code", "name", "surface")
pitch_sideline = commands.transitioner("hoc_pitches", "out_of_service")
pitch_return = commands.transitioner("hoc_pitches", "in_service")
pitch_retire = commands.transitioner("hoc_pitches", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("hoc_teams", "suspended")
team_reinstate = commands.transitioner("hoc_teams", "active")
team_retire = commands.transitioner("hoc_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("hoc_players", "suspended")
player_reinstate = commands.transitioner("hoc_players", "active")
player_retire = commands.transitioner("hoc_players", "retired")
stick_add = commands.delegate(add_stick, "code", "length_cm:int", "bow")
stick_sideline = commands.transitioner("hoc_sticks", "out_of_service")
stick_return = commands.transitioner("hoc_sticks", "in_service")
stick_retire = commands.transitioner("hoc_sticks", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "pitch_id:int",
    "starts_at",
    "member_kind",
    "home_team_id:int",
    "away_team_id:int",
)
match_start = commands.delegate(start_match, "id:int")
goal = commands.delegate(
    record_goal, "match_id:int", "team_id:int", "kind", "scorer_id:int", "minute:int", "scored_at"
)
card = commands.delegate(
    record_card, "match_id:int", "player_id:int", "kind", "minute:int", "offence", "carded_at"
)
corner = commands.delegate(
    record_corner, "match_id:int", "team_id:int", "minute:int", "outcome", "recorded_at"
)
match_finish, goal_void, match_cancel = _finish_void_cancel_delegates(
    finish_match, void_goal, cancel_match
)
position, team, player, table = position_delegates(
    match_position, team_position, player_position, league_table
)
quote = commands.calculator(quote_hockey, "green_cards:int", "yellow_cards:int", "member_kind")
recent = commands.delegate(recent_goals, "limit:int")
kinds = commands.delegate(goals_by_kind)
surfaces = commands.delegate(matches_by_surface)
summary = commands.delegate(hockey_summary, "window")

COMMANDS = commands.registry(
    "hockey",
    ("catalogue", "Surfaces, positions, goal and card kinds.", catalogue),
    ("quote", "Card suspension minutes and fee.", quote),
    ("pitches", "Pitches by surface (manager).", list_pitches),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("sticks", "Sticks by bow (manager).", list_sticks),
    ("matches", "Matches by status (manager).", list_matches),
    ("goals", "Recorded goals (manager).", list_goals),
    ("cards", "Cards shown (manager).", list_cards),
    ("corners", "Penalty corners (manager).", list_corners),
    ("position", "Match score, cards, corners (manager).", position),
    ("team-position", "Team league and corner totals (manager).", team),
    ("player-position", "Player goals and cards (manager).", player),
    ("table", "League standings (manager).", table),
    ("recent-goals", "Latest goals (manager).", recent),
    ("kinds", "Goals and cards by kind (manager).", kinds),
    ("surfaces", "Matches by pitch surface (manager).", surfaces),
    ("summary", "Hockey club summary (manager).", summary),
    ("pitch-add", "Register a hockey pitch by surface.", pitch_add),
    ("pitch-sideline", "Sideline a hockey pitch.", pitch_sideline),
    ("pitch-return", "Return a hockey pitch to service.", pitch_return),
    ("pitch-retire", "Retire a hockey pitch for good.", pitch_retire),
    *team_lifecycle_rows(team_add, team_suspend, team_reinstate, team_retire),
    *player_lifecycle_rows(player_add, player_suspend, player_reinstate, player_retire),
    ("stick-add", "Register a stick by length and bow.", stick_add),
    ("stick-sideline", "Sideline a stick.", stick_sideline),
    ("stick-return", "Return a stick to service.", stick_return),
    ("stick-retire", "Retire a stick for good.", stick_retire),
    ("match-schedule", "Book a fixture on a pitch.", match_schedule),
    ("match-start", "Push back a scheduled match.", match_start),
    ("goal", "Record one goal.", goal),
    ("card", "Card a player.", card),
    ("corner", "Record a penalty corner.", corner),
    ("match-finish", "Full time: settle league points.", match_finish),
    ("goal-void", "Void the latest goal.", goal_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
