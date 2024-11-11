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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

AREAS = ("floors", "toilets", "lockers", "glass")
AREA_MAX = 25
AREA_FAIL_BELOW = 10
PASS_TOTAL = 80
ADVISORY_TOTAL = 60
FAIL_CORRECTIVE_HOURS = 24
ADVISORY_CORRECTIVE_HOURS = 72
MIN_FREQUENCY_HOURS = 1
MAX_FREQUENCY_HOURS = 168
CONSUMABLE_UNITS = ("litre", "kg", "pack", "roll")


def result_for(scores: dict[str, int]) -> Record:
    """Derived total and result for four area scores, exact bands."""
    for area in AREAS:
        value = scores.get(area)
        if value is None or not 0 <= value <= AREA_MAX:
            raise ValidationError(f"{area}_score must be 0-{AREA_MAX}: {value}")
    total = sum(scores[area] for area in AREAS)
    weakest = min(AREAS, key=lambda area: scores[area])
    if scores[weakest] < AREA_FAIL_BELOW or total < ADVISORY_TOTAL:
        result = "fail"
    elif total < PASS_TOTAL:
        result = "advisory"
    else:
        result = "pass"
    return {"total_score": total, "result": result, "weakest_area": weakest}


def corrective_due(result: str, audited_at: str) -> str | None:
    """Corrective deadline for a result, or None for a pass."""
    hours = {"fail": FAIL_CORRECTIVE_HOURS, "advisory": ADVISORY_CORRECTIVE_HOURS}.get(result)
    if hours is None:
        return None
    return format_ts(parse_ts(audited_at, "audited_at") + timedelta(hours=hours))


def stock_value_cents(stock_units: int, unit_cost_cents: int) -> int:
    """Exact stock value in cents for a consumable row."""
    if stock_units < 0 or unit_cost_cents < 0:
        raise ValidationError("stock and unit cost must not be negative")
    return stock_units * unit_cost_cents


def _validate_zone(_store: Store, values: Record) -> None:
    if float(values["area_m2"]) <= 0:
        raise ValidationError("area_m2 must be positive")
    frequency = int(values["frequency_hours"])
    if not MIN_FREQUENCY_HOURS <= frequency <= MAX_FREQUENCY_HOURS:
        raise ValidationError(
            f"frequency_hours must be {MIN_FREQUENCY_HOURS}-{MAX_FREQUENCY_HOURS}: {frequency}"
        )


def _validate_audit(store: Store, values: Record) -> None:
    zone = store.get("cleaning_zones", int(values["zone_id"]))
    if zone["status"] == "retired" and values["status"] == "recorded":
        raise ConflictError(f"zone {zone['name']!r} is retired and is not audited")
    scored = result_for({area: int(values[f"{area}_score"]) for area in AREAS})
    values["total_score"] = scored["total_score"]
    values["result"] = scored["result"]
    if values["status"] == "recorded":
        values["corrective_due_at"] = corrective_due(
            str(scored["result"]), str(values["audited_at"])
        )
        if scored["result"] != "pass":
            values["status"] = "action_required"


def _validate_consumable(_store: Store, values: Record) -> None:
    if int(values["reorder_level"]) < 0:
        raise ValidationError("reorder_level must not be negative")
    stock_value_cents(int(values["stock_units"]), int(values["unit_cost_cents"]))


def _validate_deep_clean(store: Store, values: Record) -> None:
    zone = store.get("cleaning_zones", int(values["zone_id"]))
    if creating(values) and zone["status"] == "retired":
        raise ConflictError(f"zone {zone['name']!r} is retired")
    if int(values["estimated_minutes"]) < 15:
        raise ValidationError("a deep clean estimates at least 15 minutes")


ZONE_SPEC = spec(
    "cleaning_zones",
    name=text(),
    area_m2=Field("area_m2", "float", minimum=0, maximum=100_000),
    frequency_hours=count(minimum=1, maximum=MAX_FREQUENCY_HOURS),
    status=status("active", ("active", "retired")),
    unique=("name",),
    transitions={"active": ("retired",)},
    validate=_validate_zone,
)

AUDIT_SPEC = spec(
    "cleaning_audits",
    zone_id=Field("zone_id", "int", immutable=True),
    audited_at=stamp(),
    auditor_name=text(),
    floors_score=count(maximum=AREA_MAX, default=0),
    toilets_score=count(maximum=AREA_MAX, default=0),
    lockers_score=count(maximum=AREA_MAX, default=0),
    glass_score=count(maximum=AREA_MAX, default=0),
    total_score=count(maximum=100, default=0),
    result=text(choices=("pass", "advisory", "fail"), default="pass"),
    corrective_due_at=stamp(required=False),
    status=status("recorded", ("recorded", "action_required", "corrected", "corrected_late")),
    transitions={"action_required": ("corrected", "corrected_late")},
    validate=_validate_audit,
)

CONSUMABLE_SPEC = spec(
    "cleaning_consumables",
    item_name=text(max_length=80),
    unit=text(choices=CONSUMABLE_UNITS),
    stock_units=count(maximum=1_000_000),
    reorder_level=count(maximum=1_000_000),
    unit_cost_cents=money(),
    supplier=text(required=False),
    status=status("active", ("active", "discontinued")),
    unique=("item_name",),
    transitions={"active": ("discontinued",)},
    validate=_validate_consumable,
)

DEEP_CLEAN_SPEC = spec(
    "deep_clean_tasks",
    zone_id=ref(),
    scheduled_at=stamp(),
    task=text(max_length=200),
    estimated_minutes=count(minimum=1, maximum=10_000),
    assigned_to=text(required=False),
    status=status("scheduled", ("scheduled", "done", "cancelled")),
    completed_at=stamp(required=False),
    actual_minutes=count(minimum=1, maximum=10_000, required=False),
    transitions={"scheduled": ("done", "cancelled")},
    validate=_validate_deep_clean,
)

SPECS = {s.table: s for s in (ZONE_SPEC, AUDIT_SPEC, CONSUMABLE_SPEC, DEEP_CLEAN_SPEC)}


# -- service layer ---------------------------------------------------
def move_stock(store: Store, item_id: int, units: int, *, restock: bool) -> Record:
    """Use or restock consumable units; stock never goes negative."""
    if units < 1:
        raise ValidationError("units must be at least 1")
    item = store.get("cleaning_consumables", item_id)
    if item["status"] != "active":
        raise ConflictError(f"consumable {item['item_name']!r} is {item['status']}")
    stock = int(item["stock_units"]) + units if restock else int(item["stock_units"]) - units
    if stock < 0:
        raise ConflictError(
            f"only {item['stock_units']} {item['unit']} of {item['item_name']!r} in stock"
        )
    updated = store.update("cleaning_consumables", item_id, {"stock_units": stock})
    updated["low_stock"] = stock <= int(item["reorder_level"])
    updated["stock_value_cents"] = stock_value_cents(stock, int(item["unit_cost_cents"]))
    return updated


def low_stock(store: Store) -> list[Record]:
    """Active consumables at or under their reorder level."""
    return [
        row
        for row in store.list("cleaning_consumables", where={"status": "active"}, order="item_name")
        if int(row["stock_units"]) <= int(row["reorder_level"])
    ]


def complete_deep_clean(store: Store, task_id: int, at: datetime, actual_minutes: int) -> Record:
    """Complete a deep clean, variance against estimate named."""
    task = store.get("deep_clean_tasks", task_id)
    if task["status"] != "scheduled":
        raise ConflictError(f"deep clean #{task_id} is {task['status']}")
    if at < parse_ts(str(task["scheduled_at"])):
        raise ValidationError("deep clean completed before it was scheduled")
    if actual_minutes < 1:
        raise ValidationError("actual_minutes must be at least 1")
    done = store.transition(
        "deep_clean_tasks",
        task_id,
        "done",
        {"completed_at": format_ts(at), "actual_minutes": actual_minutes},
    )
    done["variance_minutes"] = actual_minutes - int(task["estimated_minutes"])
    return done


def deep_clean_due(store: Store, at: datetime) -> list[Record]:
    """Scheduled deep cleans due at or before an explicit date."""
    rows = []
    for row in store.list("deep_clean_tasks", where={"status": "scheduled"}, order="scheduled_at"):
        if parse_ts(str(row["scheduled_at"])) <= at:
            zone = store.get("cleaning_zones", int(row["zone_id"]))
            row["zone_name"] = zone["name"]
            rows.append(row)
    return rows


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


@commands.options("id", "units")
def stock_use(ctx: commands.Context, args: commands.Args) -> Record:
    """Use consumable stock; never below zero."""
    return move_stock(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require_int(args, "units"),
        restock=False,
    )


@commands.options("id", "units")
def stock_restock(ctx: commands.Context, args: commands.Args) -> Record:
    """Restock consumable units."""
    return move_stock(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require_int(args, "units"),
        restock=True,
    )


@commands.options()
def low_stock_cmd(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Consumables at or under reorder level."""
    return low_stock(ctx.store)


@commands.options("id", "at", "actual_minutes")
def deep_clean_complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a deep clean; variance named."""
    return complete_deep_clean(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require_date(args, "at"),
        commands.require_int(args, "actual_minutes"),
    )


@commands.options("at")
def deep_clean_due_cmd(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Deep cleans due at an explicit date."""
    return deep_clean_due(ctx.store, commands.require_date(args, "at"))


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
