"""Sharpening bench completion: ready, collect, cancel, queue.

Split from ``sharpening_passes`` so that module keeps prepaid
passes; this module owns finishing bench work and its revenue.
Deposit refund arithmetic stays in ``sharpening_passes``.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sharpening_passes import refund_for
from rinkline.store import Record, Spec


@commands.options("id", "at")
def mark_ready(ctx: commands.Context, args: commands.Args) -> Record:
    order = commands.get_guarded(
        ctx, "sharpening_orders", args, ("in_progress",), "order #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(order["received_at"])):
        raise ValidationError("ready time is before the order was received")
    done = ctx.store.transition(
        "sharpening_orders", int(order["id"]), "ready", {"ready_at": format_ts(at)}
    )
    done["balance_due_cents"] = int(done["price_cents"]) - int(done["deposit_cents"])
    done["late"] = at > parse_ts(str(order["promised_at"]))
    return done


@commands.options("id", "at")
def collect(ctx: commands.Context, args: commands.Args) -> Record:
    order = commands.get_guarded(
        ctx, "sharpening_orders", args, ("ready",), "order #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(order["ready_at"])):
        raise ValidationError("collection is before the order was ready")
    done = ctx.store.transition(
        "sharpening_orders", int(order["id"]), "collected", {"collected_at": format_ts(at)}
    )
    done["balance_paid_cents"] = int(done["price_cents"]) - int(done["deposit_cents"])
    return done


@commands.options("id")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    order = ctx.store.get("sharpening_orders", commands.require_int(args, "id"))
    if order["status"] == "ready":
        raise ConflictError("a ready order cannot be cancelled; the work is done")
    refund = refund_for(order)
    done = ctx.store.transition(
        "sharpening_orders", int(order["id"]), "cancelled", {"refunded_cents": refund}
    )
    done["refund_cents"] = refund
    return done


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Unfinished orders whose promise has passed at an explicit date."""
    at = commands.require_date(args, "at")
    rows = []
    for order in ctx.store.list("sharpening_orders", order="promised_at"):
        if order["status"] in ("collected", "cancelled", "ready"):
            continue
        promised = parse_ts(str(order["promised_at"]))
        if promised < at:
            order["hours_overdue"] = round((at - promised).total_seconds() / 3600, 2)
            rows.append(order)
    return rows


@commands.options("at")
def queue(ctx: commands.Context, args: commands.Args) -> Record:
    """Bench queue at a date: counts per open status, oldest wait."""
    at = commands.require_date(args, "at")
    counts = {"received": 0, "in_progress": 0, "ready": 0}
    oldest_wait_hours = 0.0
    for order in ctx.store.list("sharpening_orders"):
        state = str(order["status"])
        if state not in counts:
            continue
        counts[state] += 1
        if state != "ready":
            waited = (at - parse_ts(str(order["received_at"]))).total_seconds() / 3600
            oldest_wait_hours = max(oldest_wait_hours, waited)
    return {
        "at": format_ts(at),
        "open_by_status": counts,
        "oldest_wait_hours": round(oldest_wait_hours, 2),
    }


@commands.options("from", "to")
def revenue(ctx: commands.Context, args: commands.Args) -> Record:
    """Collected revenue over a window, deposits and refunds split."""
    start, end = commands.date_window(args)
    collected = [row for row in ctx.store.list("sharpening_orders") if row["status"] == "collected"]
    in_window = [row for row in collected if start <= parse_ts(str(row["collected_at"])) < end]
    cancelled = [
        row
        for row in ctx.store.list("sharpening_orders")
        if row["status"] == "cancelled" and start <= parse_ts(str(row["received_at"])) < end
    ]
    return {
        "orders_collected": len(in_window),
        "revenue_cents": commands.total_cents(in_window, "price_cents"),
        "deposits_cents": commands.total_cents(in_window, "deposit_cents"),
        "refunded_cents": commands.total_cents(cancelled, "refunded_cents"),
    }


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("sharpening ready", "Mark ready; balance due computed.", mark_ready),
    commands.cmd("sharpening collect", "Collect a ready order.", collect),
    commands.cmd("sharpening cancel", "Cancel; deposit refund by progress.", cancel),
    commands.cmd("sharpening overdue", "Orders past their promise.", overdue),
    commands.cmd("sharpening queue", "Bench queue counts and oldest wait.", queue),
    commands.cmd("sharpening revenue", "Collected revenue over a window (manager).", revenue),
)
