"""Squash club: tins, point-a-rally games, let/stroke appeals.

Rules unique to this slice:
- A game closes at eleven with a two-point margin and runs past
  ten-all until the margin lands; a score a game could never
  end on, like 12-9, is refused on the row.
- Courts carry the tin and width of their kind — 480 mm singles,
  330 mm doubles — and rackets stay inside the head-area and
  frame-length ceilings.
- Appeals are decided as stroke, let, or no-let, and the point
  each outcome carries is computed, never typed.
- Player and racket-owner names make the registers manager-only,
  while recording games and appeals is operator work and the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.squash_club_domain import (
    APPEAL_KINDS,
    APPEAL_SPEC,
    BEST_OF,
    COURT_KINDS,
    COURT_SPEC,
    GAME_SPEC,
    GRADES,
    MATCH_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    RACKET_SPEC,
    SPECS,
    appeal_point,
    cancellation_refund_cents,
    game_winner,
    games_to_win,
    match_fee_cents,
    quote_squash,
    rating_delta,
    serve_box,
    valid_final_score,
)
from rinkline.squash_club_services import (
    add_court,
    add_player,
    add_racket,
    court_position,
    player_position,
    record_appeal,
    record_game,
    schedule_match,
    squash_summary,
    start_match,
)
from rinkline.squash_club_services import cancel_squash_match as cancel_match

__all__ = [
    "APPEAL_KINDS",
    "APPEAL_SPEC",
    "BEST_OF",
    "COMMANDS",
    "COURT_KINDS",
    "COURT_SPEC",
    "GAME_SPEC",
    "GRADES",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "RACKET_SPEC",
    "SPECS",
    "add_court",
    "add_player",
    "add_racket",
    "appeal_point",
    "cancel_match",
    "cancellation_refund_cents",
    "court_position",
    "game_winner",
    "games_to_win",
    "match_fee_cents",
    "player_position",
    "quote_squash",
    "rating_delta",
    "record_appeal",
    "record_game",
    "schedule_match",
    "serve_box",
    "squash_summary",
    "start_match",
    "valid_final_score",
]

catalogue = commands.catalogue_of(court_kinds=COURT_KINDS, grades=GRADES, appeals=APPEAL_KINDS)
list_courts = commands.lister("squash_courts", filters=("court_kind", "status"))
list_players = commands.lister("squash_players", order="rating", filters=("grade", "status"))
list_rackets = commands.lister("squash_rackets", filters=("status",))
list_matches = commands.lister(
    "squash_matches", order="starts_at", filters=("status",), int_filters=("court_id",)
)
list_games = commands.lister(
    "squash_games", order="played_at", filters=("status",), int_filters=("match_id",)
)
list_appeals = commands.lister(
    "squash_appeals", order="decided_at", filters=("kind", "status"), int_filters=("match_id",)
)
court_add = commands.delegate(add_court, "code", "name", "court_kind")
court_sideline = commands.transitioner("squash_courts", "out_of_service")
court_return = commands.transitioner("squash_courts", "in_service")
court_retire = commands.transitioner("squash_courts", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "rating:int", "grade")
player_suspend = commands.transitioner("squash_players", "suspended")
player_reinstate = commands.transitioner("squash_players", "active")
player_retire = commands.transitioner("squash_players", "retired")
racket_add = commands.delegate(
    add_racket,
    "code",
    "owner_name",
    "head_area_sq_cm:int",
    "length_mm:int",
    "string_tension_lb:int",
)
racket_lost = commands.transitioner("squash_rackets", "lost")
racket_found = commands.transitioner("squash_rackets", "in_bag")
racket_retire = commands.transitioner("squash_rackets", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "court_id:int",
    "player_one_id:int",
    "player_two_id:int",
    "kind",
    "best_of:int",
    "starts_at",
)
match_start = commands.delegate(start_match, "id:int")
game = commands.delegate(
    record_game,
    "match_id:int",
    "points_one:int",
    "points_two:int",
    "minutes:int",
    "at",
)
appeal = commands.delegate(
    record_appeal,
    "match_id:int",
    "appellant_id:int",
    "kind",
    "rally_score_one:int",
    "rally_score_two:int",
    "decided_at",
)
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
position = commands.delegate(court_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(
    quote_squash, "court_kind", "best_of:int", "member_kind", "points_won:int"
)
summary = commands.delegate(squash_summary, "window")

COMMANDS = commands.registry(
    "squash",
    ("catalogue", "Court kinds, grades, and appeal outcomes.", catalogue),
    ("quote", "Exact fee, games needed, tin, serve box.", quote),
    ("courts", "Courts with tin heights (manager).", list_courts),
    ("players", "Players with ratings and emails (manager).", list_players),
    ("rackets", "Rackets with owner names (manager).", list_rackets),
    ("matches", "Matches with game scores (manager).", list_matches),
    ("games", "Games with point scores (manager).", list_games),
    ("appeals", "Let and stroke decisions (manager).", list_appeals),
    ("position", "Court matches, games, appeals, fees (manager).", position),
    ("player-position", "Player wins, points, appeals (manager).", player),
    ("summary", "Squash club summary (manager).", summary),
    ("court-add", "Register a court by kind.", court_add),
    ("court-sideline", "Sideline a court.", court_sideline),
    ("court-return", "Return a court to service.", court_return),
    ("court-retire", "Retire a court for good.", court_retire),
    ("player-add", "Register a player by grade.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("racket-add", "Register a racket by head and frame.", racket_add),
    ("racket-lost", "Mark a racket lost.", racket_lost),
    ("racket-found", "Return a racket to the bag.", racket_found),
    ("racket-retire", "Retire a racket for good.", racket_retire),
    ("match-schedule", "Schedule a match on a court.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("game", "Record one finished game.", game),
    ("appeal", "Record a let or stroke decision.", appeal),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
