"""First-aid treatment logs and follow-ups.

Split from ``first_aid`` so that module keeps supplies; this
module owns treatments given and their follow-up discipline.
Patient names are sensitive: log reads need a manager, the due
list carries no names. Follow-up timing stays in ``first_aid``.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec

list_logs = commands.lister("first_aid_logs", order="treated_at", filters=("status", "treatment"))
show_log = commands.shower("first_aid_logs")


@commands.options(
    "patient_name",
    "treated_at",
    "treatment",
    "incident_id",
    "supply_id",
    "supply_units",
    "follow_up_at",
    "notes",
)
def log_treatment(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a treatment; supply stock decrements atomically."""
    values: dict[str, object] = {
        "patient_name": commands.require(args, "patient_name"),
        "treated_at": commands.require(args, "treated_at"),
        "responder_name": ctx.actor.name,
        "treatment": commands.require(args, "treatment"),
        "notes": args.get("notes", ""),
    }
    for key in ("incident_id", "supply_id", "supply_units"):
        if key in args:
            values[key] = commands.require_int(args, key)
    if "follow_up_at" in args:
        values["follow_up_at"] = args["follow_up_at"]
    with ctx.store.transaction():
        log = ctx.store.create("first_aid_logs", values)
        if log["supply_id"] is not None and int(log["supply_units"]):
            supply = ctx.store.get("first_aid_supplies", int(log["supply_id"]))
            ctx.store.update(
                "first_aid_supplies",
                int(supply["id"]),
                {"stock": int(supply["stock"]) - int(log["supply_units"])},
            )
            log["supply_stock_after"] = int(supply["stock"]) - int(log["supply_units"])
    return log


@commands.options("at")
def follow_ups_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open logs whose follow-up is due; ids and times, no names."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for row in ctx.store.list("first_aid_logs", order="treated_at"):
        if row["status"] != "treated" or not row["follow_up_at"]:
            continue
        due = parse_ts(str(row["follow_up_at"]))
        if due <= at:
            rows.append(
                {
                    "id": row["id"],
                    "treatment": row["treatment"],
                    "treated_at": row["treated_at"],
                    "follow_up_at": row["follow_up_at"],
                    "hours_overdue": round((at - due).total_seconds() / 3600, 1),
                }
            )
    return rows


@commands.options("id", "at", "outcome")
def record_follow_up(ctx: commands.Context, args: commands.Args) -> Record:
    log = commands.get_guarded(ctx, "first_aid_logs", args, ("treated",), "log #{id} is {status}")
    outcome = args.get("outcome", "follow_up_done")
    if outcome not in ("follow_up_done", "referred", "closed"):
        raise ValidationError(f"outcome must be follow_up_done, referred, or closed: {outcome!r}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(log["treated_at"])):
        raise ValidationError("follow-up is before the treatment")
    updated = ctx.store.transition("first_aid_logs", int(log["id"]), outcome)
    updated["follow_up_recorded_at"] = format_ts(at)
    updated["was_overdue"] = bool(log["follow_up_at"] and at > parse_ts(str(log["follow_up_at"])))
    return updated


@commands.options("from", "to")
def treatment_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Treatments by kind over a window (manager; patient data)."""
    rows = commands.window_rows(ctx.store, "first_aid_logs", "treated_at", args)
    by_treatment: dict[str, int] = {}
    for row in rows:
        kind = str(row["treatment"])
        by_treatment[kind] = by_treatment.get(kind, 0) + 1
    return {
        "treatments": len(rows),
        "by_treatment": by_treatment,
        "by_status": commands.by_status(rows),
        "supply_units_used": sum(int(row["supply_units"]) for row in rows),
        "with_incident": sum(1 for row in rows if row["incident_id"] is not None),
    }


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("firstaid log", "Record a treatment; stock decrements.", log_treatment),
    commands.cmd("firstaid logs", "List treatment logs (manager).", list_logs),
    commands.cmd("firstaid show", "Show one treatment log (manager).", show_log),
    commands.cmd("firstaid due", "Follow-ups due at a date (no names).", follow_ups_due),
    commands.cmd("firstaid follow-up", "Record a follow-up outcome.", record_follow_up),
    commands.cmd("firstaid summary", "Treatments by kind (manager).", treatment_summary),
)
