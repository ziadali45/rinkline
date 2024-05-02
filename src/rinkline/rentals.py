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

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.skate_fitting import (
    check_size_eu,
    late_fee_cents,
    recommend_size_eu,
    rent,
    return_pair,
)
from rinkline.store import Field, Record, Spec, Store, money, ref, stamp, status, text

__all__ = [
    "check_size_eu",
    "late_fee_cents",
    "recommend_size_eu",
    "rent",
    "return_pair",
]

DEPOSIT_BY_CONDITION = {"excellent": 2000, "good": 1500, "worn": 2500, "damaged": 0}


def deposit_for(condition: str) -> int:
    try:
        return DEPOSIT_BY_CONDITION[condition]
    except KeyError:
        raise ValidationError(f"unknown condition {condition!r}") from None


def _validate_pair(_store: Store, values: Record) -> None:
    values["size_eu"] = check_size_eu(float(values["size_eu"]))


PAIR_SPEC = Spec(
    table="skate_pairs",
    fields=(
        text("label", 40),
        Field("size_eu", "float"),
        text("condition", default="good", choices=tuple(DEPOSIT_BY_CONDITION)),
        status("available", ("available", "rented", "maintenance", "retired")),
    ),
    unique=("label",),
    transitions={
        "available": ("rented", "maintenance", "retired"),
        "rented": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
    validate=_validate_pair,
)


def _validate_rental(store: Store, values: Record) -> None:
    pair = store.get("skate_pairs", int(values["pair_id"]))
    if pair["condition"] == "damaged":
        raise ConflictError(f"pair {pair['label']!r} is damaged and cannot be rented")
    if pair["status"] != "available":
        raise ConflictError(f"pair {pair['label']!r} is {pair['status']}, not available")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["rented_at"])):
        raise ValidationError("due_at must be after rented_at")
    values["deposit_cents"] = deposit_for(str(pair["condition"]))


RENTAL_SPEC = Spec(
    table="rentals",
    fields=(
        ref("pair_id"),
        text("customer_name"),
        money("deposit_cents", default=0),
        stamp("rented_at"),
        stamp("due_at"),
        stamp("returned_at", required=False),
        money("late_fee_cents", default=0),
        money("damage_fee_cents", default=0),
        status("out", ("out", "returned")),
    ),
    transitions={"out": ("returned",)},
    before_create=_validate_rental,
)

SPECS = {PAIR_SPEC.table: PAIR_SPEC, RENTAL_SPEC.table: RENTAL_SPEC}

add_pair = commands.creator("skate_pairs", ("label", "size_eu", "condition"))
retire_pair = commands.transitioner("skate_pairs", "retired")


@commands.options("size_eu", "status")
def list_pairs(ctx: commands.Context, args: commands.Args) -> list[Record]:
    where: dict[str, object] = {}
    if "size_eu" in args:
        where["size_eu"] = check_size_eu(float(args["size_eu"]))
    if "status" in args:
        where["status"] = args["status"]
    return ctx.store.list("skate_pairs", where=where, order="label")


@commands.options("foot_mm")
def recommend(ctx: commands.Context, args: commands.Args) -> Record:
    size = recommend_size_eu(float(commands.require(args, "foot_mm")))
    available = ctx.store.list(
        "skate_pairs", where={"size_eu": size, "status": "available"}, order="label"
    )
    return {"recommended_size_eu": size, "available": available}


COMMANDS = (
    commands.cmd("rentals add-pair", "Add a skate pair to stock.", add_pair),
    commands.cmd("rentals list", "List skate pairs.", list_pairs),
    commands.cmd("rentals recommend", "Recommend a size from foot length.", recommend),
    commands.cmd("rentals retire", "Retire a pair permanently.", retire_pair),
)
