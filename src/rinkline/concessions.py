"""Concessions: stock, sales, expiry, and write-offs.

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
"""

from __future__ import annotations

from rinkline.commands import Args, Command, Context, creator, lister, require_int
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

CATEGORIES = ("hot_food", "cold_food", "snack", "drink")
PAYMENTS = ("cash", "card", "gift_card")
MAX_SALE_QUANTITY = 100


def margin_basis_points(price_cents: int, cost_cents: int) -> int:
    """Gross margin as basis points of price; negative means sold at a loss."""
    if price_cents <= 0:
        raise ValidationError("price_cents must be positive to compute margin")
    return round((price_cents - cost_cents) * 10_000 / price_cents)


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
    status_field="status",
    transitions={
        "active": ("discontinued", "written_off"),
        "discontinued": ("active", "written_off"),
        "written_off": (),
    },
    before_create=_validate_item,
    before_update=_validate_item,
)


def _validate_sale(store: Store, values: Record) -> None:
    item = store.get("concession_items", int(values["item_id"]))
    if item["status"] != "active":
        raise ConflictError(f"item {item['sku']!r} is {item['status']}")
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
    status_field="status",
    transitions={"completed": ("refunded",), "refunded": ()},
    before_create=_validate_sale,
)

SPECS = {ITEM_SPEC.table: ITEM_SPEC, SALE_SPEC.table: SALE_SPEC}


def _enrich_item(_ctx: Context, item: Record) -> None:
    item["margin_basis_points"] = margin_basis_points(
        int(item["price_cents"]), int(item["cost_cents"])
    )
    item["below_cost"] = int(item["price_cents"]) <= int(item["cost_cents"])
    item["stock_value_cents"] = int(item["stock"]) * int(item["cost_cents"])


add_item = creator(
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
list_items = lister(
    "concession_items", order="sku", filters=("category", "status"), enrich=_enrich_item
)
list_sales = lister("concession_sales", order="sold_at", int_filters=("item_id",))


def sell(ctx: Context, args: Args) -> Record:
    """Record a sale and decrement stock in one transaction."""
    with ctx.store.transaction():
        sale = ctx.store.create(
            "concession_sales",
            {
                "item_id": require_int(args, "item_id"),
                "quantity": require_int(args, "quantity"),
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


def restock(ctx: Context, args: Args) -> Record:
    item = ctx.store.get("concession_items", require_int(args, "id"))
    quantity = require_int(args, "quantity")
    if quantity < 1:
        raise ValidationError("restock quantity must be at least 1")
    changes: dict[str, object] = {"stock": int(item["stock"]) + quantity}
    if "expires_at" in args:
        changes["expires_at"] = args["expires_at"]
    return ctx.store.update("concession_items", int(item["id"]), changes)


def low_stock(ctx: Context, _args: Args) -> list[Record]:
    rows = []
    for item in ctx.store.list("concession_items", where={"status": "active"}, order="sku"):
        if int(item["stock"]) <= int(item["reorder_level"]):
            _enrich_item(ctx, item)
            item["shortfall"] = int(item["reorder_level"]) - int(item["stock"]) + 1
            rows.append(item)
    return rows


def write_off_expired(ctx: Context, args: Args) -> list[Record]:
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


COMMANDS = (
    Command(
        "concessions add",
        "Add a concession item.",
        add_item,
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
    ),
    Command(
        "concessions list",
        "List items with margin and stock value.",
        list_items,
        ("category", "status"),
    ),
    Command(
        "concessions sell",
        "Sell units; stock decrements atomically.",
        sell,
        ("item_id", "quantity", "sold_at", "payment"),
    ),
    Command(
        "concessions restock", "Add stock to an item.", restock, ("id", "quantity", "expires_at")
    ),
    Command("concessions low-stock", "Items at or under reorder level.", low_stock),
    Command(
        "concessions write-off", "Write off expired stock as of a date.", write_off_expired, ("at",)
    ),
    Command("concessions sales", "List recorded sales.", list_sales, ("item_id",)),
)
