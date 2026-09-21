"""Badminton club: rally scoring, shuttle speeds, court fees.

Rules unique to this slice:
- A game runs to twenty-one by two with a thirty cap, and a
  finished score must be one the game could actually stop
  at; two games settle a match inside the game transaction.
- Shuttle speed follows hall temperature in tenths, string
  tension sits in the player's grade band, and court fees
  run per started half hour at the peak band the booking
  starts in, refunded by notice ladder on cancellation.
- Player, booker, and racket-owner names make the registers
  manager-only; bookings, matches, and games are operator
  work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.badminton_club_domain import (
    BOOKING_SPEC,
    COURT_SPEC,
    GAME_SPEC,
    MATCH_SPEC,
    RACKET_SPEC,
    SPECS,
)
from rinkline.badminton_club_scoring import (
    COURT_SURFACES,
    MATCH_FORMATS,
    PLAYER_GRADES,
    cancellation_refund_cents,
    court_fee_cents,
    game_score_legal,
    game_winner,
    grip_size,
    ladder_points,
    peak_band,
    quote_badminton,
    rally_seconds_estimate,
    restring_due_hours,
    shuttle_speed,
    shuttle_tube_cents,
    shuttles_grams,
    tension_ok,
)
from rinkline.badminton_club_services import (
    add_court,
    add_racket,
    badminton_summary,
    book_court,
    cancel_booking,
    court_position,
    match_position,
    player_matches,
    record_game,
    restring_racket,
    start_match,
    use_shuttles,
)

__all__ = [
    "BOOKING_SPEC",
    "COMMANDS",
    "COURT_SPEC",
    "COURT_SURFACES",
    "GAME_SPEC",
    "MATCH_FORMATS",
    "MATCH_SPEC",
    "PLAYER_GRADES",
    "RACKET_SPEC",
    "SPECS",
    "add_court",
    "add_racket",
    "badminton_summary",
    "book_court",
    "cancel_booking",
    "cancellation_refund_cents",
    "court_fee_cents",
    "court_position",
    "game_score_legal",
    "game_winner",
    "grip_size",
    "ladder_points",
    "match_position",
    "peak_band",
    "player_matches",
    "quote_badminton",
    "rally_seconds_estimate",
    "record_game",
    "restring_due_hours",
    "restring_racket",
    "shuttle_speed",
    "shuttle_tube_cents",
    "shuttles_grams",
    "start_match",
    "tension_ok",
    "use_shuttles",
]

catalogue = commands.catalogue_of(
    surfaces=COURT_SURFACES, formats=MATCH_FORMATS, grades=PLAYER_GRADES
)
list_courts = commands.lister("badminton_courts", filters=("surface", "status"))
list_bookings = commands.lister(
    "badminton_bookings", order="starts_at", filters=("status",), int_filters=("court_id",)
)
list_matches = commands.lister(
    "badminton_matches", filters=("match_format", "status"), int_filters=("booking_id",)
)
list_rackets = commands.lister("badminton_rackets", filters=("grade", "status"))
court_add = commands.delegate(add_court, "code", "name", "surface", "net_height_mm:int")
court_sideline = commands.transitioner("badminton_courts", "out_of_service")
court_return = commands.transitioner("badminton_courts", "in_service")
court_retire = commands.transitioner("badminton_courts", "retired")
book = commands.delegate(book_court, "court_id:int", "booked_by", "starts_at", "ends_at")
checkin = commands.transitioner("badminton_bookings", "checked_in")
noshow = commands.transitioner("badminton_bookings", "no_show")
cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at")
match_start = commands.delegate(
    start_match, "booking_id:int", "match_format", "home_name", "away_name"
)
game = commands.delegate(
    record_game, "match_id:int", "game_number:int", "home_points:int", "away_points:int"
)
game_void = commands.transitioner("badminton_games", "void")
walkover = commands.transitioner("badminton_matches", "walkover", extra_keys=("winner",))
shuttles = commands.delegate(use_shuttles, "id:int", "shuttles_used:int")
racket_add = commands.delegate(
    add_racket, "code", "owner_name", "grade", "tension_lbs:int", "strung_at"
)
restring = commands.delegate(restring_racket, "id:int", "tension_lbs:int", "strung_at")
racket_sideline = commands.transitioner("badminton_rackets", "out_of_service")
racket_return = commands.transitioner("badminton_rackets", "in_service")
position = commands.delegate(court_position, "id:int")
match = commands.delegate(match_position, "id:int")
quote = commands.calculator(quote_badminton, "starts_at", "minutes:int", "temp_tenths_c:int")
player = commands.delegate(player_matches, "player_name")
summary = commands.delegate(badminton_summary, "window")

COMMANDS = commands.registry(
    "badminton",
    ("catalogue", "Surfaces, match formats, and player grades.", catalogue),
    ("quote", "Exact court fee, peak band, and shuttle speed.", quote),
    ("courts", "Courts with net heights (manager).", list_courts),
    ("bookings", "Bookings with booker names (manager).", list_bookings),
    ("matches", "Matches with player names (manager).", list_matches),
    ("rackets", "Rackets with owner names (manager).", list_rackets),
    ("position", "Court bookings and fees (manager).", position),
    ("match-position", "Games, rally totals, and ladder points (manager).", match),
    ("player-matches", "Player matches either side (manager).", player),
    ("summary", "Badminton summary (manager).", summary),
    ("court-add", "Register a court at playing height.", court_add),
    ("court-sideline", "Sideline a court for repair.", court_sideline),
    ("court-return", "Return a court to service.", court_return),
    ("court-retire", "Retire a court for good.", court_retire),
    ("book", "Book a court in its peak band.", book),
    ("checkin", "Check in a court booking.", checkin),
    ("noshow", "Mark a booking no-show.", noshow),
    ("cancel", "Cancel a booking for a ladder refund.", cancel),
    ("match-start", "Start the match a court hosts.", match_start),
    ("game", "Record a finished game score.", game),
    ("game-void", "Void a mistaken game score.", game_void),
    ("walkover", "Award a match by walkover.", walkover),
    ("shuttles", "Settle shuttles a match consumed.", shuttles),
    ("racket-add", "Register a racket in its tension band.", racket_add),
    ("restring", "Restring a racket at a stated tension.", restring),
    ("racket-sideline", "Sideline a racket.", racket_sideline),
    ("racket-return", "Return a racket to service.", racket_return),
)
