"""Pickleball club: side-out scoring and serve rotation.

Rules unique to this slice:
- Only the serving side scores. Losing a rally as first server
  in doubles hands the serve to the partner; losing it as
  second server is the side out, and the rally book replays
  the whole rotation before any new rally is accepted.
- Games run to eleven, fifteen, or twenty-one, two clear, with
  a cap four points past the target so deuce cannot run all
  evening; a card the rallies cannot produce is refused.
- Ratings are hundredths, banded from novice to open.
- Player names, emails, and ratings make the registers
  manager-only, while recording games is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.pickleball_club_domain import (
    COURT_SPEC,
    FORMATS,
    GAME_SPEC,
    MATCH_SPEC,
    MEMBER_KINDS,
    PADDLE_SPEC,
    PLAYER_SPEC,
    RALLY_SPEC,
    SIDES,
    SPECS,
    SURFACES,
    cancellation_refund_cents,
    game_cap,
    game_winner,
    match_fee_cents,
    next_serve,
    other_side,
    quote_pickleball,
    rating_band,
    score_call,
    validate_final_score,
)
from rinkline.pickleball_club_services import (
    add_court,
    add_paddle,
    add_player,
    cancel_match,
    match_position,
    pickleball_summary,
    player_position,
    record_game,
    record_rally,
    schedule_match,
    start_match,
)

__all__ = [
    "COMMANDS",
    "COURT_SPEC",
    "FORMATS",
    "GAME_SPEC",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PADDLE_SPEC",
    "PLAYER_SPEC",
    "RALLY_SPEC",
    "SIDES",
    "SPECS",
    "SURFACES",
    "add_court",
    "add_paddle",
    "add_player",
    "cancel_match",
    "cancellation_refund_cents",
    "game_cap",
    "game_winner",
    "match_fee_cents",
    "match_position",
    "next_serve",
    "other_side",
    "pickleball_summary",
    "player_position",
    "quote_pickleball",
    "rating_band",
    "record_game",
    "record_rally",
    "schedule_match",
    "score_call",
    "start_match",
    "validate_final_score",
]

catalogue = commands.catalogue_of(surfaces=SURFACES, formats=FORMATS, sides=SIDES)
list_courts = commands.lister("pkl_courts", filters=("surface", "status"))
list_players = commands.lister("pkl_players", filters=("status",))
list_paddles = commands.lister("pkl_paddles", filters=("status",))
list_matches = commands.lister(
    "pkl_matches",
    order="starts_at",
    filters=("format", "status"),
    int_filters=("court_id", "player_id", "opponent_id"),
)
list_games = commands.lister(
    "pkl_games", order="played_at", filters=("status",), int_filters=("match_id",)
)
list_rallies = commands.lister(
    "pkl_rallies",
    order="played_at",
    filters=("serving_side", "status"),
    int_filters=("match_id",),
)
court_add = commands.delegate(add_court, "code", "name", "surface")
court_sideline = commands.transitioner("pkl_courts", "out_of_service")
court_return = commands.transitioner("pkl_courts", "in_service")
court_retire = commands.transitioner("pkl_courts", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "rating_hundredths:int")
player_suspend = commands.transitioner("pkl_players", "suspended")
player_reinstate = commands.transitioner("pkl_players", "active")
player_retire = commands.transitioner("pkl_players", "retired")
paddle_add = commands.delegate(add_paddle, "code", "weight_grams:int", "grip_tenths_mm:int")
paddle_sideline = commands.transitioner("pkl_paddles", "out_of_service")
paddle_return = commands.transitioner("pkl_paddles", "in_service")
paddle_retire = commands.transitioner("pkl_paddles", "retired")
match_schedule = commands.delegate(
    schedule_match,
    "court_id:int",
    "player_id:int",
    "opponent_id:int",
    "starts_at",
    "match_format",
    "target_points:int",
    "member_kind",
)
match_start = commands.delegate(start_match, "id:int")
game = commands.delegate(
    record_game, "match_id:int", "points:int", "opponent_points:int", "played_at"
)
rally = commands.delegate(record_rally, "match_id:int", "rally_winner", "played_at")
match_cancel = commands.delegate(cancel_match, "id:int", "cancelled_at")
match_pos = commands.delegate(match_position, "id:int")
player_pos = commands.delegate(player_position, "id:int")
quote = commands.calculator(
    quote_pickleball, "target_points:int", "member_kind", "rating_hundredths:int"
)
summary = commands.delegate(pickleball_summary, "window")

COMMANDS = commands.registry(
    "pickleball",
    ("catalogue", "Surfaces, formats, and sides.", catalogue),
    ("quote", "Game cap, match fee, and rating band.", quote),
    ("courts", "Courts by surface (manager).", list_courts),
    ("players", "Players with ratings (manager).", list_players),
    ("paddles", "House paddles (manager).", list_paddles),
    ("matches", "Matches by format (manager).", list_matches),
    ("games", "Recorded games (manager).", list_games),
    ("rallies", "Recorded rallies (manager).", list_rallies),
    ("position", "Match games and score (manager).", match_pos),
    ("player-position", "Player matches and band (manager).", player_pos),
    ("summary", "Pickleball club summary (manager).", summary),
    ("court-add", "Register a court by surface.", court_add),
    ("court-sideline", "Sideline a court.", court_sideline),
    ("court-return", "Return a court to service.", court_return),
    ("court-retire", "Retire a court for good.", court_retire),
    ("player-add", "Register a player at a rating.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("paddle-add", "Register a house paddle.", paddle_add),
    ("paddle-sideline", "Sideline a paddle.", paddle_sideline),
    ("paddle-return", "Return a paddle to service.", paddle_return),
    ("paddle-retire", "Retire a paddle for good.", paddle_retire),
    ("match-schedule", "Book a match on a court.", match_schedule),
    ("match-start", "Start a scheduled match.", match_start),
    ("game", "Record one finished game.", game),
    ("rally", "Score one rally.", rally),
    ("match-cancel", "Cancel a match for a ladder refund.", match_cancel),
)
