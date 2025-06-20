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

from rinkline import commands
from rinkline.sharpening_passes import (
    cancel,
    collect,
    mark_ready,
    overdue,
    queue,
    refund_for,
    revenue,
)
from rinkline.sharpening_services import (
    GOALIE_MIN_HOLLOW_TENTHS_MM,
    HOLLOW_TOLERANCE_TENTHS_MM,
    MAX_EDGE_ANGLE_TENTHS_DEG,
    MAX_HOLLOW_TENTHS_MM,
    MAX_LEVEL_ERROR_TENTHS_MM,
    MEASUREMENT_SPEC,
    MIN_EDGE_ANGLE_TENTHS_DEG,
    MIN_HOLLOW_TENTHS_MM,
    ORDER_SPEC,
    REWORK_GUARANTEE_DAYS,
    REWORK_REASONS,
    REWORK_SPEC,
    REWORK_TURNAROUND_HOURS,
    SERVICES,
    SKATE_TYPES,
    SPECS,
    TYPE_SURCHARGE_CENTS,
    complete_rework,
    measure_blade,
    measurement_result,
    promised_for,
    quality_summary,
    quote_cents,
    report_rework,
)
from rinkline.store import Record

__all__ = [
    "COMMANDS",
    "GOALIE_MIN_HOLLOW_TENTHS_MM",
    "HOLLOW_TOLERANCE_TENTHS_MM",
    "MAX_EDGE_ANGLE_TENTHS_DEG",
    "MAX_HOLLOW_TENTHS_MM",
    "MAX_LEVEL_ERROR_TENTHS_MM",
    "MEASUREMENT_SPEC",
    "MIN_EDGE_ANGLE_TENTHS_DEG",
    "MIN_HOLLOW_TENTHS_MM",
    "ORDER_SPEC",
    "REWORK_GUARANTEE_DAYS",
    "REWORK_REASONS",
    "REWORK_SPEC",
    "REWORK_TURNAROUND_HOURS",
    "SERVICES",
    "SKATE_TYPES",
    "SPECS",
    "TYPE_SURCHARGE_CENTS",
    "cancel",
    "collect",
    "complete_rework",
    "mark_ready",
    "measure_blade",
    "measurement_result",
    "overdue",
    "promised_for",
    "quality_summary",
    "queue",
    "quote_cents",
    "refund_for",
    "report_rework",
    "revenue",
]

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


measure = commands.delegate(
    measure_blade,
    "order_id:int",
    "measured_at",
    "@actor",
    "hollow_radius_tenths_mm:int",
    "edge_angle_tenths_deg:int",
    "level_error_tenths_mm:int=0",
)


rework_report = commands.delegate(report_rework, "order_id:int", "reported_at", "reason")


rework_complete = commands.delegate(complete_rework, "id:int", "at:date")


quality = commands.delegate(quality_summary, "window")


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
