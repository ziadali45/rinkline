"""Judo club: ippon, waza-ari, shido, and golden score.

Rules unique to this slice:
- An ippon — thrown, held twenty seconds, or two waza-ari
  combined — ends the contest at once; three shido is
  hansoku-make and loses it at once, waza-ari lead or not.
- A score claimed from an osaekomi hold must be the score the
  hold earns: ten seconds for waza-ari, twenty for ippon.
- Judoka fight inside their weight class, ceiling inclusive,
  and level contests run into golden score where the first
  score or penalty decides.
- Judoka names, emails, and bodyweights make the registers
  manager-only, while recording scores is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.judo_club_domain import (
    CLASS_LABELS,
    CONTEST_SPEC,
    GRADES,
    JUDOKA_SPEC,
    MAT_SPEC,
    MEMBER_KINDS,
    SCORE_KINDS,
    SCORE_SPEC,
    SPECS,
    cancellation_refund_cents,
    contest_decided,
    contest_fee_cents,
    golden_score_winner,
    osaekomi_score,
    quote_judo,
    score_value,
    weight_class,
)
from rinkline.judo_club_services import (
    add_judoka,
    add_mat,
    finish_contest,
    judo_summary,
    judoka_position,
    mat_position,
    record_score,
    schedule_contest,
    start_contest,
)
from rinkline.judo_club_services import cancel_judo_contest as cancel_contest

__all__ = [
    "CLASS_LABELS",
    "COMMANDS",
    "CONTEST_SPEC",
    "GRADES",
    "JUDOKA_SPEC",
    "MAT_SPEC",
    "MEMBER_KINDS",
    "SCORE_KINDS",
    "SCORE_SPEC",
    "SPECS",
    "add_judoka",
    "add_mat",
    "cancel_contest",
    "cancellation_refund_cents",
    "contest_decided",
    "contest_fee_cents",
    "finish_contest",
    "golden_score_winner",
    "judo_summary",
    "judoka_position",
    "mat_position",
    "osaekomi_score",
    "quote_judo",
    "record_score",
    "schedule_contest",
    "score_value",
    "start_contest",
    "weight_class",
]

catalogue = commands.catalogue_of(grades=GRADES, classes=CLASS_LABELS, scores=SCORE_KINDS)
list_mats = commands.lister("judo_mats", filters=("status",))
list_judoka = commands.lister("judo_judoka", filters=("weight_class", "grade", "status"))
list_contests = commands.lister(
    "judo_contests", order="starts_at", filters=("status",), int_filters=("mat_id",)
)
list_scores = commands.lister(
    "judo_scores",
    order="scored_at",
    filters=("kind", "status"),
    int_filters=("contest_id", "judoka_id"),
)
mat_add = commands.delegate(add_mat, "code", "name", "tatami_count:int")
mat_sideline = commands.transitioner("judo_mats", "out_of_service")
mat_return = commands.transitioner("judo_mats", "in_service")
mat_retire = commands.transitioner("judo_mats", "retired")
judoka_add = commands.delegate(add_judoka, "code", "name", "email", "bodyweight_grams:int", "grade")
judoka_suspend = commands.transitioner("judo_judoka", "suspended")
judoka_reinstate = commands.transitioner("judo_judoka", "active")
judoka_retire = commands.transitioner("judo_judoka", "retired")
contest_schedule = commands.delegate(
    schedule_contest,
    "mat_id:int",
    "judoka_one_id:int",
    "judoka_two_id:int",
    "member_kind",
    "starts_at",
)
contest_start = commands.delegate(start_contest, "id:int")
score = commands.delegate(
    record_score,
    "contest_id:int",
    "judoka_id:int",
    "kind",
    "technique",
    "hold_seconds:int",
    "at_seconds:int",
    "scored_at",
)
contest_finish = commands.delegate(finish_contest, "id:int", "seconds_fought:int")
contest_cancel = commands.delegate(cancel_contest, "id:int", "cancelled_at")
position = commands.delegate(mat_position, "id:int")
judoka = commands.delegate(judoka_position, "id:int")
quote = commands.calculator(quote_judo, "bodyweight_grams:int", "member_kind", "hold_seconds:int")
summary = commands.delegate(judo_summary, "window")

COMMANDS = commands.registry(
    "judo",
    ("catalogue", "Grades, weight classes, and score kinds.", catalogue),
    ("quote", "Class, contest fee, and hold score.", quote),
    ("mats", "Mats and tatami counts (manager).", list_mats),
    ("judoka", "Judoka with bodyweights (manager).", list_judoka),
    ("contests", "Contests by status (manager).", list_contests),
    ("scores", "Scores and penalties (manager).", list_scores),
    ("position", "Mat contests, scores, fees (manager).", position),
    ("judoka-position", "Judoka wins and scores (manager).", judoka),
    ("summary", "Judo club summary (manager).", summary),
    ("mat-add", "Register a contest mat.", mat_add),
    ("mat-sideline", "Sideline a mat.", mat_sideline),
    ("mat-return", "Return a mat to service.", mat_return),
    ("mat-retire", "Retire a mat for good.", mat_retire),
    ("judoka-add", "Register a judoka by bodyweight and grade.", judoka_add),
    ("judoka-suspend", "Suspend a judoka.", judoka_suspend),
    ("judoka-reinstate", "Reinstate a suspended judoka.", judoka_reinstate),
    ("judoka-retire", "Retire a judoka for good.", judoka_retire),
    ("contest-schedule", "Schedule a contest inside one class.", contest_schedule),
    ("contest-start", "Start a scheduled contest.", contest_start),
    ("score", "Record an ippon, waza-ari, or shido.", score),
    ("contest-finish", "Close a contest at full time or golden score.", contest_finish),
    ("contest-cancel", "Cancel a contest for a ladder refund.", contest_cancel),
)
