"""Concession reporting: margin maths, low stock, write-offs, summaries.

Split from ``concessions`` so the read/report side (and the cost
blending arithmetic it shares with receiving) is one reviewable unit.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record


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


def enrich_item(_ctx: commands.Context, item: Record) -> None:
    item["margin_basis_points"] = margin_basis_points(
        int(item["price_cents"]), int(item["cost_cents"])
    )
    item["below_cost"] = int(item["price_cents"]) <= int(item["cost_cents"])
    item["stock_value_cents"] = int(item["stock"]) * int(item["cost_cents"])


@commands.options()
def low_stock(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    rows = []
    for item in ctx.store.list("concession_items", where={"status": "active"}, order="sku"):
        if int(item["stock"]) <= int(item["reorder_level"]):
            enrich_item(ctx, item)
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
    """Window totals by category and payment; margin is an estimate.

    Aggregated in SQL over the inclusive ``[from, to]`` window this
    report has always used: identifiers are literals in this
    module, every value (status, both bounds) is a bound
    parameter, and no sale row is loaded to be summed in Python.
    Categories and payments with no sale stay absent, as before.
    """
    start, end = commands.date_window(args)
    bounds = ("completed", format_ts(start), format_ts(end))
    where = "s.status = ? AND s.sold_at >= ? AND s.sold_at <= ?"
    totals = ctx.conn.execute(
        "SELECT COALESCE(SUM(s.quantity), 0) AS units,"
        " COALESCE(SUM(s.total_cents), 0) AS gross_cents,"
        " COALESCE(SUM(s.quantity * (s.unit_price_cents - i.cost_cents)), 0)"
        " AS estimated_margin_cents"
        " FROM concession_sales s JOIN concession_items i ON i.id = s.item_id"
        f" WHERE {where}",
        bounds,
    ).fetchone()
    by_category: dict[str, Record] = {
        str(row["category"]): {"units": int(row["units"]), "gross_cents": int(row["gross"])}
        for row in ctx.conn.execute(
            "SELECT i.category AS category, SUM(s.quantity) AS units,"
            " SUM(s.total_cents) AS gross"
            " FROM concession_sales s JOIN concession_items i ON i.id = s.item_id"
            f" WHERE {where} GROUP BY i.category",
            bounds,
        )
    }
    by_payment: dict[str, int] = {
        str(row["payment"]): int(row["gross"])
        for row in ctx.conn.execute(
            "SELECT s.payment AS payment, SUM(s.total_cents) AS gross"
            f" FROM concession_sales s WHERE {where} GROUP BY s.payment",
            bounds,
        )
    }
    return {
        "from": args["from"],
        "to": args["to"],
        "units": int(totals["units"]),
        "gross_cents": int(totals["gross_cents"]),
        "estimated_margin_cents": int(totals["estimated_margin_cents"]),
        "by_category": by_category,
        "by_payment_cents": by_payment,
    }
