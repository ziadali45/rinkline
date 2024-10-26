"""Lift rescue drills: proving the release procedure in advance.

Split from ``lifts`` so the drill register (scenario, crew, and
timing against the same target as a real entrapment) is one
reviewable unit. A drill verdict is computed from its explicit
alarm and release instants, never typed, and a lift with no
drill inside the interval is listed against an explicit date.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

DRILL_INTERVAL_DAYS = 182
RELEASE_TARGET_MINUTES = 60
DRILL_SCENARIOS = ("power_loss", "door_fault", "overspeed", "communication", "other")


def release_minutes(alarm_at: str, released_at: str) -> int:
    """Whole minutes from alarm to release; negative is refused."""
    delta = parse_ts(released_at, "released_at") - parse_ts(alarm_at, "alarm_at")
    minutes = int(delta.total_seconds() // 60)
    if minutes < 0:
        raise ValidationError("released_at is before alarm_at")
    return minutes


def drill_due(drilled_at: str) -> str:
    """Next rescue drill due date, explicit arithmetic."""
    return format_ts(parse_ts(drilled_at, "drilled_at") + timedelta(days=DRILL_INTERVAL_DAYS))


def _validate_drill(_store: Store, values: Record) -> None:
    expected = release_minutes(str(values["alarm_at"]), str(values["released_at"]))
    if int(values["release_minutes"]) != expected:
        raise ValidationError(f"release_minutes must be the computed {expected}")
    verdict = "pass" if expected <= RELEASE_TARGET_MINUTES else "fail"
    if values["verdict"] != verdict:
        raise ValidationError(f"verdict must be the computed {verdict}")


DRILL_SPEC = spec(
    "lift_drills",
    lift_id=ref(),
    drilled_at=stamp(),
    scenario=text(choices=DRILL_SCENARIOS),
    alarm_at=stamp(),
    released_at=stamp(),
    crew=count(minimum=1, maximum=50),
    release_minutes=count(maximum=10_000, default=0),
    verdict=text(choices=("pass", "fail")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_drill,
)

SPECS = {DRILL_SPEC.table: DRILL_SPEC}


def record_drill(
    store: Store,
    lift_id: int,
    drilled_at: str,
    scenario: str,
    alarm_at: str,
    released_at: str,
    crew: int,
) -> Record:
    """Rescue drill timed against the real release target."""
    lift = store.get("lifts", lift_id)
    parse_ts(drilled_at, "drilled_at")
    minutes = release_minutes(alarm_at, released_at)
    entry = store.create(
        "lift_drills",
        {
            "lift_id": lift["id"],
            "drilled_at": drilled_at,
            "scenario": scenario,
            "alarm_at": alarm_at,
            "released_at": released_at,
            "crew": crew,
            "release_minutes": minutes,
            "verdict": "pass" if minutes <= RELEASE_TARGET_MINUTES else "fail",
        },
    )
    entry["next_drill_due_at"] = drill_due(drilled_at)
    return entry


def drill_overdue(store: Store, at: datetime) -> list[Record]:
    """Lifts with no rescue drill inside the interval at ``at``."""
    rows: list[Record] = []
    for lift in store.list("lifts", order="code"):
        if lift["status"] == "decommissioned":
            continue
        last = store.latest(
            "lift_drills",
            where={"lift_id": lift["id"], "status": "recorded"},
            order="drilled_at",
        )
        if last is None:
            rows.append({"code": lift["code"], "last_drilled_at": None, "days_overdue": None})
            continue
        due = drill_due(str(last["drilled_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": lift["code"],
                    "last_drilled_at": last["drilled_at"],
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


list_drills = commands.lister(
    "lift_drills", order="drilled_at", filters=("status", "verdict"), int_filters=("lift_id",)
)


@commands.options("lift_id", "drilled_at", "scenario", "alarm_at", "released_at", "crew")
def drill(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a rescue drill against the release target (manager)."""
    commands.require_date(args, "drilled_at")
    return record_drill(
        ctx.store,
        commands.require_int(args, "lift_id"),
        args["drilled_at"],
        commands.require(args, "scenario"),
        commands.require(args, "alarm_at"),
        commands.require(args, "released_at"),
        commands.require_int(args, "crew"),
    )


@commands.options("at")
def drills_overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Lifts past rescue drill interval (manager)."""
    return drill_overdue(ctx.store, commands.require_date(args, "at"))


COMMANDS = commands.registry(
    "lifts",
    ("drill", "Record a rescue drill (manager).", drill),
    ("drills", "List rescue drills (manager).", list_drills),
    ("drills-overdue", "Lifts past drill interval (manager).", drills_overdue),
)
