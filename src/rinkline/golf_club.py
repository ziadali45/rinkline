"""Golf club: slope, stroke index, and Stableford points.

Rules unique to this slice:
- Handicaps are tenths, restated for the course slope against a
  neutral 113 and taken at a ninety-five percent allowance, all
  in exact integer arithmetic with half-up rounding stated.
- Shots received fall on the hardest holes first by stroke
  index; a plus handicap gives shots back from the easiest.
- Stableford points come from the net score: two for a net par,
  floored at zero, and a picked-up ball scores nothing.
- Player names, emails, and handicaps make the registers
  manager-only, while carding scores is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.golf_club_domain import (
    CART_SPEC,
    COURSE_SPEC,
    HOLE_SPEC,
    MEMBER_KINDS,
    PLAYER_SPEC,
    ROUND_SPEC,
    SCORE_SPEC,
    SPECS,
    TEE_COLOURS,
    cancellation_refund_cents,
    course_handicap_tenths,
    green_fee_cents,
    gross_to_par,
    playing_handicap,
    quote_golf,
    stableford_points,
    strokes_received,
)
from rinkline.golf_club_services import (
    add_cart,
    add_course,
    add_hole,
    add_player,
    cancel_round,
    golf_summary,
    player_position,
    record_score,
    round_position,
    schedule_round,
    start_round,
)

__all__ = [
    "CART_SPEC",
    "COMMANDS",
    "COURSE_SPEC",
    "HOLE_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "ROUND_SPEC",
    "SCORE_SPEC",
    "SPECS",
    "TEE_COLOURS",
    "add_cart",
    "add_course",
    "add_hole",
    "add_player",
    "cancel_round",
    "cancellation_refund_cents",
    "course_handicap_tenths",
    "golf_summary",
    "green_fee_cents",
    "gross_to_par",
    "player_position",
    "playing_handicap",
    "quote_golf",
    "record_score",
    "round_position",
    "schedule_round",
    "stableford_points",
    "start_round",
    "strokes_received",
]

catalogue = commands.catalogue_of(tee_colours=TEE_COLOURS, member_kinds=MEMBER_KINDS)
list_courses = commands.lister("golf_courses", filters=("status",), int_filters=("holes",))
list_players = commands.lister("golf_players", filters=("status",))
list_holes = commands.lister(
    "golf_holes", order="hole_number", filters=("tee_colour",), int_filters=("course_id",)
)
list_rounds = commands.lister(
    "golf_rounds",
    order="starts_at",
    filters=("status",),
    int_filters=("course_id", "player_id"),
)
list_scores = commands.lister(
    "golf_scores", order="played_at", filters=("status",), int_filters=("round_id",)
)
list_carts = commands.lister("golf_carts", filters=("status",))
course_add = commands.delegate(add_course, "code", "name", "holes:int", "par:int", "slope:int")
course_sideline = commands.transitioner("golf_courses", "out_of_service")
course_return = commands.transitioner("golf_courses", "in_service")
course_retire = commands.transitioner("golf_courses", "retired")
player_add = commands.delegate(add_player, "code", "name", "email", "handicap_tenths:int")
player_suspend = commands.transitioner("golf_players", "suspended")
player_reinstate = commands.transitioner("golf_players", "active")
player_retire = commands.transitioner("golf_players", "retired")
hole_add = commands.delegate(
    add_hole,
    "course_id:int",
    "hole_number:int",
    "par:int",
    "stroke_index:int",
    "length_metres:int",
    "tee_colour",
)
cart_add = commands.delegate(add_cart, "code", "seats:int", "battery_percent:int")
cart_sideline = commands.transitioner("golf_carts", "out_of_service")
cart_return = commands.transitioner("golf_carts", "in_service")
cart_retire = commands.transitioner("golf_carts", "retired")
round_schedule = commands.delegate(
    schedule_round, "course_id:int", "player_id:int", "starts_at", "member_kind"
)
round_start = commands.delegate(start_round, "id:int")
score = commands.delegate(record_score, "round_id:int", "strokes:int", "putts:int", "played_at")
round_cancel = commands.delegate(cancel_round, "id:int", "cancelled_at")
position = commands.delegate(round_position, "id:int")
player = commands.delegate(player_position, "id:int")
quote = commands.calculator(quote_golf, "handicap_tenths:int", "slope:int", "member_kind")
summary = commands.delegate(golf_summary, "window")

COMMANDS = commands.registry(
    "golf",
    ("catalogue", "Tee colours and member kinds.", catalogue),
    ("quote", "Course handicap, playing handicap, green fee.", quote),
    ("courses", "Courses by status (manager).", list_courses),
    ("players", "Players with handicaps (manager).", list_players),
    ("holes", "Carded holes (manager).", list_holes),
    ("rounds", "Rounds by status (manager).", list_rounds),
    ("scores", "Hole scores (manager).", list_scores),
    ("carts", "Buggies (manager).", list_carts),
    ("position", "Round card so far (manager).", position),
    ("player-position", "Player rounds and Stableford (manager).", player),
    ("summary", "Golf club summary (manager).", summary),
    ("course-add", "Register a course by slope.", course_add),
    ("course-sideline", "Sideline a course.", course_sideline),
    ("course-return", "Return a course to service.", course_return),
    ("course-retire", "Retire a course for good.", course_retire),
    ("player-add", "Register a player at a handicap index.", player_add),
    ("player-suspend", "Suspend a player.", player_suspend),
    ("player-reinstate", "Reinstate a suspended player.", player_reinstate),
    ("player-retire", "Retire a player for good.", player_retire),
    ("hole-add", "Card one hole of a course.", hole_add),
    ("cart-add", "Register a buggy.", cart_add),
    ("cart-sideline", "Sideline a buggy.", cart_sideline),
    ("cart-return", "Return a buggy to service.", cart_return),
    ("cart-retire", "Retire a buggy for good.", cart_retire),
    ("round-schedule", "Book a round on a course.", round_schedule),
    ("round-start", "Tee off a scheduled round.", round_start),
    ("score", "Card the next hole of a round.", score),
    ("round-cancel", "Cancel a round for a ladder refund.", round_cancel),
)
