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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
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
from rinkline.lifts_drills import SPECS as DRILL_SPECS
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

__all__ = [
    "COMMANDS",
    "SPECS",
    "drill",
    "drill_due",
    "drill_overdue",
    "drills_overdue",
    "list_drills",
    "record_drill",
    "release_minutes",
]

EXAM_INTERVAL_DAYS = 182
DEFECT_CATEGORIES = ("a", "b", "c")
EXAM_VERDICTS = ("fit", "fit_with_defects", "unfit")


def exam_due(examined_at: str) -> str:
    """Next thorough examination due date, explicit arithmetic."""
    return format_ts(parse_ts(examined_at, "examined_at") + timedelta(days=EXAM_INTERVAL_DAYS))


def load_headroom_kg(rated_load_kg: int, load_kg: int) -> int:
    """Exact kilograms of headroom; negative means overloaded."""
    if load_kg < 0:
        raise ValidationError("load_kg must not be negative")
    return rated_load_kg - load_kg


def _validate_lift(_store: Store, values: Record) -> None:
    if int(values["rated_load_kg"]) < 100:
        raise ValidationError("rated_load_kg must be at least 100")


def _validate_defect(store: Store, values: Record) -> None:
    lift = store.get("lifts", int(values["lift_id"]))
    if lift["status"] == "decommissioned" and "id" not in values:
        raise ConflictError(f"lift {lift['code']} is decommissioned")
    if values["category"] == "b" and not values.get("remedy_by"):
        raise ValidationError("category B defects need a remedy_by date")
    if values.get("remedied_at") and parse_ts(str(values["remedied_at"])) < parse_ts(
        str(values["found_at"])
    ):
        raise ValidationError("remedied_at cannot pass before found_at")


def _validate_entrapment(_store: Store, values: Record) -> None:
    expected = release_minutes(str(values["alarm_at"]), str(values["released_at"]))
    if int(values["release_minutes"]) != expected:
        raise ValidationError(f"release_minutes must be the computed {expected}")


LIFT_SPEC = spec(
    "lifts",
    code=text(max_length=20),
    location=text(max_length=60),
    rated_load_kg=count(minimum=100, maximum=10_000),
    floors=count(minimum=2, maximum=100),
    next_exam_at=stamp(required=False),
    status=status("in_service", ("in_service", "stopped", "decommissioned")),
    unique=("code",),
    transitions={
        "in_service": ("stopped", "decommissioned"),
        "stopped": ("in_service", "decommissioned"),
    },
    validate=_validate_lift,
)

EXAM_SPEC = spec(
    "lift_examinations",
    lift_id=ref(),
    examined_at=stamp(),
    examiner=text(max_length=60),
    verdict=text(choices=EXAM_VERDICTS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DEFECT_SPEC = spec(
    "lift_defects",
    lift_id=ref(),
    found_at=stamp(),
    category=text(choices=DEFECT_CATEGORIES),
    description=text(max_length=200),
    remedy_by=stamp(required=False),
    remedied_at=stamp(required=False),
    status=status("open", ("open", "remedied")),
    transitions={"open": ("remedied",)},
    validate=_validate_defect,
)

ENTRAPMENT_SPEC = spec(
    "lift_entrapments",
    lift_id=ref(),
    alarm_at=stamp(),
    released_at=stamp(),
    passengers=count(minimum=1, maximum=100),
    release_minutes=count(maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_entrapment,
)

SPECS = {s.table: s for s in (LIFT_SPEC, EXAM_SPEC, DEFECT_SPEC, ENTRAPMENT_SPEC)} | DRILL_SPECS


# -- service layer ---------------------------------------------------
def examine_lift(
    store: Store, lift_id: int, examined_at: str, examiner: str, verdict: str
) -> Record:
    """Thorough examination; unfit stops the lift, due computed."""
    lift = store.get("lifts", lift_id)
    parse_ts(examined_at, "examined_at")
    with store.transaction():
        entry = store.create(
            "lift_examinations",
            {
                "lift_id": lift["id"],
                "examined_at": examined_at,
                "examiner": examiner,
                "verdict": verdict,
            },
        )
        changes: Record = {"next_exam_at": exam_due(examined_at)}
        if verdict == "unfit":
            changes["status"] = "stopped"
        store.update("lifts", int(lift["id"]), changes)
    entry["next_exam_at"] = changes["next_exam_at"]
    return entry


def record_defect(
    store: Store,
    lift_id: int,
    found_at: str,
    category: str,
    description: str,
    remedy_by: str | None = None,
) -> Record:
    """Record a defect; category A stops the lift at once."""
    lift = store.get("lifts", lift_id)
    parse_ts(found_at, "found_at")
    values: Record = {
        "lift_id": lift["id"],
        "found_at": found_at,
        "category": category,
        "description": description,
    }
    if remedy_by:
        parse_ts(remedy_by, "remedy_by")
        values["remedy_by"] = remedy_by
    with store.transaction():
        entry = store.create("lift_defects", values)
        entry["lift_stopped"] = category == "a"
        if entry["lift_stopped"] and lift["status"] == "in_service":
            store.transition("lifts", int(lift["id"]), "stopped")
    return entry


def remedy_defect(store: Store, defect_id: int, remedied_at: str) -> Record:
    """Remedy a defect; lift returns only when no A remains open."""
    parse_ts(remedied_at, "remedied_at")
    row = store.get("lift_defects", defect_id)
    with store.transaction():
        done = store.transition("lift_defects", defect_id, "remedied", {"remedied_at": remedied_at})
        open_a = [
            d
            for d in store.list("lift_defects", where={"lift_id": row["lift_id"], "status": "open"})
            if d["category"] == "a"
        ]
        lift = store.get("lifts", int(row["lift_id"]))
        done["lift_returned"] = not open_a and lift["status"] == "stopped"
        if done["lift_returned"]:
            store.transition("lifts", int(lift["id"]), "in_service")
    return done


def record_entrapment(
    store: Store, lift_id: int, alarm_at: str, released_at: str, passengers: int
) -> Record:
    """Log an entrapment release; slow releases are flagged."""
    lift = store.get("lifts", lift_id)
    minutes = release_minutes(alarm_at, released_at)
    entry = store.create(
        "lift_entrapments",
        {
            "lift_id": lift["id"],
            "alarm_at": alarm_at,
            "released_at": released_at,
            "passengers": passengers,
            "release_minutes": minutes,
        },
    )
    entry["over_target"] = minutes > RELEASE_TARGET_MINUTES
    return entry


def overdue_lifts(store: Store, at: datetime) -> list[Record]:
    """Lifts past thorough examination at an explicit date."""
    rows: list[Record] = []
    for lift in store.list("lifts", order="code"):
        if lift["status"] == "decommissioned":
            continue
        due = lift.get("next_exam_at")
        if due and parse_ts(str(due)) < at:
            rows.append(
                {
                    "code": lift["code"],
                    "location": lift["location"],
                    "next_exam_at": due,
                    "days_overdue": (at - parse_ts(str(due))).days,
                }
            )
    return rows


def lift_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Examinations, open defects, entrapments, and drills."""
    exams = store.list_between(
        "lift_examinations",
        "examined_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    traps = store.list_between(
        "lift_entrapments",
        "alarm_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    drills = store.list_between(
        "lift_drills",
        "drilled_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    defects = store.list("lift_defects")
    lifts = store.list("lifts")
    return {
        "lifts": len(lifts),
        "by_status": commands.counts_by(
            lifts, "status", ("in_service", "stopped", "decommissioned")
        ),
        "in_service": commands.count_where(lifts, "status", "in_service"),
        "stopped": commands.count_where(lifts, "status", "stopped"),
        "examinations": len(exams),
        "examinations_by_verdict": commands.counts_by(exams, "verdict", EXAM_VERDICTS),
        "unfit": commands.count_where(exams, "verdict", "unfit"),
        "open_defects": commands.count_where(defects, "status", "open"),
        "open_by_category": commands.counts_by(
            [d for d in defects if d["status"] == "open"], "category", DEFECT_CATEGORIES
        ),
        "open_category_a": sum(
            1 for d in defects if d["status"] == "open" and d["category"] == "a"
        ),
        "entrapments": len(traps),
        "slow_releases": sum(
            1 for t in traps if int(t["release_minutes"]) > RELEASE_TARGET_MINUTES
        ),
        "drills": len(drills),
        "drills_failed": commands.count_where(drills, "verdict", "fail"),
    }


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


@commands.options("lift_id", "examined_at", "examiner", "verdict")
def examine(ctx: commands.Context, args: commands.Args) -> Record:
    """Thorough examination; unfit stops the lift, due computed."""
    commands.require_date(args, "examined_at")
    return examine_lift(
        ctx.store,
        commands.require_int(args, "lift_id"),
        args["examined_at"],
        commands.require(args, "examiner"),
        commands.require(args, "verdict"),
    )


@commands.options("lift_id", "found_at", "category", "description", "remedy_by")
def defect(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a defect; category A stops the lift at once."""
    commands.require_date(args, "found_at")
    if args.get("remedy_by"):
        commands.require_date(args, "remedy_by")
    return record_defect(
        ctx.store,
        commands.require_int(args, "lift_id"),
        args["found_at"],
        commands.require(args, "category"),
        commands.require(args, "description"),
        args.get("remedy_by") or None,
    )


@commands.options("id", "remedied_at")
def remedy(ctx: commands.Context, args: commands.Args) -> Record:
    """Remedy a defect; the lift returns only when no A remains."""
    commands.require_date(args, "remedied_at")
    return remedy_defect(ctx.store, commands.require_int(args, "id"), args["remedied_at"])


@commands.options("lift_id", "alarm_at", "released_at", "passengers")
def entrapment(ctx: commands.Context, args: commands.Args) -> Record:
    """Log an entrapment release; slow releases are flagged."""
    return record_entrapment(
        ctx.store,
        commands.require_int(args, "lift_id"),
        commands.require(args, "alarm_at"),
        commands.require(args, "released_at"),
        commands.require_int(args, "passengers"),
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


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Lifts past thorough examination at an explicit date."""
    return overdue_lifts(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Examinations, open defects, entrapments (manager)."""
    start, end = commands.date_window(args)
    return lift_summary(ctx.store, start, end)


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
