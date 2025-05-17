"""Service layer for cleaning: specs, pure rules, and domain logic.

Split from ``cleaning`` so the declarative and transactional
half reads separately from the CLI wiring; ``cleaning``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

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
