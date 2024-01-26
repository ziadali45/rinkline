"""Skate pairs and rentals.

Rules unique to this slice:
- EU sizes run 25-48 in half steps; anything else is a typo, not a size.
- Recommended size comes from foot length: EU = (foot_mm + 10) / 6.67,
  rounded up to the next half size so toes never press the cap.
- Deposit scales with condition (worn pairs cost more to risk) and
  damaged pairs are never rented. Late returns cost 150 cents per
  started hour past due; damage on return is charged as assessed.
"""

from __future__ import annotations

import math

from rinkline.commands import Args, Command, Context, pick, require, require_int
from rinkline.dates import add_minutes, minutes_between, now_text, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store

MIN_SIZE_EU = 25.0
MAX_SIZE_EU = 48.0
LATE_FEE_CENTS_PER_HOUR = 150
DEPOSIT_BY_CONDITION = {"excellent": 2000, "good": 1500, "worn": 2500, "damaged": 0}
RENTAL_HOURS = 3.0


def check_size_eu(size: float) -> float:
    if not MIN_SIZE_EU <= size <= MAX_SIZE_EU:
        raise ValidationError(f"size_eu must be {MIN_SIZE_EU:g}-{MAX_SIZE_EU:g}: {size:g}")
    if abs(size * 2 - round(size * 2)) > 1e-9:
        raise ValidationError(f"size_eu comes in half steps: {size:g}")
    return size


def recommend_size_eu(foot_mm: float) -> float:
    """Smallest half size that leaves 10 mm of toe room."""
    if not 150 <= foot_mm <= 320:
        raise ValidationError(f"foot_mm looks wrong for a skater: {foot_mm:g}")
    raw = (foot_mm + 10.0) / 6.67
    return check_size_eu(math.ceil(raw * 2) / 2)


def deposit_for(condition: str) -> int:
    try:
        return DEPOSIT_BY_CONDITION[condition]
    except KeyError:
        raise ValidationError(f"unknown condition {condition!r}") from None


def late_fee_cents(due_at: str, returned_at: str) -> int:
    overdue_minutes = minutes_between(parse_ts(due_at), parse_ts(returned_at))
    if overdue_minutes <= 0:
        return 0
    return math.ceil(overdue_minutes / 60.0) * LATE_FEE_CENTS_PER_HOUR


def _validate_pair(_store: Store, values: Record) -> None:
    values["size_eu"] = check_size_eu(float(values["size_eu"]))


PAIR_SPEC = Spec(
    table="skate_pairs",
    fields=(
        Field("label", max_length=40),
        Field("size_eu", "float"),
        Field("condition", default="good", choices=tuple(DEPOSIT_BY_CONDITION)),
        Field(
            "status", default="available", choices=("available", "rented", "maintenance", "retired")
        ),
    ),
    unique=("label",),
    status_field="status",
    transitions={
        "available": ("rented", "maintenance", "retired"),
        "rented": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
        "retired": (),
    },
    before_create=_validate_pair,
    before_update=_validate_pair,
)


def _validate_rental(store: Store, values: Record) -> None:
    pair = store.get("skate_pairs", int(values["pair_id"]))
    if pair["condition"] == "damaged":
        raise ConflictError(f"pair {pair['label']!r} is damaged and cannot be rented")
    if pair["status"] != "available":
        raise ConflictError(f"pair {pair['label']!r} is {pair['status']}, not available")
    values["deposit_cents"] = deposit_for(str(pair["condition"]))


RENTAL_SPEC = Spec(
    table="rentals",
    fields=(
        Field("pair_id", "int", immutable=True),
        Field("customer_name", max_length=80),
        Field("deposit_cents", "int", required=False, default=0, minimum=0),
        Field("rented_at", "ts"),
        Field("due_at", "ts"),
        Field("returned_at", "ts", required=False),
        Field("late_fee_cents", "int", default=0, minimum=0),
        Field("damage_fee_cents", "int", default=0, minimum=0),
        Field("status", default="out", choices=("out", "returned")),
    ),
    status_field="status",
    transitions={"out": ("returned",), "returned": ()},
    before_create=_validate_rental,
)

SPECS = {PAIR_SPEC.table: PAIR_SPEC, RENTAL_SPEC.table: RENTAL_SPEC}


def add_pair(ctx: Context, args: Args) -> Record:
    return ctx.store.create("skate_pairs", pick(args, ("label", "size_eu", "condition")))


def list_pairs(ctx: Context, args: Args) -> list[Record]:
    where: dict[str, object] = {}
    if "size_eu" in args:
        where["size_eu"] = check_size_eu(float(args["size_eu"]))
    if "status" in args:
        where["status"] = args["status"]
    return ctx.store.list("skate_pairs", where=where, order="label")


def recommend(ctx: Context, args: Args) -> Record:
    size = recommend_size_eu(float(require(args, "foot_mm")))
    available = ctx.store.list(
        "skate_pairs", where={"size_eu": size, "status": "available"}, order="label"
    )
    return {"recommended_size_eu": size, "available": available}


def rent(ctx: Context, args: Args) -> Record:
    rented_at = args.get("rented_at") or now_text()
    due = args.get("due_at") or _default_due(rented_at)
    rental = ctx.store.create(
        "rentals",
        {
            "pair_id": require(args, "pair_id"),
            "customer_name": require(args, "customer_name"),
            "rented_at": rented_at,
            "due_at": due,
        },
    )
    ctx.store.transition("skate_pairs", int(rental["pair_id"]), "rented")
    return rental


def _default_due(rented_at: str) -> str:
    from rinkline.dates import format_ts

    return format_ts(add_minutes(parse_ts(rented_at, "rented_at"), RENTAL_HOURS * 60))


def return_pair(ctx: Context, args: Args) -> Record:
    rental = ctx.store.get("rentals", require_int(args, "id"))
    if rental["status"] != "out":
        raise ConflictError(f"rental #{rental['id']} was already returned")
    returned_at = args.get("returned_at") or now_text()
    damage_fee = int(args.get("damage_fee_cents", "0"))
    if damage_fee < 0:
        raise ValidationError("damage_fee_cents must be >= 0")
    updated = ctx.store.transition(
        "rentals",
        int(rental["id"]),
        "returned",
        {
            "returned_at": returned_at,
            "late_fee_cents": late_fee_cents(str(rental["due_at"]), returned_at),
            "damage_fee_cents": damage_fee,
        },
    )
    pair_status = "maintenance" if damage_fee > 0 else "available"
    pair_changes: dict[str, object] = {"status": pair_status}
    if damage_fee > 0:
        pair_changes["condition"] = "damaged"
    # Direct update: rented -> maintenance/available are both legal moves.
    ctx.store.update("skate_pairs", int(rental["pair_id"]), pair_changes)
    return updated


def retire_pair(ctx: Context, args: Args) -> Record:
    return ctx.store.transition("skate_pairs", require_int(args, "id"), "retired")


COMMANDS = (
    Command(
        "rentals add-pair",
        "Add a skate pair to stock.",
        add_pair,
        ("label", "size_eu", "condition"),
    ),
    Command("rentals list", "List skate pairs.", list_pairs, ("size_eu", "status")),
    Command("rentals recommend", "Recommend a size from foot length.", recommend, ("foot_mm",)),
    Command("rentals rent", "Rent a pair out.", rent, ("pair_id", "customer_name", "due_at")),
    Command(
        "rentals return",
        "Return a pair; late/damage fees apply.",
        return_pair,
        ("id", "returned_at", "damage_fee_cents"),
    ),
    Command("rentals retire", "Retire a pair permanently.", retire_pair, ("id",)),
)
