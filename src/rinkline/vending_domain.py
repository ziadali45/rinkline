"""Domain layer for vending.

Constants and rules: stock thresholds, machine and sale validators, and specs.

Split from ``vending`` so the declarative half reads separately
from the service and CLI half; ``vending`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

MACHINE_KINDS = ("drinks", "snacks", "tape_and_laces", "mixed")
PAYMENT_KINDS = ("cash", "card", "contactless")
FAULT_KINDS = ("jam", "coin_mech", "card_reader", "cooling", "vandalism", "other")
LOW_STOCK_FRACTION = 4  # at or below a quarter of capacity is low


def is_low_stock(quantity: int, capacity: int) -> bool:
    """Low at or below a quarter of capacity, exact integer test."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    return quantity * LOW_STOCK_FRACTION <= capacity


def _validate_machine(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("machine code must not be blank")


def _validate_slot(store: Store, values: Record) -> None:
    if int(values["quantity"]) > int(values["capacity"]):
        raise ValidationError("slot quantity exceeds its capacity")
    for other in store.list("vending_slots", where={"machine_id": values["machine_id"]}):
        if other["id"] == values.get("id"):
            continue
        if other["slot_code"] == values["slot_code"]:
            raise ConflictError(f"machine already has slot {values['slot_code']}")


def _validate_sale(store: Store, values: Record) -> None:
    slot = store.get("vending_slots", int(values["slot_id"]))
    if int(values["machine_id"]) != int(slot["machine_id"]):
        raise ValidationError("sale machine does not own the slot")
    if int(values["price_cents"]) != int(slot["price_cents"]) and "id" not in values:
        raise ValidationError("sale price must be the slot price")


def cash_held_cents(store: Store, machine_id: int) -> int:
    """Cash sales minus cash already collected, exact cents."""
    sold = sum(
        int(row["price_cents"])
        for row in store.list("vending_sales", where={"machine_id": machine_id, "payment": "cash"})
    )
    collected = sum(
        int(row["cash_collected_cents"])
        for row in store.list("vending_refills", where={"machine_id": machine_id})
    )
    return sold - collected


def _validate_refill(store: Store, values: Record) -> None:
    if "id" in values:
        return
    held = cash_held_cents(store, int(values["machine_id"]))
    if int(values["cash_collected_cents"]) > held:
        raise ValidationError(f"cash collected exceeds the {held} cents in the box")


MACHINE_SPEC = Spec(
    table="vending_machines",
    fields=(
        text("code", max_length=20),
        text("location", max_length=60),
        text("kind", choices=MACHINE_KINDS),
        status("in_service", ("in_service", "fault", "out_of_service", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("fault", "out_of_service", "retired"),
        "fault": ("in_service", "out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_machine,
)

SLOT_SPEC = Spec(
    table="vending_slots",
    fields=(
        ref("machine_id"),
        text("slot_code", max_length=10),
        text("product", max_length=60),
        count("capacity", minimum=1, maximum=1_000),
        count("quantity", maximum=1_000, default=0),
        money("price_cents"),
        status("active", ("active", "disabled")),
    ),
    transitions={"active": ("disabled",), "disabled": ("active",)},
    validate=_validate_slot,
)

SALE_SPEC = Spec(
    table="vending_sales",
    fields=(
        ref("machine_id"),
        ref("slot_id"),
        stamp("sold_at"),
        text("product", max_length=60),
        money("price_cents"),
        text("payment", choices=PAYMENT_KINDS),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_sale,
)

REFILL_SPEC = Spec(
    table="vending_refills",
    fields=(
        ref("machine_id"),
        stamp("refilled_at"),
        text("refilled_by", max_length=60),
        count("units_added", maximum=100_000, default=0),
        money("cash_collected_cents", default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_refill,
)

SPECS = {spec.table: spec for spec in (MACHINE_SPEC, SLOT_SPEC, SALE_SPEC, REFILL_SPEC)}
