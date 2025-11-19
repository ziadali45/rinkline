"""Domain layer for proshop: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

import calendar
from datetime import datetime

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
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
