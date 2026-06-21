"""Baseball club: half-innings, walk-offs, and pitch ceilings.

Rules unique to this slice:
- The half-inning sequence is counted from the recorded
  halves, so top and bottom cannot skip, and only a walk-off
  bottom half may end short of three outs.
- A game ends on its stated terms: the home side leading
  after the top of the last inning does not bat, a lead taken
  in the bottom walks off, the mercy line ends a blowout, and
  a level game plays extra innings until it is decided.
- Pitch counts are capped by age band in the validator, and
  batting and earned-run averages are exact integer rates
  recomputed from the register, never typed.
- Player names and emails make the registers manager-only,
  while recording halves is operator work and the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.baseball_club_domain import (
    AGE_BANDS,
    BAT_SPEC,
    DIAMOND_SPEC,
    DIAMOND_SURFACES,
    GAME_SPEC,
    HALF_SPEC,
    MEMBER_KINDS,
    MERCY_AFTER_INNING,
    MERCY_RUNS,
    OUTS_PER_HALF,
    PITCH_LIMITS,
    PITCHING_SPEC,
    PLAYER_SPEC,
    POSITIONS,
    SCHEDULED_INNINGS,
    SPECS,
    TEAM_SPEC,
    batting_average_thousandths,
    cancellation_refund_cents,
    count_after_pitch,
    era_hundredths,
    fielding_percentage_thousandths,
    game_decided,
    half_label,
    match_fee_cents,
    on_base_thousandths,
    ops_thousandths,
    pitch_limit,
    pitches_left,
    quote_baseball,
    run_differential,
    scheduled_innings,
    slugging_thousandths,
    strikeout_share_bp,
    total_bases,
    win_percentage_thousandths,
)
from rinkline.baseball_club_reports import (
    baseball_summary,
    game_position,
    games_by_surface,
    player_position,
    recent_games,
    runs_by_half,
    standings,
    team_position,
)
from rinkline.baseball_club_services import (
    add_bat,
    add_diamond,
    add_player,
    add_team,
    cancel_game,
    record_at_bat,
    record_half,
    record_pitching,
    schedule_game,
    start_game,
    void_half,
)

__all__ = [
    "AGE_BANDS",
    "BAT_SPEC",
    "COMMANDS",
    "DIAMOND_SPEC",
    "DIAMOND_SURFACES",
    "GAME_SPEC",
    "HALF_SPEC",
    "MEMBER_KINDS",
    "MERCY_AFTER_INNING",
    "MERCY_RUNS",
    "OUTS_PER_HALF",
    "PITCHING_SPEC",
    "PITCH_LIMITS",
    "PLAYER_SPEC",
    "POSITIONS",
    "SCHEDULED_INNINGS",
    "SPECS",
    "TEAM_SPEC",
    "add_bat",
    "add_diamond",
    "add_player",
    "add_team",
    "baseball_summary",
    "batting_average_thousandths",
    "cancel_game",
    "cancellation_refund_cents",
    "count_after_pitch",
    "era_hundredths",
    "fielding_percentage_thousandths",
    "game_decided",
    "game_position",
    "games_by_surface",
    "half_label",
    "match_fee_cents",
    "on_base_thousandths",
    "ops_thousandths",
    "pitch_limit",
    "pitches_left",
    "player_position",
    "quote_baseball",
    "recent_games",
    "record_at_bat",
    "record_half",
    "record_pitching",
    "run_differential",
    "runs_by_half",
    "schedule_game",
    "scheduled_innings",
    "slugging_thousandths",
    "standings",
    "start_game",
    "strikeout_share_bp",
    "team_position",
    "total_bases",
    "void_half",
    "win_percentage_thousandths",
]

catalogue = commands.catalogue_of(
    age_bands=AGE_BANDS,
    diamond_surfaces=DIAMOND_SURFACES,
    member_kinds=MEMBER_KINDS,
    positions=POSITIONS,
    scheduled_innings=SCHEDULED_INNINGS,
)
list_diamonds = commands.lister("bb_diamonds", filters=("surface", "status"))
list_teams = commands.lister("bb_teams", filters=("status",))
list_players = commands.lister(
    "bb_players", filters=("status", "position"), int_filters=("team_id",)
)
list_bats = commands.lister(
    "bb_bats", filters=("material", "status"), int_filters=("length_inches",)
)
list_games = commands.lister(
    "bb_games",
    order="starts_at",
    filters=("status", "age_band"),
    int_filters=("diamond_id", "home_team_id", "away_team_id"),
)
list_halves = commands.lister(
    "bb_halves",
    order="played_at",
    filters=("status", "half"),
    int_filters=("game_id", "batting_team_id", "inning"),
)
list_pitching = commands.lister(
    "bb_pitching",
    order="recorded_at",
    filters=("status", "age_band"),
    int_filters=("game_id", "player_id"),
)
diamond_add = commands.delegate(add_diamond, "code", "name", "surface")
diamond_sideline = commands.transitioner("bb_diamonds", "out_of_service")
diamond_return = commands.transitioner("bb_diamonds", "in_service")
diamond_retire = commands.transitioner("bb_diamonds", "retired")
team_add = commands.delegate(add_team, "code", "name", "captain_name")
team_suspend = commands.transitioner("bb_teams", "suspended")
team_reinstate = commands.transitioner("bb_teams", "active")
team_retire = commands.transitioner("bb_teams", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "team_id:int", "position")
player_suspend = commands.transitioner("bb_players", "suspended")
player_reinstate = commands.transitioner("bb_players", "active")
player_retire = commands.transitioner("bb_players", "retired")
bat_add = commands.delegate(add_bat, "code", "length_inches:int", "material")
bat_sideline = commands.transitioner("bb_bats", "out_of_service")
bat_return = commands.transitioner("bb_bats", "in_service")
bat_retire = commands.transitioner("bb_bats", "retired")
game_schedule = commands.delegate(
    schedule_game,
    "diamond_id:int",
    "home_team_id:int",
    "away_team_id:int",
    "starts_at",
    "member_kind",
    "age_band",
)
game_start = commands.delegate(start_game, "id:int")
half = commands.delegate(
    record_half, "game_id:int", "runs:int", "hits:int", "outs:int", "played_at"
)
at_bat = commands.delegate(record_at_bat, "player_id:int", "hits:int", "at_bats:int")
pitching = commands.delegate(
    record_pitching,
    "game_id:int",
    "player_id:int",
    "pitches:int",
    "outs_recorded:int",
    "earned_runs:int",
    "recorded_at",
)
half_void = commands.delegate(void_half, "id:int")
game_cancel = commands.delegate(cancel_game, "id:int", "cancelled_at")
position = commands.delegate(game_position, "id:int")
team = commands.delegate(team_position, "id:int")
player = commands.delegate(player_position, "id:int")
standings_cmd = commands.delegate(standings, "limit:int")
quote = commands.calculator(quote_baseball, "age_band", "member_kind")
recent = commands.delegate(recent_games, "limit:int")
runs = commands.delegate(runs_by_half)
surfaces = commands.delegate(games_by_surface)
summary = commands.delegate(baseball_summary, "window")

COMMANDS = commands.registry(
    "baseball",
    ("catalogue", "Age bands, surfaces, positions, innings.", catalogue),
    ("quote", "Innings, pitch ceiling, mercy line, fee.", quote),
    ("diamonds", "Diamonds by surface (manager).", list_diamonds),
    ("teams", "Teams (manager).", list_teams),
    ("players", "Players by team and position (manager).", list_players),
    ("bats", "Bats (manager).", list_bats),
    ("games", "Games by status and age band (manager).", list_games),
    ("halves", "Recorded half-innings (manager).", list_halves),
    ("pitching", "Pitching lines (manager).", list_pitching),
    ("position", "Game halves and score (manager).", position),
    ("team-position", "Team standings inputs (manager).", team),
    ("player-position", "Player averages and pitching (manager).", player),
    ("standings", "Teams ranked by wins (manager).", standings_cmd),
    ("recent-games", "Latest finished games (manager).", recent),
    ("runs", "Runs and hits by half (manager).", runs),
    ("surfaces", "Games by diamond surface (manager).", surfaces),
    ("summary", "Baseball club summary (manager).", summary),
    ("diamond-add", "Register a diamond by surface.", diamond_add),
    ("diamond-sideline", "Sideline a diamond.", diamond_sideline),
    ("diamond-return", "Return a diamond to service.", diamond_return),
    ("diamond-retire", "Retire a diamond for good.", diamond_retire),
    ("team-add", "Register a roster under its captain.", team_add),
    ("team-suspend", "Suspend a roster.", team_suspend),
    ("team-reinstate", "Reinstate a suspended roster.", team_reinstate),
    ("team-retire", "Retire a roster for good.", team_retire),
    ("player-add", "Register a player for a roster.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("bat-add", "Register a bat by length.", bat_add),
    ("bat-sideline", "Sideline a bat.", bat_sideline),
    ("bat-return", "Return a bat to service.", bat_return),
    ("bat-retire", "Retire a bat for good.", bat_retire),
    ("game-schedule", "Book a game on a diamond.", game_schedule),
    ("game-start", "Start a scheduled game.", game_start),
    ("half", "Record the next half-inning.", half),
    ("at-bat", "Add a batting line to a register.", at_bat),
    ("pitching-record", "Record a pitching line.", pitching),
    ("half-void", "Void the latest half-inning.", half_void),
    ("game-cancel", "Cancel a game for a ladder refund.", game_cancel),
)
