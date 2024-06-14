"""Camp completion and revenue reporting.

Split from ``camps`` so that module keeps camp weeks and
enrolment; this module owns closing a finished camp and the
manager summary over a window.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.store import Record, Spec


@commands.options("id", "at")
def complete_camp(ctx: commands.Context, args: commands.Args) -> Record:
    camp = commands.get_guarded(ctx, "camp_weeks", args, ("open", "full"), "camp #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(camp["ends_at"])):
        raise ConflictError(f"camp ends at {camp['ends_at']}; not finished yet")
    with ctx.store.transaction():
        done = ctx.store.transition("camp_weeks", int(camp["id"]), "completed")
        finished = 0
        for row in ctx.store.list("camp_enrolments", where={"camp_id": camp["id"]}):
            if row["status"] == "enrolled":
                ctx.store.transition("camp_enrolments", int(row["id"]), "completed")
                finished += 1
    done["completed_enrolments"] = finished
    return done


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Camp revenue and occupancy over a start window (manager)."""
    camps = commands.window_rows(ctx.store, "camp_weeks", "starts_at", args)
    revenue = 0
    collected = 0
    enrolled = 0
    for camp in camps:
        for row in ctx.store.list("camp_enrolments", where={"camp_id": camp["id"]}):
            if row["status"] in ("enrolled", "completed"):
                revenue += int(row["price_cents"])
                collected += int(row["paid_cents"])
                enrolled += 1
    capacity = sum(int(row["capacity"]) for row in camps)
    return {
        "camps": len(camps),
        "capacity": capacity,
        "enrolled": enrolled,
        "occupancy_rate": round(enrolled / capacity, 4) if capacity else None,
        "booked_cents": revenue,
        "collected_cents": collected,
        "outstanding_cents": revenue - collected,
    }


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("camps complete", "Complete a finished camp.", complete_camp),
    commands.cmd("camps summary", "Camp revenue and occupancy (manager).", summary),
)
