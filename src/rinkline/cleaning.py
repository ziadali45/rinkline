"""Cleaning: zones, hygiene audits, consumables, and deep cleans.

Rules unique to this slice:
- An audit scores four areas out of 25 each: floors, toilets,
  lockers, and glass. The total out of 100 and the result are
  derived, never typed: 80+ passes, 60-79 is advisory, under 60
  fails. Any single area under 10 fails the audit outright.
- A failing audit opens corrective action due 24 hours after
  the audit; an advisory opens it due in 72 hours. Closing late
  is recorded as late, not quietly backdated.
- Zones carry an area in square metres and a cleaning frequency
  in hours. A zone is due when its latest audit is older than
  its frequency at an explicit date, or it has never been
  audited. Retired zones drop out of the due list, and audits
  cannot be recorded for them. The auditor is the actor.
- Consumables are counted in exact units — litres, kilograms,
  packs, rolls — with a reorder level per item. Using stock
  cannot take it below zero inside the transaction, restocking
  names the units added, and the low-stock list is everything at
  or under its reorder level, so the cupboard is checked by
  query, not by running out mid-shift.
- Deep cleans are scheduled jobs against a zone with estimated
  minutes; completing one records actual minutes and names the
  variance, and a deep clean for a retired zone is refused.
- Hygiene results are not sensitive: zone lists, latest results,
  and due lists are viewer-safe. Audits, stock movement, and
  deep cleans need an operator; zones, consumable setup, and
  the summary need a manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial

from rinkline import commands
from rinkline.cleaning_services import (
    ADVISORY_CORRECTIVE_HOURS,
    ADVISORY_TOTAL,
    AREA_FAIL_BELOW,
    AREA_MAX,
    AREAS,
    AUDIT_SPEC,
    CONSUMABLE_SPEC,
    CONSUMABLE_UNITS,
    DEEP_CLEAN_SPEC,
    FAIL_CORRECTIVE_HOURS,
    MAX_FREQUENCY_HOURS,
    MIN_FREQUENCY_HOURS,
    PASS_TOTAL,
    SPECS,
    ZONE_SPEC,
    complete_deep_clean,
    corrective_due,
    deep_clean_due,
    low_stock,
    move_stock,
    result_for,
    stock_value_cents,
)
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record

__all__ = (
    "ADVISORY_CORRECTIVE_HOURS",
    "ADVISORY_TOTAL",
    "AREAS",
    "AREA_FAIL_BELOW",
    "AREA_MAX",
    "AUDIT_SPEC",
    "COMMANDS",
    "CONSUMABLE_SPEC",
    "CONSUMABLE_UNITS",
    "DEEP_CLEAN_SPEC",
    "FAIL_CORRECTIVE_HOURS",
    "MAX_FREQUENCY_HOURS",
    "MIN_FREQUENCY_HOURS",
    "PASS_TOTAL",
    "SPECS",
    "ZONE_SPEC",
    "complete_deep_clean",
    "corrective_due",
    "deep_clean_due",
    "low_stock",
    "move_stock",
    "result_for",
    "stock_value_cents",
)


# -- CLI layer -------------------------------------------------------
add_zone = commands.creator("cleaning_zones", ("name", "area_m2", "frequency_hours"))
list_zones = commands.lister("cleaning_zones", order="name", filters=("status",))
retire_zone = commands.transitioner("cleaning_zones", "retired")
list_audits = commands.lister(
    "cleaning_audits", order="audited_at", filters=("result", "status"), int_filters=("zone_id",)
)
add_consumable = commands.creator(
    "cleaning_consumables",
    ("item_name", "unit", "stock_units", "reorder_level", "unit_cost_cents", "supplier"),
)
list_consumables = commands.lister(
    "cleaning_consumables", order="item_name", filters=("status", "unit")
)
add_deep_clean = commands.creator(
    "deep_clean_tasks",
    ("zone_id", "scheduled_at", "task", "estimated_minutes", "assigned_to"),
)
list_deep_cleans = commands.lister(
    "deep_clean_tasks", order="scheduled_at", filters=("status",), int_filters=("zone_id",)
)
cancel_deep_clean = commands.transitioner("deep_clean_tasks", "cancelled")


@commands.options(
    "zone_id", "audited_at", "floors_score", "toilets_score", "lockers_score", "glass_score"
)
def audit(ctx: commands.Context, args: commands.Args) -> Record:
    entry = ctx.store.create(
        "cleaning_audits",
        {
            "zone_id": commands.require_int(args, "zone_id"),
            "audited_at": commands.require(args, "audited_at"),
            "auditor_name": ctx.actor.name,
            **{f"{area}_score": commands.require_int(args, f"{area}_score") for area in AREAS},
        },
    )
    entry["weakest_area"] = result_for({area: int(entry[f"{area}_score"]) for area in AREAS})[
        "weakest_area"
    ]
    return entry


@commands.options("id", "at")
def correct(ctx: commands.Context, args: commands.Args) -> Record:
    """Close corrective action; late closure is named as late."""
    entry = commands.get_guarded(
        ctx, "cleaning_audits", args, ("action_required",), "audit #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["audited_at"])):
        raise ValidationError("correction date is before the audit")
    due_at = entry["corrective_due_at"]
    late = due_at is not None and at > parse_ts(str(due_at))
    done = ctx.store.transition(
        "cleaning_audits", int(entry["id"]), "corrected_late" if late else "corrected"
    )
    done["late"] = late
    return done


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest audit per zone, zone order, viewer-safe."""
    by_zone: dict[int, Record] = {}
    for row in ctx.store.list("cleaning_audits", order="audited_at"):
        by_zone[int(row["zone_id"])] = row
    return [by_zone[zone_id] for zone_id in sorted(by_zone)]


@commands.options("at")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Zones whose latest audit is older than their frequency."""
    at = commands.require_date(args, "at")
    latest_by_zone: dict[int, Record] = {}
    for row in ctx.store.list("cleaning_audits", order="audited_at"):
        latest_by_zone[int(row["zone_id"])] = row
    rows: list[Record] = []
    for zone in ctx.store.list("cleaning_zones", where={"status": "active"}, order="name"):
        last = latest_by_zone.get(int(zone["id"]))
        if last is None:
            zone["last_audited_at"] = None
            zone["overdue_hours"] = None
            rows.append(zone)
            continue
        deadline = parse_ts(str(last["audited_at"])) + timedelta(hours=int(zone["frequency_hours"]))
        if at >= deadline:
            zone["last_audited_at"] = last["audited_at"]
            zone["overdue_hours"] = round((at - deadline).total_seconds() / 3_600, 1)
            rows.append(zone)
    return rows


@commands.options()
def actions(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Open corrective actions, earliest deadline first."""
    rows = ctx.store.list("cleaning_audits", where={"status": "action_required"})
    return sorted(rows, key=lambda row: str(row["corrective_due_at"] or ""))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "cleaning_audits", "audited_at", args)
    by_result = commands.counts_by(rows, "result", ("pass", "advisory", "fail"))
    area_totals = {area: 0 for area in AREAS}
    for row in rows:
        for area in AREAS:
            area_totals[area] += int(row[f"{area}_score"])
    consumables = ctx.store.list("cleaning_consumables", where={"status": "active"})
    return {
        "audits": len(rows),
        "by_result": by_result,
        "average_total": (
            round(sum(int(row["total_score"]) for row in rows) / len(rows), 2) if rows else None
        ),
        "area_averages": {
            area: round(area_totals[area] / len(rows), 2) if rows else None for area in AREAS
        },
        "corrected_late": sum(1 for row in rows if row["status"] == "corrected_late"),
        "open_actions": ctx.store.count("cleaning_audits", where={"status": "action_required"}),
        "low_stock_items": len(low_stock(ctx.store)),
        "stock_value_cents": sum(
            stock_value_cents(int(row["stock_units"]), int(row["unit_cost_cents"]))
            for row in consumables
        ),
        "deep_cleans_scheduled": ctx.store.count("deep_clean_tasks", {"status": "scheduled"}),
    }


stock_use = commands.delegate(partial(move_stock, restock=False), "id:int", "units:int")


stock_restock = commands.delegate(partial(move_stock, restock=True), "id:int", "units:int")


low_stock_cmd = commands.delegate(low_stock)


deep_clean_complete = commands.delegate(
    complete_deep_clean, "id:int", "at:date", "actual_minutes:int"
)


deep_clean_due_cmd = commands.delegate(deep_clean_due, "at:date")


COMMANDS = commands.registry(
    "cleaning",
    ("zone-add", "Add a cleaning zone (manager).", add_zone),
    ("zones", "List cleaning zones.", list_zones),
    ("zone-retire", "Retire a zone (manager).", retire_zone),
    ("audit", "Score an audit; result derived.", audit),
    ("audits", "List hygiene audits.", list_audits),
    ("correct", "Close corrective action.", correct),
    ("latest", "Latest audit per zone.", latest),
    ("due", "Zones past their cleaning frequency.", due),
    ("actions", "Open corrective actions.", actions),
    ("summary", "Audit outcomes over a window (manager).", summary),
    ("consumable-add", "Add a consumable (manager).", add_consumable),
    ("consumables", "Cleaning consumables.", list_consumables),
    ("stock-use", "Use consumable stock.", stock_use),
    ("stock-restock", "Restock consumable units.", stock_restock),
    ("low-stock", "Consumables at reorder level.", low_stock_cmd),
    ("deep-clean-add", "Schedule a deep clean.", add_deep_clean),
    ("deep-cleans", "Deep clean tasks.", list_deep_cleans),
    ("deep-clean-complete", "Complete a deep clean.", deep_clean_complete),
    ("deep-clean-cancel", "Cancel a deep clean.", cancel_deep_clean),
    ("deep-clean-due", "Deep cleans due at a date.", deep_clean_due_cmd),
)
