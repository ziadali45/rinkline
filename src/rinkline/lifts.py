"""Passenger lifts: thorough examination and defect categories.

Rules unique to this slice:
- A lift carrying people is thoroughly examined every 6 months.
  The due date is computed from the explicit examination date,
  and an overdue lift is listed until examined; the register
  never extends the interval on its own.
- Defects carry the examiner's category: category A (immediate
  danger) stops the lift in the same transaction, category B
  carries a remedy deadline the examiner sets, and a lift with
  an open category A defect cannot return to service. Remedying
  the last open A returns the lift in the same transaction.
- Entrapment releases are timed: minutes from alarm to release
  are computed from explicit instants, and a release over the
  target is flagged for the contractor review. A stored release
  figure that disagrees with its instants is refused.
- Rescue drills prove the release procedure before it is needed
  for real: each drill times alarm to release against the same
  target as a real entrapment, with the scenario and crew size
  recorded. A lift with no drill inside the interval is listed
  against an explicit date.
- Load is exact kilograms; a lift cannot be booked for a load
  over its rated capacity, including the party add-on trollies,
  and the headroom left is reported in exact kilograms.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Lift locations are viewer-safe. Entrapment logging needs an
  operator; examinations, defects, drills, and summary need a
  manager.
"""

from __future__ import annotations

from collections.abc import Callable

from rinkline import commands
from rinkline.lifts_drills import COMMANDS as DRILL_COMMANDS
from rinkline.lifts_drills import (
    DRILL_INTERVAL_DAYS,
    DRILL_SCENARIOS,
    RELEASE_TARGET_MINUTES,
    drill,
    drill_due,
    drill_overdue,
    drills_overdue,
    list_drills,
    record_drill,
    release_minutes,
)
from rinkline.lifts_services import (
    DEFECT_CATEGORIES,
    DEFECT_SPEC,
    ENTRAPMENT_SPEC,
    EXAM_INTERVAL_DAYS,
    EXAM_SPEC,
    EXAM_VERDICTS,
    LIFT_SPEC,
    SPECS,
    exam_due,
    examine_lift,
    lift_summary,
    load_headroom_kg,
    overdue_lifts,
    record_defect,
    record_entrapment,
    remedy_defect,
)
from rinkline.store import Record

__all__ = (
    "COMMANDS",
    "DEFECT_CATEGORIES",
    "DEFECT_SPEC",
    "ENTRAPMENT_SPEC",
    "EXAM_INTERVAL_DAYS",
    "EXAM_SPEC",
    "EXAM_VERDICTS",
    "LIFT_SPEC",
    "SPECS",
    "drill",
    "drill_due",
    "drill_overdue",
    "drills_overdue",
    "exam_due",
    "examine_lift",
    "lift_summary",
    "list_drills",
    "load_headroom_kg",
    "overdue_lifts",
    "record_defect",
    "record_drill",
    "record_entrapment",
    "release_minutes",
    "remedy_defect",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    exam_interval_days=EXAM_INTERVAL_DAYS,
    drill_interval_days=DRILL_INTERVAL_DAYS,
    release_target_minutes=RELEASE_TARGET_MINUTES,
    defect_categories=DEFECT_CATEGORIES,
    drill_scenarios=DRILL_SCENARIOS,
)
add_lift = commands.creator("lifts", ("code", "location", "rated_load_kg", "floors"))
list_lifts = commands.lister("lifts", order="code", filters=("status",))


examine: Callable[[commands.Context, commands.Args], Record] = commands.delegate(
    examine_lift,
    "lift_id:int",
    "examined_at:datestr",
    "examiner",
    "verdict",
)


defect = commands.delegate(
    record_defect,
    "lift_id:int",
    "found_at:datestr",
    "category",
    "description",
    "remedy_by:datestr?",
)


remedy = commands.delegate(remedy_defect, "id:int", "remedied_at:datestr")


entrapment = commands.delegate(
    record_entrapment,
    "lift_id:int",
    "alarm_at",
    "released_at",
    "passengers:int",
)


@commands.options("lift_id", "load_kg")
def load_check(ctx: commands.Context, args: commands.Args) -> Record:
    """Whether a load fits the lift's rated capacity, exact kg."""
    lift = ctx.store.get("lifts", commands.require_int(args, "lift_id"))
    load = commands.require_int(args, "load_kg")
    return {
        "code": lift["code"],
        "rated_load_kg": lift["rated_load_kg"],
        "load_kg": load,
        "fits": load <= int(lift["rated_load_kg"]),
        "headroom_kg": load_headroom_kg(int(lift["rated_load_kg"]), load),
        "in_service": lift["status"] == "in_service",
    }


overdue = commands.delegate(overdue_lifts, "at:date")


summary = commands.delegate(lift_summary, "window")


COMMANDS = (
    commands.registry(
        "lifts",
        ("catalogue", "Exam interval and categories.", catalogue),
        ("list", "List lifts.", list_lifts),
        ("load-check", "Check a load against rating.", load_check),
        ("add", "Add a lift (manager).", add_lift),
        ("examine", "Thorough examination (manager).", examine),
        ("defect", "Record a defect (manager).", defect),
        ("remedy", "Remedy a defect (manager).", remedy),
        ("entrapment", "Log an entrapment release.", entrapment),
        ("overdue", "Lifts past examination.", overdue),
        ("summary", "Lift summary (manager).", summary),
    )
    + DRILL_COMMANDS
)
