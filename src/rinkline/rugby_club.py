"""Rugby club: scoring kinds, bonus points, and the sin-bin.

Rules unique to this slice:
- Points come from the scoring kind alone — try, conversion,
  penalty, drop goal, and the seven-point penalty try after
  which no conversion may follow — recomputed in the
  validator, with match totals re-summed in SQL per event.
- A conversion belongs to the try immediately before it, by
  the same team, within a minute; scoring minutes never run
  backwards on the scoresheet.
- League points settle at the whistle from the recorded
  score: four for a win, two for a draw, a bonus for four
  tries, and a bonus for losing by seven or fewer.
- Player names and emails make the registers manager-only,
  while recording scores is operator work and the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.rugby_club_domain import (
    BALL_SPEC,
    CARD_SPEC,
    DRAW_POINTS,
    LOSING_BONUS_MARGIN,
    MATCH_MINUTES,
    MATCH_SPEC,
    MEMBER_KINDS,
    PITCH_SPEC,
    PITCH_SURFACES,
    PLAYER_SPEC,
    POSITIONS,
    SCORE_POINTS,
    SCORE_SPEC,
    SIN_BIN_MINUTES,
    SPECS,
    TEAM_SPEC,
    TRY_BONUS_TRIES,
    TRY_KINDS,
    WIN_POINTS,
    cancellation_refund_cents,
    card_rate_bp,
    conversion_success_bp,
    conversion_window_ok,
    is_try,
    kick_points,
    league_points,
    margin_band,
    match_fee_cents,
    points_per_match_bp,
    quote_rugby,
    score_points,
    scoring_share_bp,
    sin_bin_return_minute,
    try_rate_bp,
    try_share_bp,
)
from rinkline.rugby_club_reports import (
    league_table,
    match_position,
    matches_by_surface,
    player_position,
    recent_scores,
    rugby_summary,
    scores_by_kind,
    team_position,
)
from rinkline.rugby_club_services import (
    add_ball,
    add_pitch,
    add_player,
    add_team,
    cancel_match,
    finish_match,
    record_card,
    record_score,
    schedule_match,
    start_match,
    void_score,
)

__all__ = [
    "BALL_SPEC",
    "CARD_SPEC",
    "COMMANDS",
    "DRAW_POINTS",
    "LOSING_BONUS_MARGIN",
    "MATCH_MINUTES",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PITCH_SPEC",
    "PITCH_SURFACES",
    "PLAYER_SPEC",
    "POSITIONS",
    "SCORE_POINTS",
    "SCORE_SPEC",
    "SIN_BIN_MINUTES",
    "SPECS",
    "TEAM_SPEC",
    "TRY_BONUS_TRIES",
    "TRY_KINDS",
    "WIN_POINTS",
    "add_ball",
    "add_pitch",
    "add_player",
    "add_team",
    "cancel_match",
    "cancellation_refund_cents",
    "card_rate_bp",
    "conversion_success_bp",
    "conversion_window_ok",
    "finish_match",
    "is_try",
    "kick_points",
    "league_points",
    "league_table",
    "margin_band",
    "match_fee_cents",
    "match_position",
    "matches_by_surface",
    "player_position",
    "points_per_match_bp",
    "quote_rugby",
    "recent_scores",
    "record_card",
    "record_score",
    "rugby_summary",
    "schedule_match",
    "score_points",
    "scores_by_kind",
    "scoring_share_bp",
    "sin_bin_return_minute",
    "start_match",
    "team_position",
    "try_rate_bp",
    "try_share_bp",
    "void_score",
]

catalogue = commands.catalogue_of(
    member_kinds=MEMBER_KINDS,
    pitch_surfaces=PITCH_SURFACES,
    positions=POSITIONS,
    score_points=SCORE_POINTS,
)
list_pitches = commands.lister("rug_pitches", filters=("surface", "status"))
list_teams = commands.lister("rug_teams", filters=("status",))
list_players = commands.lister(
    "rug_players", filters=("status", "position"), int_filters=("team_id",)
)
list_balls = commands.lister("rug_balls", filters=("grip", "status"), int_filters=("size",))
list_matches = commands.lister(
    "rug_matches",
    order="starts_at",
    filters=("status",),
    int_filters=("pitch_id", "home_team_id", "away_team_id"),
)
list_scores = commands.lister(
    "rug_scores",
    order="scored_at",
    filters=("status", "kind"),
    int_filters=("match_id", "team_id", "player_id"),
)
list_cards = commands.lister(
    "rug_cards", order="carded_at", filters=("status",), int_filters=("match_id", "player_id")
)
pitch_add = commands.delegate(add_pitch, "code", "name", "surface")
pitch_sideline = commands.transitioner("rug_pitches", "out_of_service")
pitch_return = commands.transitioner("rug_pitches", "in_service")
pitch_retire = commands.transitioner("rug_pitches", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("rug_teams", "suspended")
team_reinstate = commands.transitioner("rug_teams", "active")
team_retire = commands.transitioner("rug_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("rug_players", "suspended")
player_reinstate = commands.transitioner("rug_players", "active")
player_retire = commands.transitioner("rug_players", "retired")
ball_add = commands.delegate(add_ball, "code", "size:int", "grip")
ball_sideline = commands.transitioner("rug_balls", "out_of_service")
ball_return = commands.transitioner("rug_balls", "in_service")
ball_retire = commands.transitioner("rug_balls", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "pitch_id:int",
    "home_team_id:int",
    "away_team_id:int",
    "starts_at",
    "member_kind",
)
match_start = commands.delegate(start_match, "id:int")
score = commands.delegate(
    record_score, "match_id:int", "team_id:int", "player_id:int", "kind", "minute:int", "scored_at"
)
card = commands.delegate(
    record_card, "match_id:int", "player_id:int", "minute:int", "offence", "carded_at"
)
match_finish = commands.delegate(finish_match, "id:int")
score_void = commands.delegate(void_score, "id:int")
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(match_position, "id:int")
team = commands.delegate(team_position, "id:int")
player = commands.delegate(player_position, "id:int")
table = commands.delegate(league_table, "limit:int")
quote = commands.calculator(quote_rugby, "home_tries:int", "member_kind")
recent = commands.delegate(recent_scores, "limit:int")
kinds = commands.delegate(scores_by_kind)
surfaces = commands.delegate(matches_by_surface)
summary = commands.delegate(rugby_summary, "window")

COMMANDS = commands.registry(
    "rugby",
    ("catalogue", "Surfaces, positions, scoring values.", catalogue),
    ("quote", "Try-bonus line, sin-bin, and fee.", quote),
    ("pitches", "Pitches by surface (manager).", list_pitches),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("balls", "Match balls (manager).", list_balls),
    ("matches", "Matches by status (manager).", list_matches),
    ("scores", "Recorded scores (manager).", list_scores),
    ("cards", "Sin-bin cards (manager).", list_cards),
    ("position", "Match score and cards (manager).", position),
    ("team-position", "Team league totals (manager).", team),
    ("player-position", "Player tries and cards (manager).", player),
    ("table", "League standings (manager).", table),
    ("recent-scores", "Latest scoring events (manager).", recent),
    ("kinds", "Scoring events by kind (manager).", kinds),
    ("surfaces", "Matches by pitch surface (manager).", surfaces),
    ("summary", "Rugby club summary (manager).", summary),
    ("pitch-add", "Register a rugby pitch by surface.", pitch_add),
    ("pitch-sideline", "Sideline a rugby pitch.", pitch_sideline),
    ("pitch-return", "Return a rugby pitch to service.", pitch_return),
    ("pitch-retire", "Retire a rugby pitch for good.", pitch_retire),
    ("team-add", "Register a team under its captain.", team_add),
    ("team-suspend", "Suspend a team.", team_suspend),
    ("team-reinstate", "Reinstate a suspended team.", team_reinstate),
    ("team-retire", "Retire a team for good.", team_retire),
    ("player-add", "Register a player for a team.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("ball-add", "Register a match ball.", ball_add),
    ("ball-sideline", "Sideline a ball.", ball_sideline),
    ("ball-return", "Return a ball to service.", ball_return),
    ("ball-retire", "Retire a ball for good.", ball_retire),
    ("match-schedule", "Book a fixture on a pitch.", match_schedule),
    ("match-start", "Kick off a scheduled match.", match_start),
    ("score", "Record one scoring event.", score),
    ("card", "Sin-bin a player for ten minutes.", card),
    ("match-finish", "Full time: settle league points.", match_finish),
    ("score-void", "Void the latest scoring event.", score_void),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
