"""Pro shop: retail stock, sales, warranties, and margin honesty.

The ``proshop_items``/``proshop_sales`` tables shipped in migration
42 before this slice existed; this module is their first owner.

Rules unique to this slice:
- An item prices above its cost, always: a pro shop that sells at a
  loss by typo finds out at the till, not at stocktake. Reprcing
  keeps the same floor. Margin is reported in basis points of the
  selling price, in exact integer cents throughout.
- Sized goods (skates, helmets, gloves) must carry a size label;
  a shelf of unlabelled helmets is how the wrong one gets sold.
- A sale decrements stock in the same transaction that records it,
  refuses to oversell, and stamps ``warranty_until`` by calendar
  months from the explicit sale date. The operator never types a
  total or a warranty date.
- Refunding restocks only while the item is still active; a retired
  line's returns go to the back room, not back on the shelf count.
- Cost is commercially sensitive: catalogue reads strip
  ``cost_cents`` below manager, and the margin summary and the
  customer-named sales list are manager-only.
"""

from __future__ import annotations

import calendar
from datetime import datetime

from rinkline import commands
from rinkline.concessions_reports import margin_basis_points, weighted_average_cost
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.permissions import ROLE_RANK
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

CATEGORIES = ("skates", "sticks", "helmets", "gloves", "pads", "apparel", "accessories")
SIZED_CATEGORIES = ("skates", "helmets", "gloves")
MAX_WARRANTY_MONTHS = 60
LOW_STOCK_FALLBACK = 2


def add_months(moment: datetime, months: int) -> datetime:
    """Calendar-month addition, clamping the day at month end."""
    if months < 0:
        raise ValidationError(f"months must be >= 0: {months}")
    month_index = moment.month - 1 + months
    year = moment.year + month_index // 12
    month = month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def warranty_until(sold_at: str, warranty_months: int) -> str | None:
    """Warranty end stamp for a sale, or None when there is none."""
    if warranty_months <= 0:
        return None
    return format_ts(add_months(parse_ts(sold_at, "sold_at"), warranty_months))


def _validate_item(_store: Store, values: Record) -> None:
    if int(values["price_cents"]) <= int(values["cost_cents"]):
        raise ValidationError(
            f"price_cents {values['price_cents']} must exceed cost_cents {values['cost_cents']}"
        )
    if values["category"] in SIZED_CATEGORIES and not str(values["size_label"]).strip():
        raise ValidationError(f"{values['category']} need a size_label")
    if int(values["warranty_months"]) > MAX_WARRANTY_MONTHS:
        raise ValidationError(f"warranty_months may not pass {MAX_WARRANTY_MONTHS}")


def _validate_sale(store: Store, values: Record) -> None:
    item = store.get("proshop_items", int(values["item_id"]))
    if item["status"] != "active":
        raise ConflictError(f"pro shop item #{item['id']} is {item['status']}, not sellable")
    quantity = int(values["quantity"])
    if quantity > int(item["stock"]):
        raise ConflictError(
            f"only {item['stock']} x {item['sku']!r} in stock, cannot sell {quantity}"
        )
    values["total_cents"] = int(item["price_cents"]) * quantity
    values["warranty_until"] = warranty_until(str(values["sold_at"]), int(item["warranty_months"]))


ITEM_SPEC = Spec(
    table="proshop_items",
    fields=(
        text("sku", 40),
        text("name"),
        text("category", choices=CATEGORIES),
        text("size_label", 20, required=False, default=""),
        money("price_cents"),
        money("cost_cents"),
        count("stock", maximum=100_000, default=0),
        count("reorder_level", maximum=10_000, default=0),
        count("warranty_months", maximum=MAX_WARRANTY_MONTHS, default=0),
        status("active", ("active", "retired")),
    ),
    unique=("sku",),
    transitions={"active": ("retired",)},
    validate=_validate_item,
)

SALE_SPEC = Spec(
    table="proshop_sales",
    fields=(
        ref("item_id"),
        text("customer_name"),
        count("quantity", minimum=1, maximum=100),
        money("total_cents", default=0),
        stamp("sold_at"),
        stamp("warranty_until", required=False),
        status("completed", ("completed", "refunded")),
    ),
    transitions={"completed": ("refunded",)},
    before_create=_validate_sale,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, SALE_SPEC)}


def _strip_cost(ctx: commands.Context, row: Record) -> Record:
    """Catalogue reads hide cost below manager; margin is sensitive."""
    if ROLE_RANK[ctx.actor.role] < ROLE_RANK["manager"]:
        row.pop("cost_cents", None)
    else:
        row["margin_basis_points"] = margin_basis_points(
            int(row["price_cents"]), int(row["cost_cents"])
        )
    return row


add_item = commands.creator(
    "proshop_items",
    (
        "sku",
        "name",
        "category",
        "size_label",
        "price_cents",
        "cost_cents",
        "stock",
        "reorder_level",
        "warranty_months",
    ),
)
list_sales = commands.lister(
    "proshop_sales", order="sold_at", filters=("status",), int_filters=("item_id",)
)
retire_item = commands.transitioner("proshop_items", "retired")


@commands.options("category", "status")
def list_items(ctx: commands.Context, args: commands.Args) -> list[Record]:
    rows = ctx.store.list(
        "proshop_items",
        where=commands.filters_from(args, ("category", "status")),
        order="sku",
    )
    return [_strip_cost(ctx, row) for row in rows]


@commands.options("id")
def show_item(ctx: commands.Context, args: commands.Args) -> Record:
    return _strip_cost(ctx, ctx.store.get("proshop_items", commands.require_int(args, "id")))


@commands.options("item_id", "customer_name", "quantity", "sold_at")
def sell(ctx: commands.Context, args: commands.Args) -> Record:
    """Sell units; stock decrements in the same transaction."""
    with ctx.store.transaction():
        sale = ctx.store.create(
            "proshop_sales",
            {
                "item_id": commands.require_int(args, "item_id"),
                "customer_name": commands.require(args, "customer_name"),
                "quantity": commands.optional_int(args, "quantity", 1),
                "sold_at": commands.require(args, "sold_at"),
            },
        )
        item = ctx.store.get("proshop_items", int(sale["item_id"]))
        ctx.store.update(
            "proshop_items",
            int(item["id"]),
            {"stock": int(item["stock"]) - int(sale["quantity"])},
        )
    sale["stock_after"] = int(item["stock"]) - int(sale["quantity"])
    return sale


@commands.options("id", "at")
def refund_sale(ctx: commands.Context, args: commands.Args) -> Record:
    """Refund a sale; restock only while the line is still active."""
    sale = commands.get_guarded(
        ctx, "proshop_sales", args, ("completed",), "sale #{id} is already {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(sale["sold_at"])):
        raise ValidationError("refund date is before the sale")
    item = ctx.store.get("proshop_items", int(sale["item_id"]))
    restock = item["status"] == "active"
    with ctx.store.transaction():
        updated = ctx.store.transition("proshop_sales", int(sale["id"]), "refunded")
        if restock:
            ctx.store.update(
                "proshop_items",
                int(item["id"]),
                {"stock": int(item["stock"]) + int(sale["quantity"])},
            )
    updated["refund_cents"] = int(sale["total_cents"])
    updated["restocked"] = restock
    return updated


@commands.options("id", "quantity", "unit_cost_cents")
def restock_item(ctx: commands.Context, args: commands.Args) -> Record:
    """Receive stock; unit cost blends by weighted average."""
    item = commands.get_guarded(
        ctx, "proshop_items", args, ("active",), "item #{id} is {status}; cannot restock"
    )
    quantity = commands.require_int(args, "quantity")
    if quantity < 1:
        raise ValidationError("restock quantity must be at least 1")
    unit_cost = commands.optional_int(args, "unit_cost_cents", int(item["cost_cents"]))
    if unit_cost < 0:
        raise ValidationError("unit_cost_cents must be >= 0")
    blended = weighted_average_cost(
        int(item["stock"]), int(item["cost_cents"]), quantity, unit_cost
    )
    if blended >= int(item["price_cents"]):
        raise ValidationError(
            f"blended cost {blended} would pass the {item['price_cents']} price; reprice first"
        )
    updated = ctx.store.update(
        "proshop_items",
        int(item["id"]),
        {"stock": int(item["stock"]) + quantity, "cost_cents": blended},
    )
    return _strip_cost(ctx, updated)


@commands.options("id", "price_cents")
def reprice_item(ctx: commands.Context, args: commands.Args) -> Record:
    item = ctx.store.get("proshop_items", commands.require_int(args, "id"))
    price = commands.require_int(args, "price_cents")
    updated = ctx.store.update("proshop_items", int(item["id"]), {"price_cents": price})
    updated["previous_price_cents"] = item["price_cents"]
    return _strip_cost(ctx, updated)


@commands.options()
def low_stock(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Active items at or under their reorder level (fallback 2)."""
    rows: list[Record] = []
    for row in ctx.store.list("proshop_items", where={"status": "active"}, order="sku"):
        level = int(row["reorder_level"]) or LOW_STOCK_FALLBACK
        if int(row["stock"]) <= level:
            row["reorder_level_effective"] = level
            row["shortfall"] = level - int(row["stock"])
            rows.append(_strip_cost(ctx, row))
    return rows


@commands.options("id", "at")
def warranty_check(ctx: commands.Context, args: commands.Args) -> Record:
    """Is this sale inside warranty at an explicit date?"""
    sale = ctx.store.get("proshop_sales", commands.require_int(args, "id"))
    at = commands.require_date(args, "at")
    until = sale["warranty_until"]
    in_warranty = bool(until) and sale["status"] == "completed" and at <= parse_ts(str(until))
    return {
        "sale_id": sale["id"],
        "status": sale["status"],
        "warranty_until": until,
        "in_warranty": in_warranty,
        "days_left": (parse_ts(str(until)) - at).days if until and in_warranty else 0,
    }


@commands.options("from", "to")
def sales_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Revenue and units by category over a window (manager)."""
    start, end = commands.date_window(args)
    items = {int(row["id"]): row for row in ctx.store.list("proshop_items")}
    by_category: dict[str, Record] = {}
    revenue = 0
    refunded = 0
    for sale in ctx.store.list("proshop_sales", order="sold_at"):
        if not start <= parse_ts(str(sale["sold_at"])) < end:
            continue
        if sale["status"] == "refunded":
            refunded += int(sale["total_cents"])
            continue
        category = str(items[int(sale["item_id"])]["category"])
        bucket = by_category.setdefault(category, {"sales": 0, "units": 0, "revenue_cents": 0})
        bucket["sales"] += 1
        bucket["units"] += int(sale["quantity"])
        bucket["revenue_cents"] += int(sale["total_cents"])
        revenue += int(sale["total_cents"])
    stock_value = sum(
        int(row["stock"]) * int(row["cost_cents"])
        for row in items.values()
        if row["status"] == "active"
    )
    return {
        "by_category": by_category,
        "revenue_cents": revenue,
        "refunded_cents": refunded,
        "stock_at_cost_cents": stock_value,
    }


COMMANDS = (
    commands.cmd("proshop add", "Add a retail item (manager).", add_item),
    commands.cmd("proshop list", "List items; cost hidden below manager.", list_items),
    commands.cmd("proshop show", "Show one item; cost hidden below manager.", show_item),
    commands.cmd("proshop sell", "Sell units; stock decrements atomically.", sell),
    commands.cmd("proshop sales", "List sales (names sensitive, manager).", list_sales),
    commands.cmd("proshop refund", "Refund a sale; restock if active.", refund_sale),
    commands.cmd("proshop restock", "Receive stock; cost blends.", restock_item),
    commands.cmd("proshop price", "Reprice an item above cost (manager).", reprice_item),
    commands.cmd("proshop retire", "Retire an item line (manager).", retire_item),
    commands.cmd("proshop low-stock", "Items at or under reorder level.", low_stock),
    commands.cmd("proshop warranty", "Check a sale's warranty at a date.", warranty_check),
    commands.cmd("proshop summary", "Revenue by category (manager).", sales_summary),
)
