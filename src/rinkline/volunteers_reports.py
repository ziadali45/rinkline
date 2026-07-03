"""Volunteer reports: expiring checks, hours, and summary.

Split from ``volunteers`` at the read seam; the duty and cap
constants live here with the reports that state them, and
``volunteers`` re-exports every name for its validators and
command table.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.store import Record

DUTIES = ("steward", "scorekeeper", "skate_guard", "fundraiser", "driver")
MAX_DAY_MINUTES = 8 * 60
MAX_WEEK_MINUTES = 20 * 60
MAX_OVERRUN_MINUTES = 60
LIVE_STATUSES = ("scheduled", "completed")


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active volunteers whose check expires within N days (manager)."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    # Bound below in SQL; the inclusive horizon stays in Python
    # so a check expiring exactly at the horizon still lists.
    candidates = ctx.store.list_compared(
        "volunteers",
        "background_check_expires_at",
        ">=",
        format_ts(at),
        where={"status": "active"},
        order="name",
    )
    for row in candidates:
        expires = parse_ts(str(row["background_check_expires_at"]))
        if expires <= horizon:
            row["days_left"] = (expires - at).days
            rows.append(row)
    return rows


@commands.options("from", "to")
def hours(ctx: commands.Context, args: commands.Args) -> Record:
    """Completed actual minutes per volunteer and duty (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # Every figure is a bound aggregate over the window: counts
    # and minute totals grouped in SQL, names fetched only for
    # volunteers with completed work in the window.
    completed_by_volunteer = ctx.store.group_counts(
        "volunteer_assignments",
        "volunteer_id",
        where={"status": "completed"},
        window=("starts_at", start, end),
    )
    people = ctx.store.get_many(
        "volunteers", [int(person_id) for person_id in completed_by_volunteer]
    )
    minutes_by_volunteer = ctx.store.group_totals(
        "volunteer_assignments",
        "volunteer_id",
        "actual_minutes",
        window=("starts_at", start, end),
        where={"status": "completed"},
    )
    by_volunteer: dict[str, Record] = {}
    for person_id, assignments in completed_by_volunteer.items():
        volunteer_id = int(person_id)
        name = str(people[volunteer_id]["name"]) if volunteer_id in people else f"#{volunteer_id}"
        by_volunteer[name] = {
            "assignments": assignments,
            "actual_minutes": minutes_by_volunteer.get(person_id, 0),
        }
    minutes_by_duty = window.totals_by(
        "volunteer_assignments",
        "duty",
        "actual_minutes",
        DUTIES,
        "starts_at",
        status="completed",
    )
    counts_by_duty = window.groups(
        "volunteer_assignments", "duty", DUTIES, "starts_at", status="completed"
    )
    by_duty = {
        duty: minutes
        for duty, minutes in minutes_by_duty.items()
        if minutes or counts_by_duty[duty]
    }
    return {
        "completed": window.count("volunteer_assignments", "starts_at", status="completed"),
        "no_shows": window.count("volunteer_assignments", "starts_at", status="no_show"),
        "actual_minutes": window.total(
            "volunteer_assignments", "actual_minutes", "starts_at", status="completed"
        ),
        "by_volunteer": by_volunteer,
        "by_duty_minutes": by_duty,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Assignments and scheduled minutes in a window (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # Counts group in SQL and the scheduled-duration sum is a
    # bound SQL aggregate over the live status set; no assignment
    # rows leave the database for either figure.
    by_status = {
        status_name: n
        for status_name, n in ctx.store.group_counts(
            "volunteer_assignments",
            "status",
            window=("starts_at", start, end),
            choices=("scheduled", "completed", "no_show", "cancelled"),
        ).items()
        if n
    }
    return {
        "assignments": window.count("volunteer_assignments", "starts_at"),
        "by_status": by_status,
        "volunteers_active": ctx.store.count("volunteers", where={"status": "active"}),
        "scheduled_minutes": window.duration_minutes(
            "volunteer_assignments", "starts_at", "ends_at", status=LIVE_STATUSES
        ),
    }
