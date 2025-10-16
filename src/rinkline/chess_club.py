"""Chess club: players, club nights, rated games, and puzzles.

Rules unique to this slice:
- Ratings move on the club's published expected-score table with
  a K factor by experience; both players move in one transaction
  with the recorded game, never one without the other.
- A board hosts one recorded game a night, a player never plays
  both colours, and the stored score must match the result word.
- Puzzle attempts move a separate puzzle rating, and the night
  fee is exact cents paid once per player per night.
- Player names, emails, membership dates, and fees are sensitive:
  registers, standings, positions, and the summary need a manager.
  Recording games and puzzle attempts is operator work; catalogue
  and the rating quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.chess_club_domain import (
    EXPECTED_BP,
    GAME_SPEC,
    NIGHT_SPEC,
    OPENINGS,
    PLAYER_SPEC,
    PUZZLE_SPEC,
    PUZZLE_THEMES,
    RESULTS,
    SPECS,
    basis_points,
    elo_delta,
    expected_score_bp,
    k_factor,
    night_capacity,
    puzzle_delta,
    rating_band,
    time_control_class,
)
from rinkline.chess_club_services import (
    attempt_puzzle,
    chess_summary,
    members_due,
    night_position,
    night_standings,
    pay_night_fee,
    quote_chess,
    record_game,
)

__all__ = [
    "EXPECTED_BP",
    "GAME_SPEC",
    "NIGHT_SPEC",
    "OPENINGS",
    "PLAYER_SPEC",
    "PUZZLE_SPEC",
    "PUZZLE_THEMES",
    "RESULTS",
    "SPECS",
    "attempt_puzzle",
    "basis_points",
    "chess_summary",
    "elo_delta",
    "expected_score_bp",
    "k_factor",
    "members_due",
    "night_capacity",
    "night_position",
    "night_standings",
    "pay_night_fee",
    "puzzle_delta",
    "quote_chess",
    "rating_band",
    "record_game",
    "time_control_class",
]

# -- CLI layer -------------------------------------------------------
chess_catalogue = commands.catalogue_of(openings=OPENINGS, puzzle_themes=PUZZLE_THEMES)
chess_quote = commands.calculator(
    quote_chess, "rating:int", "opponent_rating:int", "score_bp:int", "games_played:int"
)
chess_players = commands.lister("chess_players", order="rating", filters=("status",))
chess_player_add = commands.creator(
    "chess_players", ("name", "email", "rating", "puzzle_rating", "member_until")
)
chess_nights = commands.lister("chess_nights", order="starts_at", filters=("status",))
chess_night_add = commands.creator(
    "chess_nights", ("title", "starts_at", "ends_at", "boards", "fee_cents")
)
chess_game_record = commands.delegate(
    record_game,
    "night_id:int",
    "white_id:int",
    "black_id:int",
    "board:int",
    "opening",
    "result",
    "moves:int",
    "played_at:datestr",
)
chess_games = commands.lister(
    "chess_games", order="played_at", filters=("opening", "result"), int_filters=("night_id",)
)
chess_puzzles = commands.lister("chess_puzzles", order="rating", filters=("theme", "status"))
chess_puzzle_add = commands.creator("chess_puzzles", ("code", "theme", "rating", "solution_moves"))
chess_puzzle_attempt = commands.delegate(
    attempt_puzzle,
    "puzzle_id:int",
    "player_id:int",
    "attempted_at:datestr",
    "solved:flag",
    "seconds:int",
)
chess_pay = commands.delegate(
    pay_night_fee, "player_id:int", "night_id:int", "amount_cents:int", "paid_at:datestr"
)
chess_payments = commands.lister(
    "chess_payments", order="paid_at", filters=("status",), int_filters=("night_id",)
)
chess_standings = commands.delegate(night_standings, "night_id:int")
chess_members_due = commands.delegate(members_due, "at:date", "within_days:int=30")
chess_position = commands.delegate(night_position, "night_id:int")
chess_summary_cmd = commands.delegate(chess_summary, "window")

COMMANDS = commands.registry(
    "chess",
    ("catalogue", "Openings and puzzle themes.", chess_catalogue),
    ("quote", "Rating delta for a result shape.", chess_quote),
    ("players", "Player register (manager).", chess_players),
    ("player-add", "Register a player (manager).", chess_player_add),
    ("nights", "Club night register (manager).", chess_nights),
    ("night-add", "Schedule a club night (manager).", chess_night_add),
    ("game-record", "Record a rated game.", chess_game_record),
    ("games", "Game register (manager).", chess_games),
    ("puzzles", "Puzzle register (manager).", chess_puzzles),
    ("puzzle-add", "Add a puzzle (manager).", chess_puzzle_add),
    ("puzzle-attempt", "Attempt a puzzle.", chess_puzzle_attempt),
    ("pay", "Pay a club-night fee (manager).", chess_pay),
    ("payments", "Fee payment register (manager).", chess_payments),
    ("standings", "One night's standings (manager).", chess_standings),
    ("members-due", "Memberships lapsing soon (manager).", chess_members_due),
    ("position", "One night's boards and fees (manager).", chess_position),
    ("summary", "Chess summary over a window (manager).", chess_summary_cmd),
)
