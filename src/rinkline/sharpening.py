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
from rinkline.errors import ValidationError
from rinkline.sharpening_passes import (
    cancel,
    collect,
    mark_ready,
    overdue,
    queue,
    refund_for,
    revenue,
)
from rinkline.store import Field, Record, Spec, Store, money, stamp, status, text

__all__ = [
    "cancel",
    "collect",
    "mark_ready",
    "overdue",
    "queue",
    "refund_for",
    "revenue",
]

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


COMMANDS = (
    commands.cmd("sharpening order", "Place a sharpening order; price computed.", place_order),
    commands.cmd("sharpening list", "List orders by promise (names sensitive).", list_orders),
    commands.cmd("sharpening show", "Show one sharpening order.", show_order),
    commands.cmd("sharpening start", "Start work on an order.", start_order),
    commands.cmd("sharpening quote", "Price and promise for a service.", quote),
)
