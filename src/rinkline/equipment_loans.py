"""Equipment loans and service: checkout, return, value.

Split from ``equipment_inspections`` so that module keeps safety
inspections; this module owns kit in people's hands, service
recording, and the register value report. Category terms and
book-value arithmetic stay in ``equipment_inspections``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.equipment_inspections import (
    CATEGORIES,
    MAX_CHECKOUT_DAYS,
    RETURN_CONDITIONS,
    book_value_cents,
    service_due_at,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec


@commands.options("id", "to", "at", "days")
def checkout(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(
        ctx, "equipment_items", args, ("in_service",), "asset #{id} is {status}"
    )
    if not CATEGORIES[str(item["category"])][1]:
        raise ConflictError(f"{item['category']} is fixed plant and stays put")
    at = commands.require_date(args, "at")
    days = commands.optional_int(args, "days", 1)
    if not 1 <= days <= MAX_CHECKOUT_DAYS:
        raise ValidationError(f"checkout runs 1-{MAX_CHECKOUT_DAYS} days")
    return ctx.store.transition(
        "equipment_items",
        int(item["id"]),
        "checked_out",
        {
            "checked_out_to": commands.require(args, "to"),
            "checked_out_at": format_ts(at),
            "due_back_at": format_ts(at + timedelta(days=days)),
        },
    )


@commands.options("id", "at", "condition")
def return_item(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(
        ctx, "equipment_items", args, ("checked_out",), "asset #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(item["checked_out_at"])):
        raise ValidationError("return is before check-out")
    condition = args.get("condition", "good")
    if condition not in RETURN_CONDITIONS:
        raise ValidationError(f"condition must be one of {', '.join(RETURN_CONDITIONS)}")
    target = "maintenance" if condition == "damaged" else "in_service"
    done = ctx.store.transition(
        "equipment_items",
        int(item["id"]),
        target,
        {"checked_out_to": None, "checked_out_at": None, "due_back_at": None},
    )
    due_back = parse_ts(str(item["due_back_at"]))
    done["late_days"] = max(0, (at - due_back).days)
    done["condition"] = condition
    return done


@commands.options(
    "equipment_id", "serviced_at", "technician", "work", "cost_cents", "labour_minutes"
)
def record_service(ctx: commands.Context, args: commands.Args) -> Record:
    """Record service and fold dates/status back onto the asset."""
    item = ctx.store.get("equipment_items", commands.require_int(args, "equipment_id"))
    keys = ("equipment_id", "serviced_at", "technician", "work", "cost_cents", "labour_minutes")
    with ctx.store.transaction():
        entry = ctx.store.create("equipment_service", commands.pick(args, keys))
        changes: dict[str, object] = {"last_serviced_at": entry["serviced_at"]}
        if item["status"] == "maintenance":
            changes["status"] = "in_service"
        updated = ctx.store.update("equipment_items", int(item["id"]), changes)
    entry["asset_tag"] = item["asset_tag"]
    entry["asset_status"] = updated["status"]
    return entry


@commands.options("at", "within_days")
def service_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Assets due service by a horizon from an explicit date."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", 30)
    if within < 0:
        raise ValidationError("within_days must not be negative")
    horizon = at + timedelta(days=within)
    rows = []
    for item in ctx.store.list("equipment_items", order="asset_tag"):
        if item["status"] == "retired":
            continue
        due = parse_ts(service_due_at(item))
        if due <= horizon:
            item["service_due_at"] = format_ts(due)
            item["overdue"] = due < at
            rows.append(item)
    rows.sort(key=lambda row: str(row["service_due_at"]))
    return rows


@commands.options("at")
def overdue_returns(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at = commands.require_date(args, "at")
    rows = []
    for item in ctx.store.list("equipment_items", where={"status": "checked_out"}):
        due_back = parse_ts(str(item["due_back_at"]))
        if due_back < at:
            item["late_days"] = (at - due_back).days
            rows.append(item)
    rows.sort(key=lambda row: str(row["due_back_at"]))
    return rows


@commands.options("at")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Register value at a date: purchase total and book value."""
    at = commands.require(args, "at")
    parse_ts(at, "at")
    rows = [row for row in ctx.store.list("equipment_items") if row["status"] != "retired"]
    return {
        "at": format_ts(parse_ts(at, "at")),
        "assets": len(rows),
        "by_status": commands.by_status(rows),
        "purchase_total_cents": commands.total_cents(rows, "purchase_price_cents"),
        "book_value_cents": sum(book_value_cents(row, at) for row in rows),
    }


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("equipment checkout", "Check portable kit out to a person.", checkout),
    commands.cmd("equipment return", "Return kit; damage goes to maintenance.", return_item),
    commands.cmd("equipment service", "Record a service visit.", record_service),
    commands.cmd("equipment service-due", "Assets due service by a horizon.", service_due),
    commands.cmd("equipment overdue-returns", "Checked-out kit past due back.", overdue_returns),
    commands.cmd("equipment summary", "Register book value at a date (manager).", summary),
)
