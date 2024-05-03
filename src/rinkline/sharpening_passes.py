"""Sharpening bench completion and prepaid sharpening passes.

Ready, collect, cancel, overdue, queue, and revenue moved here
from ``sharpening`` so that module keeps order intake and pricing;
this module owns finishing work and passes bought in advance.

Pass rules unique to this slice:
- Passes come in fixed bundles: 5 uses at 1000 cents each, 10 at
  900, 20 at 800, so the per-use price falls as commitment rises
  and every total is exact. Validity is 180 days for the 5-pass
  and 365 for the larger bundles, computed from purchase.
- Redeeming is a ledger row with the balance of uses after it,
  written in the same transaction as the pass decrement, so the
  pass history reconciles use by use. The last use exhausts it.
- Redemption after expiry, or on a refunded or exhausted pass, is
  refused at an explicit date; passes never quietly revive.
- Refunding an unused remainder pays back whole unused uses at
  the bundle's per-use price, manager only, and closes the pass.
  Customer names are personal data, so pass reads need an operator
  and the sales summary needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

# uses -> (per_use_cents, validity_days)
PASS_BUNDLES: dict[int, tuple[int, int]] = {
    5: (1_000, 180),
    10: (900, 365),
    20: (800, 365),
}


def refund_for(order: Record) -> int:
    """Deposit refund by how far the work got; ready orders: none."""
    deposit = int(order["deposit_cents"])
    if order["status"] in ("received",):
        return deposit
    if order["status"] == "in_progress":
        return deposit // 2
    return 0


def pass_terms(uses_total: int) -> tuple[int, int, int]:
    """Return (price_cents, per_use_cents, validity_days) for a bundle."""
    try:
        per_use, validity = PASS_BUNDLES[uses_total]
    except KeyError:
        bundles = ", ".join(str(uses) for uses in sorted(PASS_BUNDLES))
        raise ValidationError(f"passes come in {bundles} uses: {uses_total}") from None
    return per_use * uses_total, per_use, validity


def _validate_pass(_store: Store, values: Record) -> None:
    price, _per_use, validity = pass_terms(int(values["uses_total"]))
    values["price_cents"] = price
    # Fresh passes start full; redemptions move the balance later.
    if not values.get("id") and int(values.get("uses_left") or 0) == 0:
        values["uses_left"] = int(values["uses_total"])
    if not values.get("expires_at"):
        purchased = parse_ts(str(values["purchased_at"]), "purchased_at")
        values["expires_at"] = format_ts(purchased + timedelta(days=validity))


PASS_SPEC = Spec(
    table="sharpening_passes",
    fields=(
        text("customer_name"),
        count("uses_total", minimum=1, maximum=20),
        count("uses_left", maximum=20, default=0),
        money("price_cents", default=0),
        stamp("purchased_at"),
        stamp("expires_at", required=False),
        status("active", ("active", "exhausted", "expired", "refunded")),
    ),
    transitions={
        "active": ("exhausted", "expired", "refunded"),
    },
    before_create=_validate_pass,
)


def _validate_redemption(store: Store, values: Record) -> None:
    pass_row = store.get("sharpening_passes", int(values["pass_id"]))
    commands.guard_status(pass_row, ("active",), f"pass #{pass_row['id']} is {{status}}")
    if parse_ts(str(values["redeemed_at"])) > parse_ts(str(pass_row["expires_at"])):
        raise ConflictError(f"pass #{pass_row['id']} expired at {pass_row['expires_at']}")
    if int(pass_row["uses_left"]) < 1:
        raise ConflictError(f"pass #{pass_row['id']} has no uses left")
    values["uses_left_after"] = int(pass_row["uses_left"]) - 1


REDEMPTION_SPEC = Spec(
    table="sharpening_pass_redemptions",
    fields=(
        ref("pass_id"),
        stamp("redeemed_at"),
        count("uses_left_after", maximum=20),
        status("recorded", ("recorded",)),
    ),
    before_create=_validate_redemption,
)

SPECS = {spec.table: spec for spec in (PASS_SPEC, REDEMPTION_SPEC)}

list_passes = commands.lister("sharpening_passes", order="expires_at", filters=("status",))
show_pass = commands.shower("sharpening_passes")


@commands.options("uses_total")
def pass_quote(_ctx: commands.Context, args: commands.Args) -> Record:
    uses = commands.require_int(args, "uses_total")
    price, per_use, validity = pass_terms(uses)
    return {
        "uses_total": uses,
        "per_use_cents": per_use,
        "price_cents": price,
        "validity_days": validity,
        "saving_vs_single_cents": uses * 1_200 - price,
    }


@commands.options("customer_name", "uses_total", "purchased_at")
def buy_pass(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "sharpening_passes",
        {
            "customer_name": commands.require(args, "customer_name"),
            "uses_total": commands.require_int(args, "uses_total"),
            "purchased_at": commands.require(args, "purchased_at"),
        },
    )


@commands.options("id", "redeemed_at")
def redeem_pass(ctx: commands.Context, args: commands.Args) -> Record:
    """Spend one use, ledger row and decrement together."""
    pass_row = ctx.store.get("sharpening_passes", commands.require_int(args, "id"))
    with ctx.store.transaction():
        entry = ctx.store.create(
            "sharpening_pass_redemptions",
            {"pass_id": pass_row["id"], "redeemed_at": commands.require(args, "redeemed_at")},
        )
        left = int(entry["uses_left_after"])
        changes: dict[str, object] = {"uses_left": left}
        if left == 0:
            changes["status"] = "exhausted"
        ctx.store.update("sharpening_passes", int(pass_row["id"]), changes)
    entry["customer_name"] = pass_row["customer_name"]
    return entry


@commands.options("id", "at")
def refund_pass(ctx: commands.Context, args: commands.Args) -> Record:
    """Refund whole unused uses at the bundle per-use price."""
    pass_row = commands.get_guarded(
        ctx, "sharpening_passes", args, ("active",), "pass #{id} is {status}"
    )
    commands.require_date(args, "at")
    _price, per_use, _validity = pass_terms(int(pass_row["uses_total"]))
    refund = int(pass_row["uses_left"]) * per_use
    done = ctx.store.transition("sharpening_passes", int(pass_row["id"]), "refunded")
    done["refund_cents"] = refund
    done["uses_refunded"] = int(pass_row["uses_left"])
    return done


@commands.options("at")
def expire_passes(ctx: commands.Context, args: commands.Args) -> Record:
    at = commands.require_date(args, "at")
    expired_ids: list[int] = []
    forfeited_uses = 0
    with ctx.store.transaction():
        for pass_row in ctx.store.list("sharpening_passes", order="expires_at"):
            if pass_row["status"] != "active":
                continue
            if parse_ts(str(pass_row["expires_at"])) < at:
                ctx.store.transition("sharpening_passes", int(pass_row["id"]), "expired")
                expired_ids.append(int(pass_row["id"]))
                forfeited_uses += int(pass_row["uses_left"])
    return {
        "at": format_ts(at),
        "expired_ids": expired_ids,
        "expired": len(expired_ids),
        "forfeited_uses": forfeited_uses,
    }


@commands.options("from", "to")
def pass_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Pass sales and redemptions over an explicit window."""
    start, end = commands.date_window(args)
    bought = [
        row
        for row in ctx.store.list("sharpening_passes")
        if start <= parse_ts(str(row["purchased_at"])) < end
    ]
    redeemed = [
        row
        for row in ctx.store.list("sharpening_pass_redemptions")
        if start <= parse_ts(str(row["redeemed_at"])) < end
    ]
    active = [row for row in ctx.store.list("sharpening_passes") if row["status"] == "active"]
    return {
        "passes_sold": len(bought),
        "sales_cents": commands.total_cents(bought, "price_cents"),
        "uses_sold": sum(int(row["uses_total"]) for row in bought),
        "redemptions": len(redeemed),
        "active_passes": len(active),
        "uses_outstanding": sum(int(row["uses_left"]) for row in active),
    }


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


COMMANDS = (
    commands.cmd("sharpening ready", "Mark ready; balance due computed.", mark_ready),
    commands.cmd("sharpening collect", "Collect a ready order.", collect),
    commands.cmd("sharpening cancel", "Cancel; deposit refund by progress.", cancel),
    commands.cmd("sharpening overdue", "Orders past their promise.", overdue),
    commands.cmd("sharpening queue", "Bench queue counts and oldest wait.", queue),
    commands.cmd("sharpening revenue", "Collected revenue over a window (manager).", revenue),
    commands.cmd("sharpening pass-quote", "Pass bundle price and validity.", pass_quote),
    commands.cmd("sharpening pass-buy", "Buy a prepaid sharpening pass.", buy_pass),
    commands.cmd("sharpening pass-list", "List passes by expiry (names sensitive).", list_passes),
    commands.cmd("sharpening pass-show", "Show one sharpening pass.", show_pass),
    commands.cmd("sharpening pass-redeem", "Spend one pass use.", redeem_pass),
    commands.cmd("sharpening pass-refund", "Refund unused uses (manager).", refund_pass),
    commands.cmd("sharpening pass-expire", "Expire passes past validity.", expire_passes),
    commands.cmd("sharpening pass-summary", "Pass sales over a window (manager).", pass_summary),
)
