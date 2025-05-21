"""Service layer for maintenance: specs, pure rules, and domain logic.

Split from ``maintenance`` so the declarative and transactional
half reads separately from the CLI wiring; ``maintenance``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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


def part_line_cents(quantity: int, unit_cost_cents: int) -> int:
    """Exact line cost for a parts row, integer cents."""
    if quantity < 1:
        raise ValidationError("quantity must be at least 1")
    if unit_cost_cents < 0:
        raise ValidationError("unit_cost_cents must not be negative")
    return quantity * unit_cost_cents


def _validate_task(_store: Store, values: Record) -> None:
    sla_due = due_for(str(values["priority"]), str(values["reported_at"]))
    if not values.get("due_at"):
        values["due_at"] = sla_due
    elif values["priority"] == "critical" and str(values["due_at"]) > sla_due:
        raise ValidationError(f"critical tasks are due within 4 hours ({sla_due})")
    if int(values["estimated_minutes"]) < 5:
        raise ValidationError("estimated_minutes must be at least 5")


def _validate_part(store: Store, values: Record) -> None:
    task = store.get("maintenance_tasks", int(values["task_id"]))
    if creating(values) and task["status"] == "cancelled":
        raise ConflictError(f"task #{task['id']} is cancelled; parts belong on live work")
    part_line_cents(int(values["quantity"]), int(values["unit_cost_cents"]))


def _validate_preventive(_store: Store, values: Record) -> None:
    if not 1 <= int(values["interval_days"]) <= 365:
        raise ValidationError("interval_days must be 1-365")
    if int(values["estimated_minutes"]) < 5:
        raise ValidationError("estimated_minutes must be at least 5")


TASK_SPEC = spec(
    "maintenance_tasks",
    title=text(max_length=160),
    area=text(choices=AREAS),
    priority=text(choices=PRIORITIES, default="normal"),
    reported_at=stamp(),
    due_at=stamp(required=False),
    estimated_minutes=count(minimum=1, maximum=10_000),
    assigned_to=text(required=False),
    status=status("open", ("open", "in_progress", "done", "cancelled")),
    completed_at=stamp(required=False),
    actual_minutes=count(minimum=1, maximum=10_000, required=False),
    recurrence_days=count(maximum=365, default=0),
    transitions={
        "open": ("in_progress", "done", "cancelled"),
        "in_progress": ("done", "cancelled"),
    },
    before_create=_validate_task,
)

PART_SPEC = spec(
    "maintenance_parts",
    task_id=ref(),
    part_name=text(max_length=120),
    quantity=count(minimum=1, maximum=10_000),
    unit_cost_cents=money(),
    supplier=text(required=False),
    fitted_at=stamp(required=False),
    status=status("ordered", ("ordered", "fitted", "returned", "cancelled")),
    transitions={"ordered": ("fitted", "returned", "cancelled")},
    validate=_validate_part,
)

PREVENTIVE_SPEC = spec(
    "preventive_schedules",
    title=text(max_length=160),
    area=text(choices=AREAS),
    interval_days=count(minimum=1, maximum=365),
    next_due_at=stamp(),
    last_done_at=stamp(required=False),
    estimated_minutes=count(minimum=1, maximum=10_000),
    status=status("active", ("active", "paused", "retired")),
    assigned_to=text(required=False),
    transitions={"active": ("paused", "retired"), "paused": ("active", "retired")},
    validate=_validate_preventive,
)

SPECS = {s.table: s for s in (TASK_SPEC, PART_SPEC, PREVENTIVE_SPEC)}


# -- service layer ---------------------------------------------------
def add_part(
    store: Store,
    task_id: int,
    part_name: str,
    quantity: int,
    unit_cost_cents: int,
    supplier: str = "",
) -> Record:
    """Order a costed part against a task; line total derived."""
    values: Record = {
        "task_id": task_id,
        "part_name": part_name,
        "quantity": quantity,
        "unit_cost_cents": unit_cost_cents,
    }
    if supplier:
        values["supplier"] = supplier
    entry = store.create("maintenance_parts", values)
    entry["line_cents"] = part_line_cents(quantity, unit_cost_cents)
    return entry


def fit_part(store: Store, part_id: int, at: str) -> Record:
    """Fit an ordered part at an explicit date."""
    parse_ts(at, "at")
    part = store.get("maintenance_parts", part_id)
    if part["status"] != "ordered":
        raise ConflictError(f"part #{part_id} is {part['status']}")
    task = store.get("maintenance_tasks", int(part["task_id"]))
    if task["status"] == "cancelled":
        raise ConflictError(f"task #{task['id']} is cancelled")
    return store.transition("maintenance_parts", part_id, "fitted", {"fitted_at": at})


def task_parts_total_cents(store: Store, task_id: int) -> int:
    """Exact parts cost for a task, ordered and fitted rows."""
    return sum(
        part_line_cents(int(row["quantity"]), int(row["unit_cost_cents"]))
        for row in store.list("maintenance_parts", where={"task_id": task_id})
        if row["status"] in ("ordered", "fitted")
    )


def preventive_due(store: Store, at: datetime, within_days: int = 7) -> list[Record]:
    """Active preventive schedules due inside a horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError(f"within_days must be 0-365: {within_days}")
    horizon = at + timedelta(days=within_days)
    rows = []
    for row in store.list("preventive_schedules", where={"status": "active"}, order="next_due_at"):
        due = parse_ts(str(row["next_due_at"]))
        if due <= horizon:
            row["days_until_due"] = (due - at).days
            row["overdue"] = due < at
            rows.append(row)
    return rows


def complete_preventive(
    store: Store, schedule_id: int, at: datetime, actual_minutes: int
) -> Record:
    """Record preventive work and advance the schedule one interval."""
    schedule = store.get("preventive_schedules", schedule_id)
    if schedule["status"] != "active":
        raise ConflictError(f"schedule #{schedule_id} is {schedule['status']}")
    if actual_minutes < 1:
        raise ValidationError("actual_minutes must be at least 1")
    with store.transaction():
        task = store.create(
            "maintenance_tasks",
            {
                "title": schedule["title"],
                "area": schedule["area"],
                "priority": "normal",
                "reported_at": format_ts(at),
                "estimated_minutes": schedule["estimated_minutes"],
                "assigned_to": schedule["assigned_to"],
            },
        )
        store.transition(
            "maintenance_tasks",
            int(task["id"]),
            "done",
            {"completed_at": format_ts(at), "actual_minutes": actual_minutes},
        )
        next_due = at + timedelta(days=int(schedule["interval_days"]))
        updated = store.update(
            "preventive_schedules",
            schedule_id,
            {"last_done_at": format_ts(at), "next_due_at": format_ts(next_due)},
        )
    updated["task_id"] = task["id"]
    return updated


def maintenance_summary(store: Store, at: datetime) -> Record:
    """Task load, parts money, and preventive pressure (manager)."""
    tasks = store.list("maintenance_tasks")
    parts = store.list("maintenance_parts")
    return {
        "tasks_open": sum(1 for row in tasks if row["status"] in ("open", "in_progress")),
        "tasks_done": commands.count_where(tasks, "status", "done"),
        "tasks_by_priority": commands.counts_by(tasks, "priority", PRIORITIES),
        "parts_ordered_cents": sum(
            part_line_cents(int(row["quantity"]), int(row["unit_cost_cents"]))
            for row in parts
            if row["status"] == "ordered"
        ),
        "parts_fitted_cents": sum(
            part_line_cents(int(row["quantity"]), int(row["unit_cost_cents"]))
            for row in parts
            if row["status"] == "fitted"
        ),
        "preventive_due": len(preventive_due(store, at)),
        "preventive_active": store.count("preventive_schedules", {"status": "active"}),
    }
