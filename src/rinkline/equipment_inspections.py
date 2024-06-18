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
from typing import Any

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

# category -> (life_years, portable)
CATEGORIES: dict[str, tuple[int, bool]] = {
    "resurfacer": (12, False),
    "edger": (8, True),
    "skate_sharpener": (10, True),
    "compressor": (15, False),
    "dehumidifier": (10, False),
    "boards": (20, True),
    "goal_frame": (6, True),
    "timing_system": (7, True),
}
MAX_CHECKOUT_DAYS = 14
SCRAP_FRACTION = 0.10
RETURN_CONDITIONS = ("good", "damaged")
PASS_SCORE = 80
ADVISORY_SCORE = 60


def service_due_at(item: Record) -> str:
    base = item.get("last_serviced_at") or item["purchased_at"]
    due = parse_ts(str(base)) + timedelta(days=int(item["service_interval_days"]))
    return format_ts(due)


def book_value_cents(item: Record, at: str) -> int:
    """Straight-line value at a date, floored at scrap value."""
    life_years, _portable = CATEGORIES[str(item["category"])]
    price = int(item["purchase_price_cents"])
    age_days = (parse_ts(at, "at") - parse_ts(str(item["purchased_at"]))).days
    if age_days < 0:
        raise ValidationError("valuation date is before purchase")
    life_days = life_years * 365
    remaining = max(0, life_days - age_days)
    straight = price * remaining // life_days
    scrap = int(price * SCRAP_FRACTION)
    return max(straight, scrap)


def result_for_score(checklist_score: int) -> str:
    if not 0 <= checklist_score <= 100:
        raise ValidationError(f"checklist_score must be 0-100: {checklist_score}")
    if checklist_score >= PASS_SCORE:
        return "pass"
    if checklist_score >= ADVISORY_SCORE:
        return "advisory"
    return "fail"


def _validate_inspection(store: Store, values: Record) -> None:
    item = store.get("equipment_items", int(values["equipment_id"]))
    if item["status"] == "retired":
        raise ConflictError(f"asset {item['asset_tag']} is retired")
    inspected = parse_ts(str(values["inspected_at"]), "inspected_at")
    if inspected < parse_ts(str(item["purchased_at"])):
        raise ValidationError("inspected_at is before the asset was purchased")
    values["result"] = result_for_score(int(values["checklist_score"]))


INSPECTION_SPEC = Spec(
    table="equipment_inspections",
    fields=(
        ref("equipment_id"),
        stamp("inspected_at"),
        text("inspector_name"),
        text("result", choices=("pass", "advisory", "fail"), default="pass"),
        count("checklist_score", maximum=100),
        text("notes", 300, required=False, default=""),
        status("recorded", ("recorded", "action_required", "cleared")),
    ),
    transitions={"action_required": ("cleared",)},
    before_create=_validate_inspection,
)

SPECS = {INSPECTION_SPEC.table: INSPECTION_SPEC}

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
    rows = commands.window_rows(ctx.store, "equipment_inspections", "inspected_at", args)
    by_result = {"pass": 0, "advisory": 0, "fail": 0}
    for row in rows:
        by_result[str(row["result"])] += 1
    open_findings = sum(1 for row in rows if row["status"] == "action_required")
    average = (
        round(sum(int(row["checklist_score"]) for row in rows) / len(rows), 2) if rows else None
    )
    return {
        "inspections": len(rows),
        "by_result": by_result,
        "open_findings": open_findings,
        "average_score": average,
        "fail_rate": round(by_result["fail"] / len(rows), 4) if rows else None,
    }


COMMANDS = (
    commands.cmd("equipment inspect", "Inspect kit; failure quarantines it.", inspect_equipment),
    commands.cmd("equipment inspections", "Inspection history for an asset.", list_inspections),
    commands.cmd("equipment inspection-clear", "Clear a finding after a pass.", clear_inspection),
    commands.cmd("equipment inspections-due", "Assets due a safety inspection.", inspections_due),
    commands.cmd(
        "equipment inspection-summary", "Inspection outcomes over a window.", inspection_summary
    ),
)


_MOVED = ("checkout", "return_item", "record_service", "service_due", "overdue_returns", "summary")


def __getattr__(name: str) -> Any:
    """Re-export handlers moved to equipment_loans without a cycle."""
    if name in _MOVED:
        from rinkline import equipment_loans

        return getattr(equipment_loans, name)
    raise AttributeError(name)
