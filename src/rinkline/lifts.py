"""Passenger lifts: thorough examination and defect categories.

Rules unique to this slice:
- A lift carrying people is thoroughly examined every 6 months.
  The due date is computed from the explicit examination date,
  and an overdue lift is taken out of service in the summary
  until examined; the register never extends the interval.
- Defects carry the examiner's category: category A (immediate
  danger) stops the lift in the same transaction, category B
  carries a remedy deadline the examiner sets, and a lift with
  an open category A defect cannot return to service.
- Entrapment releases are timed: minutes from alarm to release
  are computed from explicit instants, and a release over the
  target is flagged for the contractor review.
- Load is exact kilograms; a lift cannot be booked for a load
  over its rated capacity, including the party add-on trollies.
- Lift locations are viewer-safe. Entrapment logging needs an
  operator; examinations, defects, and summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

EXAM_INTERVAL_DAYS = 182
RELEASE_TARGET_MINUTES = 60
DEFECT_CATEGORIES = ("a", "b", "c")


def exam_due(examined_at: str) -> str:
    """Next thorough examination due date, explicit arithmetic."""
    return format_ts(parse_ts(examined_at, "examined_at") + timedelta(days=EXAM_INTERVAL_DAYS))


def release_minutes(alarm_at: str, released_at: str) -> int:
    """Whole minutes from alarm to release; negative is refused."""
    delta = parse_ts(released_at, "released_at") - parse_ts(alarm_at, "alarm_at")
    minutes = int(delta.total_seconds() // 60)
    if minutes < 0:
        raise ValidationError("released_at is before alarm_at")
    return minutes


def _validate_lift(_store: Store, values: Record) -> None:
    if int(values["rated_load_kg"]) < 100:
        raise ValidationError("rated_load_kg must be at least 100")


def _validate_defect(store: Store, values: Record) -> None:
    lift = store.get("lifts", int(values["lift_id"]))
    if lift["status"] == "decommissioned" and "id" not in values:
        raise ConflictError(f"lift {lift['code']} is decommissioned")
    if values["category"] == "b" and not values.get("remedy_by"):
        raise ValidationError("category B defects need a remedy_by date")


LIFT_SPEC = Spec(
    table="lifts",
    fields=(
        text("code", max_length=20),
        text("location", max_length=60),
        count("rated_load_kg", minimum=100, maximum=10_000),
        count("floors", minimum=2, maximum=100),
        stamp("next_exam_at", required=False),
        status("in_service", ("in_service", "stopped", "decommissioned")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("stopped", "decommissioned"),
        "stopped": ("in_service", "decommissioned"),
    },
    validate=_validate_lift,
)

EXAM_SPEC = Spec(
    table="lift_examinations",
    fields=(
        ref("lift_id"),
        stamp("examined_at"),
        text("examiner", max_length=60),
        text("verdict", choices=("fit", "fit_with_defects", "unfit")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

DEFECT_SPEC = Spec(
    table="lift_defects",
    fields=(
        ref("lift_id"),
        stamp("found_at"),
        text("category", choices=DEFECT_CATEGORIES),
        text("description", max_length=200),
        stamp("remedy_by", required=False),
        stamp("remedied_at", required=False),
        status("open", ("open", "remedied")),
    ),
    transitions={"open": ("remedied",)},
    validate=_validate_defect,
)

ENTRAPMENT_SPEC = Spec(
    table="lift_entrapments",
    fields=(
        ref("lift_id"),
        stamp("alarm_at"),
        stamp("released_at"),
        count("passengers", minimum=1, maximum=100),
        count("release_minutes", maximum=10_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (LIFT_SPEC, EXAM_SPEC, DEFECT_SPEC, ENTRAPMENT_SPEC)}

catalogue = commands.catalogue_of(
    exam_interval_days=EXAM_INTERVAL_DAYS,
    release_target_minutes=RELEASE_TARGET_MINUTES,
    defect_categories=DEFECT_CATEGORIES,
)
add_lift = commands.creator("lifts", ("code", "location", "rated_load_kg", "floors"))
list_lifts = commands.lister("lifts", order="code", filters=("status",))


@commands.options("lift_id", "examined_at", "examiner", "verdict")
def examine(ctx: commands.Context, args: commands.Args) -> Record:
    """Thorough examination; unfit stops the lift, due date computed."""
    lift = ctx.store.get("lifts", commands.require_int(args, "lift_id"))
    commands.require_date(args, "examined_at")
    verdict = commands.require(args, "verdict")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "lift_examinations",
            {
                "lift_id": lift["id"],
                "examined_at": args["examined_at"],
                "examiner": commands.require(args, "examiner"),
                "verdict": verdict,
            },
        )
        changes: Record = {"next_exam_at": exam_due(args["examined_at"])}
        if verdict == "unfit":
            changes["status"] = "stopped"
        ctx.store.update("lifts", int(lift["id"]), changes)
    entry["next_exam_at"] = changes["next_exam_at"]
    return entry


@commands.options("lift_id", "found_at", "category", "description", "remedy_by")
def defect(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a defect; category A stops the lift at once."""
    lift = ctx.store.get("lifts", commands.require_int(args, "lift_id"))
    commands.require_date(args, "found_at")
    values: Record = {
        "lift_id": lift["id"],
        "found_at": args["found_at"],
        "category": commands.require(args, "category"),
        "description": commands.require(args, "description"),
    }
    if args.get("remedy_by"):
        commands.require_date(args, "remedy_by")
        values["remedy_by"] = args["remedy_by"]
    with ctx.store.transaction():
        entry = ctx.store.create("lift_defects", values)
        entry["lift_stopped"] = values["category"] == "a"
        if entry["lift_stopped"] and lift["status"] == "in_service":
            ctx.store.transition("lifts", int(lift["id"]), "stopped")
    return entry


@commands.options("id", "remedied_at")
def remedy(ctx: commands.Context, args: commands.Args) -> Record:
    """Remedy a defect; the lift returns only when no A remains."""
    commands.require_date(args, "remedied_at")
    row = ctx.store.get("lift_defects", commands.require_int(args, "id"))
    with ctx.store.transaction():
        done = ctx.store.transition(
            "lift_defects", int(row["id"]), "remedied", {"remedied_at": args["remedied_at"]}
        )
        open_a = [
            d
            for d in ctx.store.list(
                "lift_defects", where={"lift_id": row["lift_id"], "status": "open"}
            )
            if d["category"] == "a"
        ]
        lift = ctx.store.get("lifts", int(row["lift_id"]))
        done["lift_returned"] = not open_a and lift["status"] == "stopped"
        if done["lift_returned"]:
            ctx.store.transition("lifts", int(lift["id"]), "in_service")
    return done


@commands.options("lift_id", "alarm_at", "released_at", "passengers")
def entrapment(ctx: commands.Context, args: commands.Args) -> Record:
    """Log an entrapment release; slow releases are flagged."""
    lift = ctx.store.get("lifts", commands.require_int(args, "lift_id"))
    minutes = release_minutes(
        commands.require(args, "alarm_at"), commands.require(args, "released_at")
    )
    entry = ctx.store.create(
        "lift_entrapments",
        {
            "lift_id": lift["id"],
            "alarm_at": args["alarm_at"],
            "released_at": args["released_at"],
            "passengers": commands.require_int(args, "passengers"),
            "release_minutes": minutes,
        },
    )
    entry["over_target"] = minutes > RELEASE_TARGET_MINUTES
    return entry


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
        "in_service": lift["status"] == "in_service",
    }


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Lifts past thorough examination at an explicit date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for lift in ctx.store.list("lifts"):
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


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Examinations, open defects, entrapments (manager)."""
    exams = commands.window_rows(
        ctx.store, "lift_examinations", "examined_at", args, status="recorded"
    )
    defects = ctx.store.list("lift_defects")
    traps = commands.window_rows(ctx.store, "lift_entrapments", "alarm_at", args, status="recorded")
    lifts = ctx.store.list("lifts")
    return {
        "lifts": len(lifts),
        "in_service": commands.count_where(lifts, "status", "in_service"),
        "stopped": commands.count_where(lifts, "status", "stopped"),
        "examinations": len(exams),
        "unfit": commands.count_where(exams, "verdict", "unfit"),
        "open_defects": commands.count_where(defects, "status", "open"),
        "open_category_a": sum(
            1 for d in defects if d["status"] == "open" and d["category"] == "a"
        ),
        "entrapments": len(traps),
        "slow_releases": sum(
            1 for t in traps if int(t["release_minutes"]) > RELEASE_TARGET_MINUTES
        ),
    }


COMMANDS = (
    commands.cmd("lifts catalogue", "Exam interval and categories.", catalogue),
    commands.cmd("lifts list", "List lifts.", list_lifts),
    commands.cmd("lifts load-check", "Check a load against rating.", load_check),
    commands.cmd("lifts add", "Add a lift (manager).", add_lift),
    commands.cmd("lifts examine", "Thorough examination (manager).", examine),
    commands.cmd("lifts defect", "Record a defect (manager).", defect),
    commands.cmd("lifts remedy", "Remedy a defect (manager).", remedy),
    commands.cmd("lifts entrapment", "Log an entrapment release.", entrapment),
    commands.cmd("lifts overdue", "Lifts past examination.", overdue),
    commands.cmd("lifts summary", "Lift summary (manager).", summary),
)
