"""Boxing club: weight classes, ten-point must, medical gates.

Rules unique to this slice:
- Corners must share a ceiling-inclusive weight class, and both
  need a cleared medical whose suspension has run out by the
  stated first bell before a bout can be matched at all.
- Rounds are scored ten-point must: the winner takes ten, the
  loser nine less one per knockdown scored against them, and an
  even 10-10 round only stands with nobody down.
- The final scheduled round decides on the summed cards, a
  level card is a draw with no winner, and a stoppage names one
  of the two corners or it is refused.
- Boxer names, emails, bodyweights, and medicals make the
  registers manager-only, while scoring rounds is operator work
  and the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.boxing_club_domain import (
    BOUT_ROUNDS,
    BOUT_SPEC,
    BOXER_SPEC,
    CLASS_LABELS,
    GLOVE_SPEC,
    MEDICAL_SPEC,
    MEMBER_KINDS,
    RING_SPEC,
    ROUND_SPEC,
    SPECS,
    cancellation_refund_cents,
    decision_winner,
    entry_fee_cents,
    glove_ounces,
    quote_boxing,
    round_points_valid,
    rounds_won,
    title_eligible,
    weight_class,
)
from rinkline.boxing_club_services import (
    add_boxer,
    add_gloves,
    add_ring,
    bout_position,
    boxer_position,
    boxing_summary,
    cancel_bout,
    class_position,
    medical_position,
    record_medical,
    ring_position,
    schedule_bout,
    score_round,
    start_bout,
    stop_bout,
)

__all__ = [
    "BOUT_ROUNDS",
    "BOUT_SPEC",
    "BOXER_SPEC",
    "CLASS_LABELS",
    "COMMANDS",
    "GLOVE_SPEC",
    "MEDICAL_SPEC",
    "MEMBER_KINDS",
    "RING_SPEC",
    "ROUND_SPEC",
    "SPECS",
    "add_boxer",
    "add_gloves",
    "add_ring",
    "bout_position",
    "boxer_position",
    "boxing_summary",
    "cancel_bout",
    "cancellation_refund_cents",
    "class_position",
    "decision_winner",
    "entry_fee_cents",
    "glove_ounces",
    "medical_position",
    "quote_boxing",
    "record_medical",
    "ring_position",
    "round_points_valid",
    "rounds_won",
    "schedule_bout",
    "score_round",
    "start_bout",
    "stop_bout",
    "title_eligible",
    "weight_class",
]

catalogue = commands.catalogue_of(classes=CLASS_LABELS, rounds=BOUT_ROUNDS)
list_rings = commands.lister("box_rings", filters=("status",))
list_boxers = commands.lister("box_boxers", filters=("weight_class", "status"))
list_gloves = commands.lister("box_gloves", filters=("status",), int_filters=("weight_ounces",))
list_medicals = commands.lister(
    "box_medicals", order="checked_at", filters=("status",), int_filters=("boxer_id",)
)
list_bouts = commands.lister(
    "box_bouts", order="starts_at", filters=("status", "method"), int_filters=("ring_id",)
)
list_rounds = commands.lister(
    "box_rounds", order="scored_at", filters=("status",), int_filters=("bout_id",)
)
ring_add = commands.delegate(add_ring, "code", "name", "canvas_cm:int")
ring_sideline = commands.transitioner("box_rings", "out_of_service")
ring_return = commands.transitioner("box_rings", "in_service")
ring_retire = commands.transitioner("box_rings", "retired")
boxer_add = commands.delegate(add_boxer, "code", "name", "email", "bodyweight_grams:int")
boxer_suspend = commands.transitioner("box_boxers", "suspended")
boxer_reinstate = commands.transitioner("box_boxers", "active")
boxer_retire = commands.transitioner("box_boxers", "retired")
gloves_add = commands.delegate(add_gloves, "code", "weight_ounces:int")
gloves_sideline = commands.transitioner("box_gloves", "out_of_service")
gloves_return = commands.transitioner("box_gloves", "in_service")
gloves_retire = commands.transitioner("box_gloves", "retired")
medical = commands.delegate(
    record_medical, "boxer_id:int", "checked_at", "cleared:int", "suspension_days:int"
)
bout_schedule = commands.delegate(
    schedule_bout,
    "ring_id:int",
    "red_id:int",
    "blue_id:int",
    "rounds_scheduled:int",
    "starts_at",
    "member_kind",
)
bout_start = commands.delegate(start_bout, "id:int")
round_score = commands.delegate(
    score_round,
    "bout_id:int",
    "red_points:int",
    "blue_points:int",
    "red_knockdowns:int",
    "blue_knockdowns:int",
    "scored_at",
)
bout_stop = commands.delegate(stop_bout, "id:int", "winner_id:int", "method")
bout_cancel = commands.delegate(cancel_bout, "id:int", "cancelled_at")
position = commands.delegate(bout_position, "id:int")
boxer = commands.delegate(boxer_position, "id:int")
quote = commands.calculator(
    quote_boxing, "bodyweight_grams:int", "member_kind", "rounds_scheduled:int"
)
summary = commands.delegate(boxing_summary, "window")
class_pos = commands.delegate(class_position, "weight_class")
ring_pos = commands.delegate(ring_position, "id:int")
medical_pos = commands.delegate(medical_position, "id:int")

COMMANDS = commands.registry(
    "boxing",
    ("catalogue", "Weight classes and bout lengths.", catalogue),
    ("quote", "Class, glove weight, and bout fee.", quote),
    ("rings", "Rings by status (manager).", list_rings),
    ("boxers", "Boxers with bodyweights (manager).", list_boxers),
    ("gloves", "Gloves by weight (manager).", list_gloves),
    ("medicals", "Medicals and suspensions (manager).", list_medicals),
    ("bouts", "Bouts by status and method (manager).", list_bouts),
    ("rounds", "Scored rounds (manager).", list_rounds),
    ("position", "Bout card and leader (manager).", position),
    ("boxer-position", "Boxer record and medicals (manager).", boxer),
    ("summary", "Boxing club summary (manager).", summary),
    ("class-position", "Weight class record (manager).", class_pos),
    ("ring-position", "Ring bouts and rounds (manager).", ring_pos),
    ("medical-position", "Latest medical and suspension (manager).", medical_pos),
    ("ring-add", "Register a ring by canvas size.", ring_add),
    ("ring-sideline", "Sideline a ring.", ring_sideline),
    ("ring-return", "Return a ring to service.", ring_return),
    ("ring-retire", "Retire a ring for good.", ring_retire),
    ("boxer-add", "Register a boxer by bodyweight.", boxer_add),
    ("boxer-suspend", "Suspend a boxer.", boxer_suspend),
    ("boxer-reinstate", "Reinstate a suspended boxer.", boxer_reinstate),
    ("boxer-retire", "Retire a boxer for good.", boxer_retire),
    ("gloves-add", "Register gloves at a recognised weight.", gloves_add),
    ("gloves-sideline", "Sideline a pair of gloves.", gloves_sideline),
    ("gloves-return", "Return gloves to service.", gloves_return),
    ("gloves-retire", "Retire gloves for good.", gloves_retire),
    ("medical", "Record a medical and any suspension.", medical),
    ("bout-schedule", "Match two cleared boxers of one class.", bout_schedule),
    ("bout-start", "Start a scheduled bout.", bout_start),
    ("round", "Score one round, ten-point must.", round_score),
    ("bout-stop", "Stop a bout early and name the winner.", bout_stop),
    ("bout-cancel", "Cancel a bout for a ladder refund.", bout_cancel),
)
