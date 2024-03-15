"""Concessions: stock, sales, suppliers, orders, refunds, write-offs.

Rules unique to this slice:
- Nothing sells past its expiry date, and nothing sells from an
  empty shelf: a sale that would take stock below zero is refused
  whole, never partially filled.
- Sale totals are quantity x the item's current price, frozen onto
  the sale row, so a later price change never rewrites history.
- Margin is reported in basis points of the selling price; an item
  priced at or below cost is flagged, because that is a typo or a
  leak, and either way a manager should see it.
- Expired stock is written off explicitly (quantity zeroed, status
  ``written_off``) so the shrinkage is in the audit trail, and the
  low-stock list is everything at or under its reorder level.
- Restocking by hand is for emergencies; real replenishment is a
  stock order against a supplier, checked against the supplier's
  minimum order, with the expected date derived from lead time.
  Receiving an order blends the unit cost into the item's cost as a
  stock-weighted average, so margin reporting stays honest when a
  supplier raises prices mid-season.
- A refunded sale restocks only when the item is still sellable:
  refunding an expired drink does not put it back on the shelf.
  Sales summaries group an explicit window by category and payment
  and estimate margin from current costs, labelled as an estimate.
  Supplier contacts are sensitive: supplier reads need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

CATEGORIES = ("hot_food", "cold_food", "snack", "drink")
PAYMENTS = ("cash", "card", "gift_card")
MAX_SALE_QUANTITY = 100
EMAIL_PATTERN = r"[^@\s]+@[^@\s]+\.[^@\s]+"


def margin_basis_points(price_cents: int, cost_cents: int) -> int:
    """Gross margin as basis points of price; negative means sold at a loss."""
    if price_cents <= 0:
        raise ValidationError("price_cents must be positive to compute margin")
    return round((price_cents - cost_cents) * 10_000 / price_cents)


def weighted_average_cost(stock: int, cost_cents: int, received: int, unit_cost_cents: int) -> int:
    """Stock-weighted unit cost after a delivery, rounded to the cent."""
    total_units = stock + received
    if total_units < 1:
        raise ValidationError("cannot average cost over zero units")
    return round((stock * cost_cents + received * unit_cost_cents) / total_units)


def _validate_item(_store: Store, values: Record) -> None:
    if int(values["price_cents"]) <= 0:
        raise ValidationError("price_cents must be positive")


ITEM_SPEC = Spec(
    table="concession_items",
    fields=(
        text("sku", 40, pattern=r"[A-Z0-9][A-Z0-9-]{2,39}"),
        text("name", 120),
        text("category", choices=CATEGORIES),
        money("price_cents", maximum=100_000),
        money("cost_cents", maximum=100_000),
        count("stock", maximum=100_000, default=0),
        count("reorder_level", maximum=10_000, default=0),
        stamp("expires_at", required=False),
        status("active", ("active", "discontinued", "written_off")),
    ),
    unique=("sku",),
    transitions={
        "active": ("discontinued", "written_off"),
        "discontinued": ("active", "written_off"),
    },
    validate=_validate_item,
)


def _validate_sale(store: Store, values: Record) -> None:
    item = store.get("concession_items", int(values["item_id"]))
    commands.guard_status(item, ("active",), f"item {item['sku']!r} is {{status}}")
    quantity = int(values["quantity"])
    if quantity > int(item["stock"]):
        raise ConflictError(
            f"only {item['stock']} x {item['sku']!r} in stock, cannot sell {quantity}"
        )
    if item["expires_at"] and parse_ts(str(values["sold_at"])) > parse_ts(str(item["expires_at"])):
        raise ConflictError(f"item {item['sku']!r} expired at {item['expires_at']}")
    values["unit_price_cents"] = int(item["price_cents"])
    values["total_cents"] = quantity * int(item["price_cents"])


SALE_SPEC = Spec(
    table="concession_sales",
    fields=(
        ref("item_id"),
        count("quantity", minimum=1, maximum=MAX_SALE_QUANTITY),
        money("unit_price_cents", default=0),
        money("total_cents", default=0),
        stamp("sold_at"),
        text("payment", choices=PAYMENTS, default="card"),
        status("completed", ("completed", "refunded")),
    ),
    transitions={"completed": ("refunded",)},
    before_create=_validate_sale,
)

SUPPLIER_SPEC = Spec(
    table="concession_suppliers",
    fields=(
        text("name", 120),
        text("contact_email", 120, pattern=EMAIL_PATTERN),
        count("lead_days", minimum=1, maximum=30),
        money("minimum_order_cents", default=0),
        status("active", ("active", "inactive")),
    ),
    unique=("name",),
    transitions={"active": ("inactive",), "inactive": ("active",)},
)


def _validate_order(store: Store, values: Record) -> None:
    item = store.get("concession_items", int(values["item_id"]))
    supplier = store.get("concession_suppliers", int(values["supplier_id"]))
    commands.guard_status(item, ("active",), f"item {item['sku']!r} is {{status}}")
    if supplier["status"] != "active":
        raise ConflictError(f"supplier {supplier['name']!r} is inactive")
    total = int(values["quantity"]) * int(values["unit_cost_cents"])
    if total < int(supplier["minimum_order_cents"]):
        raise ValidationError(
            f"order total {total} is below {supplier['name']!r} minimum "
            f"{supplier['minimum_order_cents']} cents"
        )
    values["total_cents"] = total
    ordered = parse_ts(str(values["ordered_at"]), "ordered_at")
    values["expected_at"] = format_ts(ordered + timedelta(days=int(supplier["lead_days"])))


ORDER_SPEC = Spec(
    table="stock_orders",
    fields=(
        ref("item_id"),
        ref("supplier_id"),
        count("quantity", minimum=1, maximum=100_000),
        money("unit_cost_cents", maximum=100_000),
        money("total_cents", default=0),
        stamp("ordered_at"),
        stamp("expected_at", required=False),
        stamp("received_at", required=False),
        status("ordered", ("ordered", "received", "cancelled")),
    ),
    transitions={"ordered": ("received", "cancelled")},
    before_create=_validate_order,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, SALE_SPEC, SUPPLIER_SPEC, ORDER_SPEC)}


def _enrich_item(_ctx: commands.Context, item: Record) -> None:
    item["margin_basis_points"] = margin_basis_points(
        int(item["price_cents"]), int(item["cost_cents"])
    )
    item["below_cost"] = int(item["price_cents"]) <= int(item["cost_cents"])
    item["stock_value_cents"] = int(item["stock"]) * int(item["cost_cents"])


add_item = commands.creator(
    "concession_items",
    (
        "sku",
        "name",
        "category",
        "price_cents",
        "cost_cents",
        "stock",
        "reorder_level",
        "expires_at",
    ),
)
list_items = commands.lister(
    "concession_items", order="sku", filters=("category", "status"), enrich=_enrich_item
)
list_sales = commands.lister("concession_sales", order="sold_at", int_filters=("item_id",))
add_supplier = commands.creator(
    "concession_suppliers", ("name", "contact_email", "lead_days", "minimum_order_cents")
)
list_suppliers = commands.lister("concession_suppliers", order="name", filters=("status",))
place_order = commands.creator(
    "stock_orders", ("item_id", "supplier_id", "quantity", "unit_cost_cents", "ordered_at")
)
list_orders = commands.lister(
    "stock_orders", order="expected_at", filters=("status",), int_filters=("item_id",)
)
cancel_order = commands.transitioner("stock_orders", "cancelled")


@commands.options("item_id", "quantity", "sold_at", "payment")
def sell(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a sale and decrement stock in one transaction."""
    with ctx.store.transaction():
        sale = ctx.store.create(
            "concession_sales",
            {
                "item_id": commands.require_int(args, "item_id"),
                "quantity": commands.require_int(args, "quantity"),
                "sold_at": args.get("sold_at", ""),
                "payment": args.get("payment", "card"),
            },
        )
        item = ctx.store.get("concession_items", int(sale["item_id"]))
        ctx.store.update(
            "concession_items",
            int(item["id"]),
            {"stock": int(item["stock"]) - int(sale["quantity"])},
        )
    return sale


@commands.options("id", "at")
def refund_sale(ctx: commands.Context, args: commands.Args) -> Record:
    """Refund a sale; restock only if the item is still sellable."""
    sale = commands.get_guarded(
        ctx, "concession_sales", args, ("completed",), "sale #{id} is already {status}"
    )
    at = commands.require_date(args, "at")
    item = ctx.store.get("concession_items", int(sale["item_id"]))
    sellable = item["status"] == "active" and not (
        item["expires_at"] and at > parse_ts(str(item["expires_at"]))
    )
    with ctx.store.transaction():
        updated = ctx.store.transition("concession_sales", int(sale["id"]), "refunded")
        if sellable:
            ctx.store.update(
                "concession_items",
                int(item["id"]),
                {"stock": int(item["stock"]) + int(sale["quantity"])},
            )
    updated["refund_cents"] = int(sale["total_cents"])
    updated["restocked"] = sellable
    return updated


@commands.options("id", "quantity", "expires_at")
def restock(ctx: commands.Context, args: commands.Args) -> Record:
    item = ctx.store.get("concession_items", commands.require_int(args, "id"))
    quantity = commands.require_int(args, "quantity")
    if quantity < 1:
        raise ValidationError("restock quantity must be at least 1")
    changes: dict[str, object] = {"stock": int(item["stock"]) + quantity}
    if "expires_at" in args:
        changes["expires_at"] = args["expires_at"]
    return ctx.store.update("concession_items", int(item["id"]), changes)


@commands.options("id", "received_at", "expires_at")
def receive_order(ctx: commands.Context, args: commands.Args) -> Record:
    """Receive a delivery: stock up, cost blended, order closed."""
    order = commands.get_guarded(
        ctx, "stock_orders", args, ("ordered",), "order #{id} is already {status}"
    )
    received_at = commands.require_date(args, "received_at")
    if received_at < parse_ts(str(order["ordered_at"])):
        raise ValidationError("received_at is before the order was placed")
    item = ctx.store.get("concession_items", int(order["item_id"]))
    blended = weighted_average_cost(
        int(item["stock"]),
        int(item["cost_cents"]),
        int(order["quantity"]),
        int(order["unit_cost_cents"]),
    )
    changes: dict[str, object] = {
        "stock": int(item["stock"]) + int(order["quantity"]),
        "cost_cents": blended,
    }
    if "expires_at" in args:
        changes["expires_at"] = args["expires_at"]
    with ctx.store.transaction():
        updated = ctx.store.transition(
            "stock_orders",
            int(order["id"]),
            "received",
            {"received_at": args["received_at"]},
        )
        ctx.store.update("concession_items", int(item["id"]), changes)
    updated["stock_after"] = changes["stock"]
    updated["blended_cost_cents"] = blended
    updated["late"] = received_at > parse_ts(str(order["expected_at"]))
    return updated


@commands.options()
def low_stock(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    rows = []
    for item in ctx.store.list("concession_items", where={"status": "active"}, order="sku"):
        if int(item["stock"]) <= int(item["reorder_level"]):
            _enrich_item(ctx, item)
            item["shortfall"] = int(item["reorder_level"]) - int(item["stock"]) + 1
            rows.append(item)
    return rows


@commands.options("at")
def write_off_expired(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Zero and retire every active item expired as of an explicit date."""
    at = parse_ts(args.get("at", ""), "at")
    written = []
    with ctx.store.transaction():
        for item in ctx.store.list("concession_items", where={"status": "active"}):
            if item["expires_at"] and parse_ts(str(item["expires_at"])) < at:
                updated = ctx.store.transition(
                    "concession_items", int(item["id"]), "written_off", {"stock": 0}
                )
                updated["written_off_units"] = int(item["stock"])
                updated["written_off_value_cents"] = int(item["stock"]) * int(item["cost_cents"])
                written.append(updated)
    return written


@commands.options("from", "to")
def sales_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Window totals by category and payment; margin is an estimate."""
    start, end = commands.date_window(args)
    items = {int(item["id"]): item for item in ctx.store.list("concession_items")}
    by_category: dict[str, Record] = {}
    by_payment: dict[str, int] = {}
    gross = 0
    units = 0
    estimated_margin = 0
    for sale in ctx.store.list("concession_sales", where={"status": "completed"}):
        sold_at = parse_ts(str(sale["sold_at"]))
        if not start <= sold_at <= end:
            continue
        item = items[int(sale["item_id"])]
        quantity = int(sale["quantity"])
        gross += int(sale["total_cents"])
        units += quantity
        estimated_margin += quantity * (int(sale["unit_price_cents"]) - int(item["cost_cents"]))
        bucket = by_category.setdefault(str(item["category"]), {"units": 0, "gross_cents": 0})
        bucket["units"] += quantity
        bucket["gross_cents"] += int(sale["total_cents"])
        payment = str(sale["payment"])
        by_payment[payment] = by_payment.get(payment, 0) + int(sale["total_cents"])
    return {
        "from": args["from"],
        "to": args["to"],
        "units": units,
        "gross_cents": gross,
        "estimated_margin_cents": estimated_margin,
        "by_category": by_category,
        "by_payment_cents": by_payment,
    }


COMMANDS = (
    commands.cmd("concessions add", "Add a concession item.", add_item),
    commands.cmd("concessions list", "List items with margin and stock value.", list_items),
    commands.cmd("concessions sell", "Sell units; stock decrements atomically.", sell),
    commands.cmd("concessions refund", "Refund a sale; restock if sellable.", refund_sale),
    commands.cmd("concessions restock", "Add stock to an item.", restock),
    commands.cmd("concessions low-stock", "Items at or under reorder level.", low_stock),
    commands.cmd(
        "concessions write-off", "Write off expired stock as of a date.", write_off_expired
    ),
    commands.cmd("concessions sales", "List recorded sales.", list_sales),
    commands.cmd("concessions supplier-add", "Register a supplier (manager).", add_supplier),
    commands.cmd("concessions suppliers", "List suppliers (contacts sensitive).", list_suppliers),
    commands.cmd("concessions order", "Place a stock order with a supplier.", place_order),
    commands.cmd("concessions orders", "List stock orders.", list_orders),
    commands.cmd("concessions receive", "Receive a delivery; cost blends.", receive_order),
    commands.cmd("concessions order-cancel", "Cancel an open stock order.", cancel_order),
    commands.cmd("concessions summary", "Sales summary over a window (manager).", sales_summary),
)
