"""Vending machines: slots, stock, and cash that must reconcile.

Rules unique to this slice:
- Price lives on the slot, never in the sale request. A sale
  records the slot's price at that moment, so repricing a slot
  does not rewrite yesterday's revenue.
- Stock is exact: a sale from an empty slot or a machine out of
  service is refused, and a refill that would pass slot capacity
  is refused rather than silently truncated to what fits.
- Cash collected on a refill cannot exceed cash sales recorded
  since the machine was installed minus cash already collected.
  Card sales never enter the cash box, so they never justify a
  collection.
- A fault takes the machine out of service until cleared; sales
  during a fault are impossible because the machine status gates
  every sale in the same transaction.
- Machine locations and slot prices are viewer-safe. Selling and
  reporting faults need an operator; machines, slots, refills with
  cash, and the revenue summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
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


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Machine kinds and payment kinds; viewer-safe."""
    return {
        "machine_kinds": list(MACHINE_KINDS),
        "payment_kinds": list(PAYMENT_KINDS),
        "fault_kinds": list(FAULT_KINDS),
    }


add_machine = commands.creator("vending_machines", ("code", "location", "kind"))
list_machines = commands.lister("vending_machines", order="code", filters=("kind", "status"))
add_slot = commands.creator(
    "vending_slots", ("machine_id", "slot_code", "product", "capacity", "quantity", "price_cents")
)
list_slots = commands.lister("vending_slots", order="slot_code", filters=("status",))


@commands.options("slot_id", "sold_at", "payment")
def sell(ctx: commands.Context, args: commands.Args) -> Record:
    """Sell one unit from a slot at the slot's own price."""
    slot = ctx.store.get("vending_slots", commands.require_int(args, "slot_id"))
    machine = ctx.store.get("vending_machines", int(slot["machine_id"]))
    if machine["status"] != "in_service":
        raise ConflictError(f"machine {machine['code']} is {machine['status']}")
    if slot["status"] != "active":
        raise ConflictError(f"slot {slot['slot_code']} is disabled")
    if int(slot["quantity"]) < 1:
        raise ConflictError(f"slot {slot['slot_code']} is empty")
    commands.require_date(args, "sold_at")
    with ctx.store.transaction():
        ctx.store.update("vending_slots", int(slot["id"]), {"quantity": int(slot["quantity"]) - 1})
        return ctx.store.create(
            "vending_sales",
            {
                "machine_id": machine["id"],
                "slot_id": slot["id"],
                "sold_at": args["sold_at"],
                "product": slot["product"],
                "price_cents": slot["price_cents"],
                "payment": commands.require(args, "payment"),
            },
        )


@commands.options("machine_id", "refilled_at", "cash_collected_cents", "slot_id", "units")
def refill(ctx: commands.Context, args: commands.Args) -> Record:
    """Refill one slot and collect cash, both exactly bounded."""
    machine = ctx.store.get("vending_machines", commands.require_int(args, "machine_id"))
    commands.require_date(args, "refilled_at")
    units = commands.optional_int(args, "units", 0)
    cash = commands.optional_int(args, "cash_collected_cents", 0)
    if units < 0 or cash < 0:
        raise ValidationError("units and cash_collected_cents must not be negative")
    with ctx.store.transaction():
        if units:
            slot = ctx.store.get("vending_slots", commands.require_int(args, "slot_id"))
            if int(slot["machine_id"]) != int(machine["id"]):
                raise ValidationError("slot does not belong to this machine")
            if int(slot["quantity"]) + units > int(slot["capacity"]):
                raise ValidationError(f"refill passes slot capacity {slot['capacity']}")
            ctx.store.update(
                "vending_slots", int(slot["id"]), {"quantity": int(slot["quantity"]) + units}
            )
        return ctx.store.create(
            "vending_refills",
            {
                "machine_id": machine["id"],
                "refilled_at": args["refilled_at"],
                "refilled_by": ctx.actor.name,
                "units_added": units,
                "cash_collected_cents": cash,
            },
        )


@commands.options("machine_id", "fault", "at")
def report_fault(ctx: commands.Context, args: commands.Args) -> Record:
    """Report a fault, taking the machine out of service at once."""
    fault = commands.require(args, "fault")
    if fault not in FAULT_KINDS:
        raise ValidationError(f"unknown fault {fault!r}")
    commands.require_date(args, "at")
    machine = ctx.store.get("vending_machines", commands.require_int(args, "machine_id"))
    done = ctx.store.transition("vending_machines", int(machine["id"]), "fault")
    done["fault"] = fault
    done["reported_at"] = args["at"]
    return done


@commands.options("machine_id", "at")
def clear_fault(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a fault and return the machine to service (manager)."""
    commands.require_date(args, "at")
    machine = ctx.store.get("vending_machines", commands.require_int(args, "machine_id"))
    return ctx.store.transition("vending_machines", int(machine["id"]), "in_service")


@commands.options()
def low_stock(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Active slots at or below a quarter full, emptiest first."""
    rows: list[Record] = []
    for slot in ctx.store.list("vending_slots", where={"status": "active"}):
        if is_low_stock(int(slot["quantity"]), int(slot["capacity"])):
            machine = ctx.store.get("vending_machines", int(slot["machine_id"]))
            rows.append(
                {
                    "machine": machine["code"],
                    "slot_code": slot["slot_code"],
                    "product": slot["product"],
                    "quantity": slot["quantity"],
                    "capacity": slot["capacity"],
                }
            )
    rows.sort(key=lambda row: (int(row["quantity"]), str(row["machine"])))
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Revenue by payment kind and cash still held (manager)."""
    sales = [
        row
        for row in commands.window_rows(ctx.store, "vending_sales", "sold_at", args)
        if row["status"] == "recorded"
    ]
    by_payment: dict[str, Record] = {}
    for row in sales:
        bucket = by_payment.setdefault(str(row["payment"]), {"sales": 0, "revenue_cents": 0})
        bucket["sales"] += 1
        bucket["revenue_cents"] += int(row["price_cents"])
    machines = ctx.store.list("vending_machines")
    return {
        "sales": len(sales),
        "revenue_cents": commands.total_cents(sales, "price_cents"),
        "by_payment": by_payment,
        "cash_held_cents": sum(cash_held_cents(ctx.store, int(row["id"])) for row in machines),
        "machines_in_service": sum(1 for row in machines if row["status"] == "in_service"),
        "machines_in_fault": sum(1 for row in machines if row["status"] == "fault"),
    }


COMMANDS = (
    commands.cmd("vending catalogue", "Machine and payment kinds.", catalogue),
    commands.cmd("vending machines", "List machines.", list_machines),
    commands.cmd("vending slots", "List slots and prices.", list_slots),
    commands.cmd("vending machine-add", "Add a machine (manager).", add_machine),
    commands.cmd("vending slot-add", "Add a slot (manager).", add_slot),
    commands.cmd("vending sell", "Sell one unit.", sell),
    commands.cmd("vending refill", "Refill and collect cash (manager).", refill),
    commands.cmd("vending fault", "Report a machine fault.", report_fault),
    commands.cmd("vending clear-fault", "Clear a fault (manager).", clear_fault),
    commands.cmd("vending low-stock", "Slots needing refill.", low_stock),
    commands.cmd("vending summary", "Vending revenue summary (manager).", summary),
)
