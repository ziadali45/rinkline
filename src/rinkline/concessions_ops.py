"""Concession operations: what happens at the till and on delivery.

The sales handlers (sell, refund, restock, receive) moved here from
``concessions`` so that module keeps items, suppliers, and pricing.
Group catering orders live in ``catering``; this module owns stock
moving across the counter, atomically with the sale that caused it.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.concessions_reports import weighted_average_cost
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec

SPECS: dict[str, Spec] = {}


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


COMMANDS = (
    commands.cmd("concessions sell", "Sell units; stock decrements atomically.", sell),
    commands.cmd("concessions refund", "Refund a sale; restock if sellable.", refund_sale),
    commands.cmd("concessions restock", "Add stock to an item.", restock),
    commands.cmd("concessions receive", "Receive a delivery; cost blends.", receive_order),
)
