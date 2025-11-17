"""Equipment use, service reporting, and safety inspections.

Check-out, return, service recording, and the value reports moved
here from ``equipment`` so that module keeps the register itself;
this module owns kit in people's hands and whether it is safe.

Inspection rules unique to this slice:
- The inspector records a checklist score out of 100 and the result
  is derived, never typed: 80+ passes, 60-79 is advisory, and
  under 60 fails. A typed result could quietly disagree with the
  score; a derived one cannot.
- A failing inspection pulls the asset into maintenance at once,
  in the same transaction, whether it was in service or checked
  out. Advisory findings stay open as ``action_required`` until a
  later passing inspection lets a manager clear them.
- Inspections fall due on the asset's service interval from its
  last inspection (or purchase), computed at an explicit date, so
  overdue safety checks surface the same way overdue service does.
- Retired kit is not inspected, and an inspection cannot predate
  the asset's purchase.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.equipment_inspections_domain import ADVISORY_SCORE as ADVISORY_SCORE
from rinkline.equipment_inspections_domain import CATEGORIES as CATEGORIES
from rinkline.equipment_inspections_domain import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.equipment_inspections_domain import (
    MAX_CHECKOUT_DAYS,
    RETURN_CONDITIONS,
)
from rinkline.equipment_inspections_domain import PASS_SCORE as PASS_SCORE
from rinkline.equipment_inspections_domain import SCRAP_FRACTION as SCRAP_FRACTION
from rinkline.equipment_inspections_domain import SPECS as SPECS
from rinkline.equipment_inspections_domain import book_value_cents as book_value_cents
from rinkline.equipment_inspections_domain import result_for_score as result_for_score
from rinkline.equipment_inspections_domain import service_due_at as service_due_at
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

list_inspections = commands.lister(
    "equipment_inspections", order="inspected_at", int_filters=("equipment_id",)
)


@commands.options("equipment_id", "inspected_at", "checklist_score", "notes")
def inspect_equipment(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect kit; failure quarantines it in the same transaction."""
    item = ctx.store.get("equipment_items", commands.require_int(args, "equipment_id"))
    score = commands.require_int(args, "checklist_score")
    result = result_for_score(score)
    with ctx.store.transaction():
        entry = ctx.store.create(
            "equipment_inspections",
            {
                "equipment_id": item["id"],
                "inspected_at": commands.require(args, "inspected_at"),
                "inspector_name": ctx.actor.name,
                "checklist_score": score,
                "notes": args.get("notes", ""),
                "status": "recorded" if result == "pass" else "action_required",
            },
        )
        if result == "fail" and item["status"] in ("in_service", "checked_out"):
            ctx.store.transition(
                "equipment_items",
                int(item["id"]),
                "maintenance",
                {"checked_out_to": None, "checked_out_at": None, "due_back_at": None},
            )
            entry["asset_status"] = "maintenance"
        else:
            entry["asset_status"] = item["status"]
    entry["asset_tag"] = item["asset_tag"]
    return entry


@commands.options("id")
def clear_inspection(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear an open finding once the latest inspection passes."""
    entry = commands.get_guarded(
        ctx, "equipment_inspections", args, ("action_required",), "inspection #{id} is {status}"
    )
    history = ctx.store.list(
        "equipment_inspections",
        where={"equipment_id": entry["equipment_id"]},
        order="inspected_at",
    )
    if not history or history[-1]["result"] != "pass":
        raise ConflictError("a passing inspection is needed before clearing this finding")
    return ctx.store.transition("equipment_inspections", int(entry["id"]), "cleared")


@commands.options("at")
def inspections_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Assets whose inspection interval has run out at a date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for item in ctx.store.list("equipment_items", order="asset_tag"):
        if item["status"] == "retired":
            continue
        history = ctx.store.list(
            "equipment_inspections", where={"equipment_id": item["id"]}, order="inspected_at"
        )
        base = history[-1]["inspected_at"] if history else item["purchased_at"]
        due = parse_ts(str(base)) + timedelta(days=int(item["service_interval_days"]))
        if due <= at:
            item["inspection_due_at"] = format_ts(due)
            item["days_overdue"] = (at - due).days
            item["last_result"] = history[-1]["result"] if history else None
            rows.append(item)
    rows.sort(key=lambda row: str(row["inspection_due_at"]))
    return rows


@commands.options("from", "to")
def inspection_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspection outcomes over an explicit window (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    inspections = window.count("equipment_inspections", "inspected_at")
    by_result = ctx.store.group_counts(
        "equipment_inspections",
        "result",
        window=("inspected_at", start, end),
        choices=("pass", "advisory", "fail"),
    )
    score_total = window.total("equipment_inspections", "checklist_score", "inspected_at")
    return {
        "inspections": inspections,
        "by_result": by_result,
        "open_findings": window.count(
            "equipment_inspections", "inspected_at", status="action_required"
        ),
        "average_score": round(score_total / inspections, 2) if inspections else None,
        "fail_rate": round(by_result["fail"] / inspections, 4) if inspections else None,
    }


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
    rows = ctx.store.list("equipment_items", exclude={"status": "retired"})
    return {
        "at": format_ts(parse_ts(at, "at")),
        "assets": len(rows),
        "by_status": commands.by_status(rows),
        "purchase_total_cents": ctx.store.sum_field(
            "equipment_items", "purchase_price_cents", exclude={"status": "retired"}
        ),
        "book_value_cents": sum(book_value_cents(row, at) for row in rows),
    }


COMMANDS = (
    commands.cmd("equipment inspect", "Inspect kit; failure quarantines it.", inspect_equipment),
    commands.cmd("equipment inspections", "Inspection history for an asset.", list_inspections),
    commands.cmd("equipment inspection-clear", "Clear a finding after a pass.", clear_inspection),
    commands.cmd("equipment inspections-due", "Assets due a safety inspection.", inspections_due),
    commands.cmd(
        "equipment inspection-summary", "Inspection outcomes over a window.", inspection_summary
    ),
    commands.cmd("equipment checkout", "Check portable kit out to a person.", checkout),
    commands.cmd("equipment return", "Return kit; damage goes to maintenance.", return_item),
    commands.cmd("equipment service", "Record a service visit.", record_service),
    commands.cmd("equipment service-due", "Assets due service by a horizon.", service_due),
    commands.cmd("equipment overdue-returns", "Checked-out kit past due back.", overdue_returns),
    commands.cmd("equipment summary", "Register book value at a date (manager).", summary),
)
