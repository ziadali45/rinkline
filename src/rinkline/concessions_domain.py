"""Domain layer for concessions: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.command_args import guard_status
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

CATEGORIES = ("hot_food", "cold_food", "snack", "drink")
PAYMENTS = ("cash", "card", "gift_card")
MAX_SALE_QUANTITY = 100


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
    guard_status(item, ("active",), f"item {item['sku']!r} is {{status}}")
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
        email(),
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
    guard_status(item, ("active",), f"item {item['sku']!r} is {{status}}")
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
