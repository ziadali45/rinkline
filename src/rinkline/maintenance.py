"""Maintenance: SLA tasks, parts, and preventive schedules.

Rules unique to this slice:
- Due dates come from the priority SLA, counted from the reported
  time: critical 4 hours, high 24, normal 72, low 168. The
  operator reports; the clock decides. An explicit due date may
  only make a critical task sooner, never later.
- Critical tasks (plant failure, unsafe ice) cannot be cancelled,
  only completed; cancelling anything else needs a manager.
  Completing a recurring task schedules the next occurrence from
  the completion date, in the same transaction.
- Escalation is a function of how far past due a task is at an
  explicit date: none, watch (past due), escalate (2x SLA over),
  page (4x SLA over or any critical task past due).
- Parts are costed rows against a task: quantity times unit cost
  in exact cents, ordered then fitted or returned. A part cannot
  be fitted to a cancelled task, and the parts total for a task
  is always the sum of its fitted and ordered rows, so job cost
  reconciles instead of being remembered.
- Preventive schedules are the planned counterpart to reactive
  tasks: a named job, an interval in days, and a next due date.
  Completing one at an explicit date records the work as a task
  and advances the schedule by exactly its interval in the same
  transaction, so the chain cannot drift or double-fire. Paused
  schedules drop out of the due list but keep their history.
- Part costs and supplier names are commercial terms: parts and
  summary reads need a manager, task work stays operator-visible.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.maintenance_services import (
    AREAS,
    PART_SPEC,
    PREVENTIVE_SPEC,
    PRIORITIES,
    SLA_HOURS,
    SPECS,
    TASK_SPEC,
    add_part,
    complete_preventive,
    due_for,
    escalation_level,
    fit_part,
    maintenance_summary,
    part_line_cents,
    preventive_due,
    task_parts_total_cents,
)
from rinkline.store import Record

__all__ = (
    "AREAS",
    "COMMANDS",
    "PART_SPEC",
    "PREVENTIVE_SPEC",
    "PRIORITIES",
    "SLA_HOURS",
    "SPECS",
    "TASK_SPEC",
    "add_part",
    "complete_preventive",
    "due_for",
    "escalation_level",
    "fit_part",
    "maintenance_summary",
    "part_line_cents",
    "preventive_due",
    "task_parts_total_cents",
)


# -- CLI layer -------------------------------------------------------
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
list_parts = commands.lister(
    "maintenance_parts", order="id", filters=("status",), int_filters=("task_id",)
)
add_preventive = commands.creator(
    "preventive_schedules",
    ("title", "area", "interval_days", "next_due_at", "estimated_minutes", "assigned_to"),
)
list_preventive = commands.lister(
    "preventive_schedules", order="next_due_at", filters=("area", "status")
)
pause_preventive = commands.transitioner("preventive_schedules", "paused")
resume_preventive = commands.transitioner("preventive_schedules", "active")
return_part = commands.transitioner("maintenance_parts", "returned")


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
            {"completed_at": completed_at, "actual_minutes": actual},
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
    done["parts_total_cents"] = task_parts_total_cents(ctx.store, int(task["id"]))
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


part_add = commands.delegate(
    add_part,
    "task_id:int",
    "part_name",
    "quantity:int",
    "unit_cost_cents:int",
    "supplier?",
)


part_fit = commands.delegate(fit_part, "id:int", "at")


preventive_due_cmd = commands.delegate(preventive_due, "at:date", "within_days:int=7")


preventive_complete = commands.delegate(
    complete_preventive,
    "id:int",
    "at:date",
    "actual_minutes:int",
)


summary = commands.delegate(maintenance_summary, "at:date")


COMMANDS = commands.registry(
    "maintenance",
    # due_at is SLA-derived; only a critical task may pull it sooner.
    ("add", "Report a task; SLA sets the due date.", add_task),
    ("list", "List tasks by due date.", list_tasks),
    ("assign", "Assign a task to a person.", assign_task),
    ("start", "Start work on a task.", start_task),
    ("complete", "Complete; recurrence reschedules.", complete_task),
    ("cancel", "Cancel a non-critical task (manager).", cancel_task),
    ("overdue", "Overdue tasks with escalation level.", overdue),
    ("part-add", "Order a costed part against a task.", part_add),
    ("parts", "Maintenance parts (manager).", list_parts),
    ("part-fit", "Fit an ordered part.", part_fit),
    ("part-return", "Return an ordered part.", return_part),
    ("preventive-add", "Add a preventive schedule (manager).", add_preventive),
    ("preventive", "Preventive schedules.", list_preventive),
    ("preventive-due", "Preventive work due soon.", preventive_due_cmd),
    ("preventive-complete", "Complete preventive work.", preventive_complete),
    ("preventive-pause", "Pause a preventive schedule (manager).", pause_preventive),
    ("preventive-resume", "Resume a preventive schedule (manager).", resume_preventive),
    ("summary", "Maintenance summary (manager).", summary),
)
