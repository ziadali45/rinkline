"""Skate sharpening: orders, blade measurements, and rework.

Rules unique to this slice:
- The hollow is an exact radius in tenths of a millimetre
  (``hollow_radius_tenths_mm`` 60-160, i.e. 6.0-16.0 mm), never a
  vague "sharp". Goalie skates run a shallow hollow, so a radius
  under 100 tenths on a goalie order is refused as a likely
  mix-up with a player skate.
- Price is computed from the service, with a surcharge for figure
  and goalie blades; the operator never types a price. The
  promise is received-at plus the service turnaround in hours.
- A deposit may not pass the price. Cancelling before work starts
  refunds the whole deposit, cancelling mid-work refunds half,
  and a ready order cannot be cancelled at all.
- Finished work is measured, not asserted: hollow radius, edge
  angle in tenths of a degree, and level error in tenths of a
  millimetre. The result is derived — pass needs the hollow
  within 10 tenths of what was ordered, level error at most 2
  tenths, and an edge angle of 80.0-100.0 degrees — so a blade
  that missed its hollow is named before the customer finds it
  on the ice.
- Rework inside 7 days of collection is free and due back within
  24 hours; the charge is forced to zero inside the guarantee
  and a late complaint is a new order, not a free redo. One open
  rework per order, so the queue cannot double-book a blade.
- Customer names are personal data, so order reads need an
  operator; revenue and the quality summary need a manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sharpening_passes import (
    cancel,
    collect,
    mark_ready,
    overdue,
    queue,
    refund_for,
    revenue,
)
from rinkline.store import Field, Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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
HOLLOW_TOLERANCE_TENTHS_MM = 10
MAX_LEVEL_ERROR_TENTHS_MM = 2
MIN_EDGE_ANGLE_TENTHS_DEG = 800
MAX_EDGE_ANGLE_TENTHS_DEG = 1000
REWORK_REASONS = ("uneven_edges", "wrong_hollow", "burrs", "late")
REWORK_GUARANTEE_DAYS = 7
REWORK_TURNAROUND_HOURS = 24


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


def measurement_result(
    ordered_hollow_tenths_mm: int,
    measured_hollow_tenths_mm: int,
    edge_angle_tenths_deg: int,
    level_error_tenths_mm: int,
) -> str:
    """Derived pass/fail for a finished blade, exact tolerances."""
    if abs(measured_hollow_tenths_mm - ordered_hollow_tenths_mm) > HOLLOW_TOLERANCE_TENTHS_MM:
        return "fail"
    if abs(level_error_tenths_mm) > MAX_LEVEL_ERROR_TENTHS_MM:
        return "fail"
    if not MIN_EDGE_ANGLE_TENTHS_DEG <= edge_angle_tenths_deg <= MAX_EDGE_ANGLE_TENTHS_DEG:
        return "fail"
    return "pass"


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


def _validate_measurement(store: Store, values: Record) -> None:
    order = store.get("sharpening_orders", int(values["order_id"]))
    if creating(values):
        if order["status"] in ("received", "cancelled"):
            raise ConflictError(
                f"order #{order['id']} is {order['status']}; nothing to measure yet"
            )
        if parse_ts(str(values["measured_at"])) < parse_ts(str(order["received_at"])):
            raise ValidationError("measured_at is before the order was received")
        values["result"] = measurement_result(
            int(order["hollow_radius_tenths_mm"]),
            int(values["hollow_radius_tenths_mm"]),
            int(values["edge_angle_tenths_deg"]),
            int(values["level_error_tenths_mm"]),
        )


def _validate_rework(store: Store, values: Record) -> None:
    order = store.get("sharpening_orders", int(values["order_id"]))
    if creating(values):
        if order["status"] not in ("ready", "collected"):
            raise ConflictError(
                f"order #{order['id']} is {order['status']}; rework needs finished work"
            )
        anchor = order.get("collected_at") or order.get("ready_at")
        reported = parse_ts(str(values["reported_at"]), "reported_at")
        if anchor is None or reported > parse_ts(str(anchor)) + timedelta(
            days=REWORK_GUARANTEE_DAYS
        ):
            raise ConflictError(f"rework guarantee is {REWORK_GUARANTEE_DAYS} days from collection")
        values["charge_cents"] = 0
        if not values.get("redo_due_at"):
            values["redo_due_at"] = format_ts(reported + timedelta(hours=REWORK_TURNAROUND_HOURS))
        open_rows = [
            row
            for row in store.list("sharpening_rework", where={"order_id": order["id"]})
            if row["status"] in ("open", "in_progress")
        ]
        if open_rows:
            raise ConflictError(f"order #{order['id']} already has open rework")


ORDER_SPEC = spec(
    "sharpening_orders",
    customer_name=text(),
    skate_type=text(choices=SKATE_TYPES),
    hollow_radius_tenths_mm=Field(
        "hollow_radius_tenths_mm",
        "int",
        minimum=MIN_HOLLOW_TENTHS_MM,
        maximum=MAX_HOLLOW_TENTHS_MM,
    ),
    service=text(choices=tuple(SERVICES)),
    price_cents=money(default=0),
    deposit_cents=money(default=0),
    refunded_cents=money(default=0),
    received_at=stamp(),
    promised_at=stamp(required=False),
    ready_at=stamp(required=False),
    collected_at=stamp(required=False),
    status=status("received", ("received", "in_progress", "ready", "collected", "cancelled")),
    notes=text(max_length=300, required=False, default=""),
    transitions={
        "received": ("in_progress", "cancelled"),
        "in_progress": ("ready", "cancelled"),
        "ready": ("collected",),
    },
    before_create=_validate_order,
)

MEASUREMENT_SPEC = spec(
    "blade_measurements",
    order_id=ref(),
    measured_at=stamp(),
    measured_by=text(),
    hollow_radius_tenths_mm=count(minimum=MIN_HOLLOW_TENTHS_MM, maximum=MAX_HOLLOW_TENTHS_MM),
    edge_angle_tenths_deg=count(minimum=600, maximum=1200),
    level_error_tenths_mm=Field("level_error_tenths_mm", "int", minimum=-50, maximum=50, default=0),
    result=text(choices=("pass", "fail"), default="pass"),
    status=status("recorded", ("recorded",)),
    validate=_validate_measurement,
)

REWORK_SPEC = spec(
    "sharpening_rework",
    order_id=ref(),
    reported_at=stamp(),
    reason=text(choices=REWORK_REASONS),
    redo_due_at=stamp(required=False),
    status=status("open", ("open", "in_progress", "done", "cancelled")),
    completed_at=stamp(required=False),
    charge_cents=money(default=0),
    transitions={
        "open": ("in_progress", "done", "cancelled"),
        "in_progress": ("done", "cancelled"),
    },
    validate=_validate_rework,
)

SPECS = {s.table: s for s in (ORDER_SPEC, MEASUREMENT_SPEC, REWORK_SPEC)}


# -- service layer ---------------------------------------------------
def measure_blade(
    store: Store,
    order_id: int,
    measured_at: str,
    measured_by: str,
    hollow_radius_tenths_mm: int,
    edge_angle_tenths_deg: int,
    level_error_tenths_mm: int = 0,
) -> Record:
    """Measure a finished blade; pass/fail derived, never typed."""
    parse_ts(measured_at, "measured_at")
    return store.create(
        "blade_measurements",
        {
            "order_id": order_id,
            "measured_at": measured_at,
            "measured_by": measured_by,
            "hollow_radius_tenths_mm": hollow_radius_tenths_mm,
            "edge_angle_tenths_deg": edge_angle_tenths_deg,
            "level_error_tenths_mm": level_error_tenths_mm,
        },
    )


def report_rework(store: Store, order_id: int, reported_at: str, reason: str) -> Record:
    """Open free rework inside the guarantee; redo due in 24 hours."""
    parse_ts(reported_at, "reported_at")
    return store.create(
        "sharpening_rework",
        {"order_id": order_id, "reported_at": reported_at, "reason": reason},
    )


def complete_rework(store: Store, rework_id: int, at: datetime) -> Record:
    """Complete rework, naming whether the redo promise held."""
    entry = store.get("sharpening_rework", rework_id)
    if entry["status"] not in ("open", "in_progress"):
        raise ConflictError(f"rework #{rework_id} is {entry['status']}")
    done = store.transition("sharpening_rework", rework_id, "done", {"completed_at": format_ts(at)})
    done["late"] = at > parse_ts(str(entry["redo_due_at"]))
    return done


def quality_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Measurement pass rate and rework load over a window."""
    measurements = store.list_between(
        "blade_measurements", "measured_at", format_ts(start), format_ts(end)
    )
    rework = store.list_between(
        "sharpening_rework", "reported_at", format_ts(start), format_ts(end)
    )
    passed = commands.count_where(measurements, "result", "pass")
    return {
        "measurements": len(measurements),
        "passed": passed,
        "failed": len(measurements) - passed,
        "pass_rate": round(passed / len(measurements), 4) if measurements else None,
        "rework_reported": len(rework),
        "rework_by_reason": commands.counts_by(rework, "reason", REWORK_REASONS),
        "rework_open": store.count("sharpening_rework", {"status": "open"}),
    }


# -- CLI layer -------------------------------------------------------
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
list_measurements = commands.lister(
    "blade_measurements", order="measured_at", filters=("result",), int_filters=("order_id",)
)
list_rework = commands.lister(
    "sharpening_rework",
    order="reported_at",
    filters=("status", "reason"),
    int_filters=("order_id",),
)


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


@commands.options(
    "order_id",
    "measured_at",
    "hollow_radius_tenths_mm",
    "edge_angle_tenths_deg",
    "level_error_tenths_mm",
)
def measure(ctx: commands.Context, args: commands.Args) -> Record:
    """Measure a finished blade; result derived."""
    return measure_blade(
        ctx.store,
        commands.require_int(args, "order_id"),
        commands.require(args, "measured_at"),
        ctx.actor.name,
        commands.require_int(args, "hollow_radius_tenths_mm"),
        commands.require_int(args, "edge_angle_tenths_deg"),
        commands.optional_int(args, "level_error_tenths_mm", 0),
    )


@commands.options("order_id", "reported_at", "reason")
def rework_report(ctx: commands.Context, args: commands.Args) -> Record:
    """Report rework inside the 7-day guarantee."""
    return report_rework(
        ctx.store,
        commands.require_int(args, "order_id"),
        commands.require(args, "reported_at"),
        commands.require(args, "reason"),
    )


@commands.options("id", "at")
def rework_complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete rework; lateness against the redo promise named."""
    return complete_rework(
        ctx.store, commands.require_int(args, "id"), commands.require_date(args, "at")
    )


@commands.options("from", "to")
def quality(ctx: commands.Context, args: commands.Args) -> Record:
    """Blade quality summary over a window (manager)."""
    start, end = commands.date_window(args)
    return quality_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "sharpening",
    ("order", "Place a sharpening order; price computed.", place_order),
    ("list", "List orders by promise (names sensitive).", list_orders),
    ("show", "Show one sharpening order.", show_order),
    ("start", "Start work on an order.", start_order),
    ("quote", "Price and promise for a service.", quote),
    ("measure", "Measure a finished blade.", measure),
    ("measurements", "Blade measurements.", list_measurements),
    ("rework-report", "Report rework inside the guarantee.", rework_report),
    ("reworks", "Rework register.", list_rework),
    ("rework-complete", "Complete rework.", rework_complete),
    ("quality-summary", "Blade quality summary (manager).", quality),
)
