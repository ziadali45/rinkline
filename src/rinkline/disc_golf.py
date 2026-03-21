"""Disc golf: par bands, flight numbers, rounds, lost discs.

Rules unique to this slice:
- A hole's par follows its distance band, a round starts
  only on a course standing every hole, and completion
  counts and sums the card in SQL before rating it.
- Disc speed sits in its kind's band, stability derives
  from turn and fade, and a disc over the weight ceiling
  cannot be thrown however straight it flies.
- Round fees follow course size at the member kind's
  basis-point share; player and owner names make the
  registers manager-only, while rounds and scores are
  operator work and catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.disc_golf_domain import (
    COURSE_SPEC,
    DISC_KINDS,
    DISC_SPEC,
    HOLE_SPEC,
    MEMBER_KINDS,
    ROUND_SPEC,
    SCORE_SPEC,
    SPECS,
    TEE_KINDS,
    cancellation_refund_cents,
    disc_for_distance,
    league_points,
    par_for_distance,
    putt_circle,
    quote_disc_golf,
    round_fee_cents,
    round_rating,
    score_name,
    speed_ok,
    stability,
)
from rinkline.disc_golf_services import (
    abandon_round,
    add_course,
    add_disc,
    add_hole,
    complete_round,
    course_position,
    disc_golf_summary,
    player_rounds,
    record_score,
    round_position,
    start_round,
)

__all__ = [
    "COMMANDS",
    "COURSE_SPEC",
    "DISC_KINDS",
    "DISC_SPEC",
    "HOLE_SPEC",
    "MEMBER_KINDS",
    "ROUND_SPEC",
    "SCORE_SPEC",
    "SPECS",
    "TEE_KINDS",
    "abandon_round",
    "add_course",
    "add_disc",
    "add_hole",
    "cancellation_refund_cents",
    "complete_round",
    "course_position",
    "disc_for_distance",
    "disc_golf_summary",
    "league_points",
    "par_for_distance",
    "player_rounds",
    "putt_circle",
    "quote_disc_golf",
    "record_score",
    "round_fee_cents",
    "round_position",
    "round_rating",
    "score_name",
    "speed_ok",
    "stability",
    "start_round",
]

catalogue = commands.catalogue_of(tee_kinds=TEE_KINDS, disc_kinds=DISC_KINDS)
list_courses = commands.lister("discgolf_courses", filters=("tee_kind", "status"))
list_holes = commands.lister(
    "discgolf_holes", order="hole_number", filters=("status",), int_filters=("course_id",)
)
list_rounds = commands.lister(
    "discgolf_rounds",
    order="started_at",
    filters=("member_kind", "status"),
    int_filters=("course_id",),
)
list_discs = commands.lister("discgolf_discs", filters=("disc_kind", "stability", "status"))
course_add = commands.delegate(add_course, "code", "name", "holes_count:int", "tee_kind")
course_rest = commands.transitioner("discgolf_courses", "resting")
course_reopen = commands.transitioner("discgolf_courses", "open")
course_close = commands.transitioner("discgolf_courses", "closed")
hole_add = commands.delegate(add_hole, "course_id:int", "hole_number:int", "distance_m:int")
hole_sideline = commands.transitioner("discgolf_holes", "out_of_service")
hole_return = commands.transitioner("discgolf_holes", "in_service")
round_start = commands.delegate(
    start_round, "course_id:int", "player_name", "member_kind", "started_at"
)
score = commands.delegate(record_score, "round_id:int", "hole_id:int", "throws:int", "recorded_at")
score_void = commands.transitioner("discgolf_scores", "void")
round_complete = commands.delegate(complete_round, "id:int")
round_abandon = commands.delegate(abandon_round, "id:int", "abandoned_at")
disc_add = commands.delegate(
    add_disc,
    "code",
    "owner_name",
    "disc_kind",
    "speed:int",
    "glide:int",
    "turn:int",
    "fade:int",
    "weight_grams:int",
)
disc_lost = commands.transitioner("discgolf_discs", "lost")
disc_found = commands.transitioner("discgolf_discs", "in_bag")
disc_retire = commands.transitioner("discgolf_discs", "retired")
position = commands.delegate(course_position, "id:int")
round_card = commands.delegate(round_position, "id:int")
quote = commands.calculator(quote_disc_golf, "holes_count:int", "member_kind", "distance_m:int")
player = commands.delegate(player_rounds, "player_name")
summary = commands.delegate(disc_golf_summary, "window")

COMMANDS = commands.registry(
    "discgolf",
    ("catalogue", "Tee kinds and disc kinds.", catalogue),
    ("quote", "Exact round fee and hole par.", quote),
    ("courses", "Courses with tee kinds (manager).", list_courses),
    ("holes", "Holes with distances and pars (manager).", list_holes),
    ("rounds", "Rounds with player names (manager).", list_rounds),
    ("discs", "Discs with owner names (manager).", list_discs),
    ("position", "Course holes, par, and fees (manager).", position),
    ("round-position", "Round card with aces and birdies (manager).", round_card),
    ("player-rounds", "Player rounds and best card (manager).", player),
    ("summary", "Disc golf summary (manager).", summary),
    ("course-add", "Register a course by size.", course_add),
    ("course-rest", "Rest a course for the season.", course_rest),
    ("course-reopen", "Reopen a rested course.", course_reopen),
    ("course-close", "Close a course for good.", course_close),
    ("hole-add", "Stand a hole at a stated distance.", hole_add),
    ("hole-sideline", "Sideline a hole.", hole_sideline),
    ("hole-return", "Return a hole to service.", hole_return),
    ("round-start", "Start a round on a full course.", round_start),
    ("score", "Score one hole of a round.", score),
    ("score-void", "Void a mistaken hole score.", score_void),
    ("round-complete", "Complete a fully scored round.", round_complete),
    ("round-abandon", "Abandon a round for a ladder refund.", round_abandon),
    ("disc-add", "Register a disc by flight numbers.", disc_add),
    ("disc-lost", "Mark a disc lost.", disc_lost),
    ("disc-found", "Return a lost disc to the bag.", disc_found),
    ("disc-retire", "Retire a disc for good.", disc_retire),
)
