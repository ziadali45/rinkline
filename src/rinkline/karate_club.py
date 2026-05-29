"""Karate club: kumite points, senshu, kata trimming, gradings.

Rules unique to this slice:
- Yuko, waza-ari, and ippon score one, two, and three; an
  eight-point lead ends a bout early, and senshu — the first
  unopposed score — decides a bout that finishes level.
- Kata is judged by five scores a side with the highest and
  lowest trimmed away, technical weighted seven parts to
  athletic three, exact in hundredths throughout.
- A grading climbs exactly one rung of the grade ladder, dan
  gradings cost more than kyu, and passing moves the register
  in the same transaction that records the grading.
- Karateka names, emails, and grades make the registers
  manager-only, while recording scores is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.karate_club_domain import (
    BOUT_SPEC,
    DOJO_SPEC,
    GRADES,
    GRADING_SPEC,
    KARATEKA_SPEC,
    KATA_SPEC,
    MEMBER_KINDS,
    SCORE_SPEC,
    SPECS,
    TECHNIQUES,
    bout_winner,
    cancellation_refund_cents,
    entry_fee_cents,
    grading_fee_cents,
    grading_wait_months,
    kata_band,
    kata_total_hundredths,
    lead_decides,
    next_grade,
    quote_karate,
    technique_points,
    trimmed_sum_hundredths,
)
from rinkline.karate_club_services import (
    add_dojo,
    add_karateka,
    bout_position,
    cancel_bout,
    dojo_position,
    finish_bout,
    grade_position,
    karate_summary,
    karateka_position,
    record_grading,
    record_kata,
    record_score,
    schedule_bout,
    start_bout,
    technique_position,
)

__all__ = [
    "BOUT_SPEC",
    "COMMANDS",
    "DOJO_SPEC",
    "GRADES",
    "GRADING_SPEC",
    "KARATEKA_SPEC",
    "KATA_SPEC",
    "MEMBER_KINDS",
    "SCORE_SPEC",
    "SPECS",
    "TECHNIQUES",
    "add_dojo",
    "add_karateka",
    "bout_position",
    "bout_winner",
    "cancel_bout",
    "cancellation_refund_cents",
    "dojo_position",
    "entry_fee_cents",
    "finish_bout",
    "grade_position",
    "grading_fee_cents",
    "grading_wait_months",
    "karate_summary",
    "karateka_position",
    "kata_band",
    "kata_total_hundredths",
    "lead_decides",
    "next_grade",
    "quote_karate",
    "record_grading",
    "record_kata",
    "record_score",
    "schedule_bout",
    "start_bout",
    "technique_points",
    "technique_position",
    "trimmed_sum_hundredths",
]

catalogue = commands.catalogue_of(techniques=TECHNIQUES, grades=GRADES)
list_dojos = commands.lister("kar_dojos", filters=("status",))
list_karateka = commands.lister("kar_karateka", filters=("grade", "status"))
list_bouts = commands.lister(
    "kar_bouts", order="starts_at", filters=("status",), int_filters=("dojo_id",)
)
list_scores = commands.lister(
    "kar_scores", order="scored_at", filters=("kind", "status"), int_filters=("bout_id",)
)
list_kata = commands.lister(
    "kar_kata", order="performed_at", filters=("status",), int_filters=("karateka_id",)
)
list_gradings = commands.lister(
    "kar_gradings", order="graded_at", filters=("status",), int_filters=("karateka_id",)
)
dojo_add = commands.delegate(add_dojo, "code", "name", "tatami_count:int")
dojo_sideline = commands.transitioner("kar_dojos", "out_of_service")
dojo_return = commands.transitioner("kar_dojos", "in_service")
dojo_retire = commands.transitioner("kar_dojos", "retired")
karateka_add = commands.delegate(add_karateka, "code", "name", "email", "grade")
karateka_suspend = commands.transitioner("kar_karateka", "suspended")
karateka_reinstate = commands.transitioner("kar_karateka", "active")
karateka_retire = commands.transitioner("kar_karateka", "retired")
bout_schedule = commands.delegate(
    schedule_bout, "dojo_id:int", "aka_id:int", "ao_id:int", "starts_at", "member_kind"
)
bout_start = commands.delegate(start_bout, "id:int")
score = commands.delegate(record_score, "bout_id:int", "karateka_id:int", "kind", "scored_at")
bout_finish = commands.delegate(finish_bout, "id:int")
bout_cancel = commands.delegate(cancel_bout, "id:int", "cancelled_at")
kata = commands.delegate(
    record_kata, "karateka_id:int", "technical_scores", "athletic_scores", "performed_at"
)
grading = commands.delegate(record_grading, "karateka_id:int", "passed:int", "graded_at")
position = commands.delegate(bout_position, "id:int")
karateka = commands.delegate(karateka_position, "id:int")
quote = commands.calculator(
    quote_karate, "member_kind", "grade", "technical_scores", "athletic_scores"
)
summary = commands.delegate(karate_summary, "window")
dojo_pos = commands.delegate(dojo_position, "id:int")
grade_pos = commands.delegate(grade_position, "grade")
technique_pos = commands.delegate(technique_position, "kind")

COMMANDS = commands.registry(
    "karate",
    ("catalogue", "Techniques and grades.", catalogue),
    ("quote", "Kata total, next grade, and fees.", quote),
    ("dojos", "Dojos by status (manager).", list_dojos),
    ("karateka", "Karateka with grades (manager).", list_karateka),
    ("bouts", "Bouts by status (manager).", list_bouts),
    ("scores", "Scoring techniques (manager).", list_scores),
    ("kata", "Kata performances (manager).", list_kata),
    ("gradings", "Gradings by outcome (manager).", list_gradings),
    ("position", "Bout points and senshu (manager).", position),
    ("karateka-position", "Karateka record and kata best (manager).", karateka),
    ("summary", "Karate club summary (manager).", summary),
    ("dojo-position", "Dojo bouts and points (manager).", dojo_pos),
    ("grade-position", "Grade holders and kata best (manager).", grade_pos),
    ("technique-position", "Technique scores and share (manager).", technique_pos),
    ("dojo-add", "Register a dojo by tatami count.", dojo_add),
    ("dojo-sideline", "Sideline a dojo.", dojo_sideline),
    ("dojo-return", "Return a dojo to service.", dojo_return),
    ("dojo-retire", "Retire a dojo for good.", dojo_retire),
    ("karateka-add", "Register a karateka at a grade.", karateka_add),
    ("karateka-suspend", "Suspend a karateka.", karateka_suspend),
    ("karateka-reinstate", "Reinstate a suspended karateka.", karateka_reinstate),
    ("karateka-retire", "Retire a karateka for good.", karateka_retire),
    ("bout-schedule", "Match aka against ao in a dojo.", bout_schedule),
    ("bout-start", "Start a scheduled bout.", bout_start),
    ("score", "Record a scoring technique.", score),
    ("bout-finish", "Call time and decide the bout.", bout_finish),
    ("bout-cancel", "Cancel a bout for a ladder refund.", bout_cancel),
    ("kata-record", "Record a kata performance.", kata),
    ("grading", "Grade a karateka one rung up.", grading),
)
