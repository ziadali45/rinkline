"""Group catering orders: packages, deposits, and the kitchen list.

Catering rules unique to this slice:
- Packages price per guest in exact cents (snack 800, hot 1400,
  deluxe 2200) for 10-200 guests; the operator never types a total.
- An order needs 48 hours of lead time between the explicit booking
  date and the event, because hot food for forty is not improvised.
- The deposit is 30% of the total rounded up to the cent. Payments
  accumulate against the total and may never pass it.
- Cancelling 7+ days out refunds everything paid, 3-6 days refunds
  half (rounded down), and inside 3 days refunds nothing, because
  the food is already ordered. Fulfilment needs the event reached
  and the bill settled in full.
- Amending the guest count reprices total and deposit together and
  may not strand money already paid above the new total.
- Customer emails are sensitive: order reads and the revenue
  summary need a manager, while the package quote is viewer-safe.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.refunds import notice_refund_cents
from rinkline.store import Record, Spec, Store, count, email, money, stamp, status, text

CATERING_CENTS_PER_GUEST = {"snack": 800, "hot": 1_400, "deluxe": 2_200}
MIN_CATERING_GUESTS = 10
MAX_CATERING_GUESTS = 200
CATERING_LEAD_HOURS = 48
CATERING_DEPOSIT_FRACTION = 0.30


def catering_quote_cents(package: str, guests: int) -> tuple[int, int]:
    """Return (total_cents, deposit_cents) for a package and headcount."""
    try:
        per_guest = CATERING_CENTS_PER_GUEST[package]
    except KeyError:
        raise ValidationError(f"unknown catering package {package!r}") from None
    if not MIN_CATERING_GUESTS <= guests <= MAX_CATERING_GUESTS:
        raise ValidationError(
            f"catering guests must be {MIN_CATERING_GUESTS}-{MAX_CATERING_GUESTS}: {guests}"
        )
    total = per_guest * guests
    return total, math.ceil(total * CATERING_DEPOSIT_FRACTION)


def catering_refund_cents(paid_cents: int, event_at: str, cancelled_at: str) -> int:
    """Refund of money paid, by notice given before the event."""
    return notice_refund_cents(
        paid_cents, event_at, cancelled_at, full_notice_days=7, half_notice_days=3
    )


def _validate_catering(_store: Store, values: Record) -> None:
    total, deposit = catering_quote_cents(str(values["package"]), int(values["guests"]))
    values["total_cents"] = total
    values["deposit_cents"] = deposit
    if int(values["paid_cents"]) > total:
        raise ValidationError("paid_cents may not pass the catering total")


CATERING_SPEC = Spec(
    table="catering_orders",
    fields=(
        text("customer_name"),
        email(),
        stamp("event_at"),
        count("guests", minimum=MIN_CATERING_GUESTS, maximum=MAX_CATERING_GUESTS),
        text("package", choices=tuple(CATERING_CENTS_PER_GUEST)),
        money("total_cents", default=0),
        money("deposit_cents", default=0),
        money("paid_cents", default=0),
        status("booked", ("booked", "confirmed", "fulfilled", "cancelled")),
        text("dietary_notes", 300, required=False, default=""),
    ),
    transitions={
        "booked": ("confirmed", "cancelled"),
        "confirmed": ("fulfilled", "cancelled"),
    },
    validate=_validate_catering,
)

SPECS = {CATERING_SPEC.table: CATERING_SPEC}

list_catering = commands.lister("catering_orders", order="event_at", filters=("package", "status"))
show_catering = commands.shower("catering_orders")


@commands.options("package", "guests")
def catering_quote(_ctx: commands.Context, args: commands.Args) -> Record:
    package = commands.require(args, "package")
    guests = commands.require_int(args, "guests")
    total, deposit = catering_quote_cents(package, guests)
    return {
        "package": package,
        "guests": guests,
        "per_guest_cents": CATERING_CENTS_PER_GUEST[package],
        "total_cents": total,
        "deposit_cents": deposit,
        "balance_cents": total - deposit,
    }


@commands.options(
    "customer_name", "contact_email", "event_at", "guests", "package", "booked_at", "dietary_notes"
)
def book_catering(ctx: commands.Context, args: commands.Args) -> Record:
    """Book catering with an explicit booking date and 48h lead time."""
    booked_at = commands.require_date(args, "booked_at")
    event_at = parse_ts(commands.require(args, "event_at"), "event_at")
    if event_at < booked_at + timedelta(hours=CATERING_LEAD_HOURS):
        raise ValidationError(f"catering needs {CATERING_LEAD_HOURS} hours of lead time")
    return ctx.store.create(
        "catering_orders",
        {
            "customer_name": commands.require(args, "customer_name"),
            "contact_email": commands.require(args, "contact_email"),
            "event_at": format_ts(event_at),
            "guests": commands.require_int(args, "guests"),
            "package": commands.require(args, "package"),
            "dietary_notes": args.get("dietary_notes", ""),
        },
    )


@commands.options("id", "amount_cents", "at")
def pay_catering(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a payment; confirming once the deposit is covered."""
    order = commands.get_guarded(
        ctx, "catering_orders", args, ("booked", "confirmed"), "catering order #{id} is {status}"
    )
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "at")
    paid = int(order["paid_cents"]) + amount
    if paid > int(order["total_cents"]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {order['total_cents']} total"
        )
    changes: dict[str, object] = {"paid_cents": paid}
    if order["status"] == "booked" and paid >= int(order["deposit_cents"]):
        changes["status"] = "confirmed"
    updated = ctx.store.update("catering_orders", int(order["id"]), changes)
    updated["balance_cents"] = int(order["total_cents"]) - paid
    return updated


@commands.options("id", "cancelled_at")
def cancel_catering(ctx: commands.Context, args: commands.Args) -> Record:
    order = commands.get_guarded(
        ctx, "catering_orders", args, ("booked", "confirmed"), "catering order #{id} is {status}"
    )
    cancelled_at = commands.require(args, "cancelled_at")
    refund = catering_refund_cents(int(order["paid_cents"]), str(order["event_at"]), cancelled_at)
    done = ctx.store.transition("catering_orders", int(order["id"]), "cancelled")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(order["paid_cents"]) - refund
    return done


@commands.options("id", "at")
def fulfil_catering(ctx: commands.Context, args: commands.Args) -> Record:
    order = commands.get_guarded(
        ctx, "catering_orders", args, ("confirmed",), "catering order #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(order["event_at"])):
        raise ConflictError(f"catering event is at {order['event_at']}, not yet reached")
    owed = int(order["total_cents"]) - int(order["paid_cents"])
    if owed > 0:
        raise ConflictError(f"catering order #{order['id']} still owes {owed} cents")
    return ctx.store.transition("catering_orders", int(order["id"]), "fulfilled")


@commands.options("from", "to")
def catering_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Catering totals over an explicit event window, by package."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("catering_orders", order="event_at")
        if start <= parse_ts(str(row["event_at"])) < end
    ]
    by_package: dict[str, Record] = {}
    for row in rows:
        bucket = by_package.setdefault(
            str(row["package"]), {"orders": 0, "guests": 0, "total_cents": 0, "paid_cents": 0}
        )
        bucket["orders"] += 1
        bucket["guests"] += int(row["guests"])
        bucket["total_cents"] += int(row["total_cents"])
        bucket["paid_cents"] += int(row["paid_cents"])
    live = [row for row in rows if row["status"] != "cancelled"]
    return {
        "orders": len(rows),
        "by_status": commands.by_status(rows),
        "by_package": by_package,
        "booked_total_cents": commands.total_cents(live, "total_cents"),
        "collected_cents": commands.total_cents(live, "paid_cents"),
        "outstanding_cents": sum(int(row["total_cents"]) - int(row["paid_cents"]) for row in live),
    }


@commands.options("id", "guests", "at")
def amend_catering(ctx: commands.Context, args: commands.Args) -> Record:
    """Reprice an order for a new guest count, before the event."""
    order = commands.get_guarded(
        ctx, "catering_orders", args, ("booked", "confirmed"), "catering order #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(order["event_at"])):
        raise ConflictError(f"catering event was at {order['event_at']}; too late to amend")
    guests = commands.require_int(args, "guests")
    total, deposit = catering_quote_cents(str(order["package"]), guests)
    if int(order["paid_cents"]) > total:
        raise ValidationError(
            f"{order['paid_cents']} cents already paid passes the new {total} total"
        )
    updated = ctx.store.update(
        "catering_orders",
        int(order["id"]),
        {"guests": guests, "total_cents": total, "deposit_cents": deposit},
    )
    updated["balance_cents"] = total - int(order["paid_cents"])
    updated["deposit_covered"] = int(order["paid_cents"]) >= deposit
    return updated


@commands.options("from", "to")
def catering_due(ctx: commands.Context, args: commands.Args) -> Record:
    """Kitchen prep list: live orders in a window, guests by package."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("catering_orders", order="event_at")
        if row["status"] in ("booked", "confirmed")
        and start <= parse_ts(str(row["event_at"])) < end
    ]
    guests_by_package: dict[str, int] = {}
    dietary: list[Record] = []
    for row in rows:
        package = str(row["package"])
        guests_by_package[package] = guests_by_package.get(package, 0) + int(row["guests"])
        if str(row["dietary_notes"]).strip():
            dietary.append(
                {"id": row["id"], "event_at": row["event_at"], "notes": row["dietary_notes"]}
            )
    return {
        "orders": rows,
        "guests_by_package": guests_by_package,
        "total_guests": sum(guests_by_package.values()),
        "dietary_notes": dietary,
    }


COMMANDS = (
    commands.cmd("catering quote", "Catering price and deposit for a package.", catering_quote),
    commands.cmd("catering book", "Book group catering with 48h lead time.", book_catering),
    commands.cmd("catering list", "List catering orders (emails sensitive).", list_catering),
    commands.cmd("catering show", "Show one catering order (manager).", show_catering),
    commands.cmd("catering pay", "Pay toward a catering order; deposit confirms.", pay_catering),
    commands.cmd("catering cancel", "Cancel catering; refund by notice.", cancel_catering),
    commands.cmd("catering fulfil", "Fulfil a settled catering order.", fulfil_catering),
    commands.cmd("catering summary", "Catering totals over a window (manager).", catering_summary),
    commands.cmd("catering amend", "Reprice an order for a new guest count.", amend_catering),
    commands.cmd("catering due", "Kitchen prep list for a window.", catering_due),
)
