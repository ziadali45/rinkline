"""Domain layer for equipment inspections: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from datetime import timedelta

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
