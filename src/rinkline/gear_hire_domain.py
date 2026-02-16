"""Domain layer for gear_hire.

Constants and rules: hire and late-fee arithmetic, item validators, and specs.

Split from ``gear_hire`` so the declarative half reads separately
from the service and CLI half; ``gear_hire`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

import math

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, money, ref, stamp, status, text

KIND_TERMS: dict[str, tuple[int, int, int]] = {
    "helmet": (400, 3_000, 100),
    "pads": (600, 5_000, 150),
    "gloves": (300, 2_500, 75),
    "stick": (500, 4_000, 125),
    "goalie_kit": (1_500, 20_000, 400),
}
CONDITIONS = ("new", "good", "worn", "damaged")
MAX_HIRE_DAYS = 7.0
MIN_HIRE_MINUTES = 30.0


def kind_terms(kind: str) -> tuple[int, int, int]:
    try:
        return KIND_TERMS[kind]
    except KeyError:
        kinds = ", ".join(sorted(KIND_TERMS))
        raise ValidationError(f"gear kind must be one of {kinds}: {kind!r}") from None


def hire_fee_cents(kind: str, hired_at: str, due_at: str) -> int:
    """Fee per started day between two explicit stamps."""
    per_day, _deposit, _late = kind_terms(kind)
    minutes = minutes_between(parse_ts(hired_at, "hired_at"), parse_ts(due_at, "due_at"))
    if minutes < MIN_HIRE_MINUTES:
        raise ValidationError(f"gear hire must run at least {MIN_HIRE_MINUTES:g} minutes")
    if minutes > MAX_HIRE_DAYS * 24 * 60:
        raise ValidationError(f"gear hire may not pass {MAX_HIRE_DAYS:g} days")
    return math.ceil(minutes / (24 * 60)) * per_day


def late_fee_cents(kind: str, due_at: str, returned_at: str) -> int:
    """Per started hour late, capped at the kind's deposit."""
    _per_day, deposit, per_hour = kind_terms(kind)
    overdue = minutes_between(parse_ts(due_at), parse_ts(returned_at, "returned_at"))
    if overdue <= 0:
        return 0
    return min(deposit, math.ceil(overdue / 60) * per_hour)


def _validate_item(_store: Store, values: Record) -> None:
    kind_terms(str(values["kind"]))
    if int(values["replacement_cents"]) < 1:
        raise ValidationError("replacement_cents must be at least 1")


def _validate_hire(store: Store, values: Record) -> None:
    item = store.get("gear_items", int(values["item_id"]))
    if item["status"] != "available":
        raise ConflictError(f"gear item {item['code']!r} is {item['status']}, not hireable")
    require_order(parse_ts(str(values["hired_at"])), parse_ts(str(values["due_at"])), "gear hire")
    _fee, deposit, _late = kind_terms(str(item["kind"]))
    values["deposit_cents"] = deposit
    values["hire_fee_cents"] = hire_fee_cents(
        str(item["kind"]), str(values["hired_at"]), str(values["due_at"])
    )


ITEM_SPEC = Spec(
    table="gear_items",
    fields=(
        text("code", 40),
        text("kind", choices=tuple(KIND_TERMS)),
        text("size_label", 20, required=False, default=""),
        text("condition", choices=CONDITIONS, default="good"),
        money("replacement_cents", default=0),
        status("available", ("available", "hired", "maintenance", "retired", "lost")),
    ),
    unique=("code",),
    transitions={
        "available": ("hired", "maintenance", "retired"),
        "hired": ("available", "maintenance", "lost"),
        "maintenance": ("available", "retired"),
    },
    validate=_validate_item,
)

HIRE_SPEC = Spec(
    table="gear_hires",
    fields=(
        ref("item_id"),
        text("customer_name"),
        stamp("hired_at"),
        stamp("due_at"),
        stamp("returned_at", required=False),
        money("deposit_cents", default=0),
        money("hire_fee_cents", default=0),
        money("damage_fee_cents", default=0),
        money("late_fee_cents", default=0),
        status("out", ("out", "returned", "lost")),
    ),
    transitions={"out": ("returned", "lost")},
    before_create=_validate_hire,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, HIRE_SPEC)}
