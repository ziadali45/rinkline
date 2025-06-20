"""Service layer for sharpening: specs, pricing, and rework logic.

Split from ``sharpening`` so the declarative and transactional
half reads separately from the CLI wiring; ``sharpening``
re-exports these names for existing callers. Passes and the queue
keep their own sibling module as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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
    measurements = store.between("blade_measurements", "measured_at", start, end)
    rework = store.between("sharpening_rework", "reported_at", start, end)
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
