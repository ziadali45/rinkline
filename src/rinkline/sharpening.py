"""Skate sharpening orders: hollow, turnaround promise, deposits.

Rules unique to this slice:
- The hollow is an exact radius in tenths of a millimetre
  (``hollow_radius_tenths_mm`` 60-160, i.e. 6.0-16.0 mm), never a
  vague "sharp". Goalie skates run a shallow hollow, so a radius
  under 100 tenths on a goalie order is refused as a likely mix-up
  with a player skate.
- Price is computed from the service, with a surcharge for figure
  and goalie blades; the operator never types a price. The promise
  is received-at plus the service turnaround in hours, computed
  the same way, so queue promises cannot be quietly edited.
- A deposit may not pass the price. Cancelling before work starts
  refunds the whole deposit, cancelling mid-work refunds half
  (rounded down to the cent), and a ready order cannot be
  cancelled at all: the work is done and the skates are waiting.
- Collection needs the order ready and an explicit collection
  time at or after the ready time; the balance due is price less
  deposit, exact cents. Customer names are personal data, so
  order reads need an operator; revenue needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, money, stamp, status, text

SKATE_TYPES = ("hockey", "figure", "recreational", "goalie")
# service -> (price_cents, turnaround_hours)
SERVICES: dict[str, tuple[int, int]] = {
    "standard": (1_200, 48),
    "express": (2_000, 4),
    "profile": (3_500, 72),
    "repair": (4_500, 120),
}
TYPE_SURCHARGE_CENTS = {"hockey": 0, "figure": 200, "recreational": 0, "goalie": 300}
MIN_HOLLOW_TENTHS_MM = 60
MAX_HOLLOW_TENTHS_MM = 160
GOALIE_MIN_HOLLOW_TENTHS_MM = 100


def quote_cents(skate_type: str, service: str) -> int:
    try:
        base, _hours = SERVICES[service]
        surcharge = TYPE_SURCHARGE_CENTS[skate_type]
    except KeyError:
        raise ValidationError(f"unknown skate_type/service {skate_type!r}/{service!r}") from None
    return base + surcharge


def promised_for(service: str, received_at: str) -> str:
    try:
        _price, hours = SERVICES[service]
    except KeyError:
        raise ValidationError(f"unknown service {service!r}") from None
    return format_ts(parse_ts(received_at, "received_at") + timedelta(hours=hours))


def refund_for(order: Record) -> int:
    """Deposit refund by how far the work got; ready orders: none."""
    deposit = int(order["deposit_cents"])
    if order["status"] in ("received",):
        return deposit
    if order["status"] == "in_progress":
        return deposit // 2
    return 0


def _validate_order(_store: Store, values: Record) -> None:
    hollow = int(values["hollow_radius_tenths_mm"])
    if values["skate_type"] == "goalie" and hollow < GOALIE_MIN_HOLLOW_TENTHS_MM:
        raise ValidationError(
            f"goalie hollow radius must be at least {GOALIE_MIN_HOLLOW_TENTHS_MM} tenths of a mm"
        )
    if int(values.get("price_cents") or 0) == 0:
        values["price_cents"] = quote_cents(str(values["skate_type"]), str(values["service"]))
    if not values.get("promised_at"):
        values["promised_at"] = promised_for(str(values["service"]), str(values["received_at"]))
    if int(values["deposit_cents"]) > int(values["price_cents"]):
        raise ValidationError("deposit_cents may not pass the price")


ORDER_SPEC = Spec(
    table="sharpening_orders",
    fields=(
        text("customer_name"),
        text("skate_type", choices=SKATE_TYPES),
        Field(
            "hollow_radius_tenths_mm",
            "int",
            minimum=MIN_HOLLOW_TENTHS_MM,
            maximum=MAX_HOLLOW_TENTHS_MM,
        ),
        text("service", choices=tuple(SERVICES)),
        money("price_cents", default=0),
        money("deposit_cents", default=0),
        money("refunded_cents", default=0),
        stamp("received_at"),
        stamp("promised_at", required=False),
        stamp("ready_at", required=False),
        stamp("collected_at", required=False),
        status(
            "received",
            ("received", "in_progress", "ready", "collected", "cancelled"),
        ),
        text("notes", 300, required=False, default=""),
    ),
    transitions={
        "received": ("in_progress", "cancelled"),
        "in_progress": ("ready", "cancelled"),
        "ready": ("collected",),
    },
    before_create=_validate_order,
)

SPECS = {ORDER_SPEC.table: ORDER_SPEC}

place_order = commands.creator(
    "sharpening_orders",
    (
        "customer_name",
        "skate_type",
        "hollow_radius_tenths_mm",
        "service",
        "deposit_cents",
        "received_at",
        "notes",
    ),
)
list_orders = commands.lister(
    "sharpening_orders",
    order="promised_at",
    filters=("skate_type", "service", "status"),
)
show_order = commands.shower("sharpening_orders")
start_order = commands.transitioner("sharpening_orders", "in_progress")


@commands.options("skate_type", "service", "received_at")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    skate_type = commands.require(args, "skate_type")
    service = commands.require(args, "service")
    received = commands.require(args, "received_at")
    return {
        "skate_type": skate_type,
        "service": service,
        "price_cents": quote_cents(skate_type, service),
        "promised_at": promised_for(service, received),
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
    commands.cmd("sharpening order", "Place a sharpening order; price computed.", place_order),
    commands.cmd("sharpening list", "List orders by promise (names sensitive).", list_orders),
    commands.cmd("sharpening show", "Show one sharpening order.", show_order),
    commands.cmd("sharpening start", "Start work on an order.", start_order),
    commands.cmd("sharpening ready", "Mark ready; balance due computed.", mark_ready),
    commands.cmd("sharpening collect", "Collect a ready order.", collect),
    commands.cmd("sharpening cancel", "Cancel; deposit refund by progress.", cancel),
    commands.cmd("sharpening quote", "Price and promise for a service.", quote),
    commands.cmd("sharpening overdue", "Orders past their promise.", overdue),
    commands.cmd("sharpening queue", "Bench queue counts and oldest wait.", queue),
    commands.cmd("sharpening revenue", "Collected revenue over a window (manager).", revenue),
)
