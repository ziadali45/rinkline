"""Maintenance tasks: priorities, SLA due dates, recurrence.

Rules unique to this slice:
- Due dates come from the priority SLA, counted from the reported
  time: critical 4 hours, high 24, normal 72, low 168. The operator
  reports; the clock decides. An explicit due date may only make a
  critical task sooner, never later.
- Critical tasks (plant failure, unsafe ice) cannot be cancelled,
  only completed; cancelling anything else needs a manager.
- Completing a recurring task schedules the next occurrence from the
  completion date, in the same transaction, so the chain never breaks
  because someone forgot to re-enter it.
- Escalation is a function of how far past due a task is at an
  explicit date: none, watch (past due), escalate (2x SLA over),
  page (4x SLA over or any critical task past due).
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, stamp, status, text

AREAS = ("plant", "ice", "building", "electrical", "plumbing")
SLA_HOURS = {"critical": 4, "high": 24, "normal": 72, "low": 168}
PRIORITIES = tuple(SLA_HOURS)


def due_for(priority: str, reported_at: str) -> str:
    try:
        hours = SLA_HOURS[priority]
    except KeyError:
        raise ValidationError(f"unknown priority {priority!r}") from None
    return format_ts(parse_ts(reported_at, "reported_at") + timedelta(hours=hours))


def escalation_level(task: Record, at: str) -> str:
    if task["status"] in ("done", "cancelled"):
        return "none"
    moment = parse_ts(at, "at")
    due = parse_ts(str(task["due_at"]))
    if moment <= due:
        return "none"
    if task["priority"] == "critical":
        return "page"
    overdue_hours = (moment - due).total_seconds() / 3600
    sla = SLA_HOURS[str(task["priority"])]
    if overdue_hours >= 4 * sla:
        return "page"
    if overdue_hours >= 2 * sla:
        return "escalate"
    return "watch"


def _validate_task(_store: Store, values: Record) -> None:
    sla_due = due_for(str(values["priority"]), str(values["reported_at"]))
    if not values.get("due_at"):
        values["due_at"] = sla_due
    elif values["priority"] == "critical" and str(values["due_at"]) > sla_due:
        raise ValidationError(f"critical tasks are due within 4 hours ({sla_due})")
    if int(values["estimated_minutes"]) < 5:
        raise ValidationError("estimated_minutes must be at least 5")


TASK_SPEC = Spec(
    table="maintenance_tasks",
    fields=(
        text("title", 160),
        text("area", choices=AREAS),
        text("priority", choices=PRIORITIES, default="normal"),
        stamp("reported_at"),
        stamp("due_at", required=False),
        count("estimated_minutes", minimum=1, maximum=10_000),
        text("assigned_to", required=False),
        status("open", ("open", "in_progress", "done", "cancelled")),
        stamp("completed_at", required=False),
        count("actual_minutes", minimum=1, maximum=10_000, required=False),
        count("recurrence_days", maximum=365, default=0),
    ),
    transitions={
        "open": ("in_progress", "done", "cancelled"),
        "in_progress": ("done", "cancelled"),
    },
    before_create=_validate_task,
)

SPECS = {TASK_SPEC.table: TASK_SPEC}

add_task = commands.creator(
    "maintenance_tasks",
    (
        "title",
        "area",
        "priority",
        "reported_at",
        "due_at",
        "estimated_minutes",
        "assigned_to",
        "recurrence_days",
    ),
)
list_tasks = commands.lister(
    "maintenance_tasks", order="due_at", filters=("area", "priority", "status")
)
start_task = commands.transitioner("maintenance_tasks", "in_progress")


@commands.options("id", "assigned_to")
def assign_task(ctx: commands.Context, args: commands.Args) -> Record:
    task = ctx.store.get("maintenance_tasks", commands.require_int(args, "id"))
    commands.guard_status(task, ("open", "in_progress"), "task #{id} is {status}")
    return ctx.store.update(
        "maintenance_tasks", int(task["id"]), {"assigned_to": args.get("assigned_to", "")}
    )


@commands.options("id", "completed_at", "actual_minutes")
def complete_task(ctx: commands.Context, args: commands.Args) -> Record:
    task = ctx.store.get("maintenance_tasks", commands.require_int(args, "id"))
    completed_at = args.get("completed_at", "")
    if parse_ts(completed_at, "completed_at") < parse_ts(str(task["reported_at"])):
        raise ValidationError("completed_at is before reported_at")
    actual = commands.require_int(args, "actual_minutes")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "maintenance_tasks",
            int(task["id"]),
            "done",
            {
                "completed_at": completed_at,
                "actual_minutes": actual,
            },
        )
        recurrence = int(task["recurrence_days"])
        if recurrence > 0:
            next_reported = parse_ts(completed_at) + timedelta(days=recurrence)
            follow_up = ctx.store.create(
                "maintenance_tasks",
                {
                    "title": task["title"],
                    "area": task["area"],
                    "priority": task["priority"],
                    "reported_at": format_ts(next_reported),
                    "estimated_minutes": task["estimated_minutes"],
                    "assigned_to": task["assigned_to"],
                    "recurrence_days": recurrence,
                },
            )
            done["next_task_id"] = follow_up["id"]
            done["next_due_at"] = follow_up["due_at"]
    done["variance_minutes"] = actual - int(task["estimated_minutes"])
    return done


@commands.options("id")
def cancel_task(ctx: commands.Context, args: commands.Args) -> Record:
    task = ctx.store.get("maintenance_tasks", commands.require_int(args, "id"))
    if task["priority"] == "critical":
        raise ConflictError("critical tasks cannot be cancelled, only completed")
    return ctx.store.transition("maintenance_tasks", int(task["id"]), "cancelled")


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at = args.get("at", "")
    parse_ts(at, "at")  # validate before scanning
    rows = []
    for task in ctx.store.list("maintenance_tasks", order="due_at"):
        level = escalation_level(task, at)
        if level != "none":
            task["escalation"] = level
            rows.append(task)
    rows.sort(
        key=lambda row: (
            {"page": 0, "escalate": 1, "watch": 2}[str(row["escalation"])],
            str(row["due_at"]),
        )
    )
    return rows


COMMANDS = (
    # due_at is SLA-derived; only a critical task may pull it sooner.
    commands.cmd("maintenance add", "Report a task; SLA sets the due date.", add_task),
    commands.cmd("maintenance list", "List tasks by due date.", list_tasks),
    commands.cmd("maintenance assign", "Assign a task to a person.", assign_task),
    commands.cmd("maintenance start", "Start work on a task.", start_task),
    commands.cmd("maintenance complete", "Complete; recurrence reschedules.", complete_task),
    commands.cmd("maintenance cancel", "Cancel a non-critical task.", cancel_task),
    commands.cmd("maintenance overdue", "Overdue tasks with escalation level.", overdue),
)
