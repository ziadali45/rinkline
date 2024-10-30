"""Signage: wayfinding, safety signs, and legibility.

Rules unique to this slice:
- A sign is legible only if its letter height suits its viewing
  distance: at least 1 mm of cap height per 4 metres is the
  house rule, computed exactly. A sign recorded under that ratio
  is flagged illegible at audit, not passed on opinion.
- Safety signs carry inspection intervals by kind: fire exit and
  first aid monthly, hazard quarterly, general wayfinding
  yearly. Overdue signs are listed against an explicit date,
  and a sign never inspected is overdue with no date invented.
- A damaged safety sign is a defect with a remedy clock; a
  missing fire exit sign is critical and its clock is days, not
  weeks. The remedy deadline is computed from kind and
  condition in one place, so the order due date and the summary
  cannot disagree about urgency.
- Replacement cost is quoted from sign area and material rate in
  exact cents, so the sign budget is arithmetic. A replacement
  order stores that computed quote and refuses a typed figure
  that differs, because the quote is the approval.
- An order received after its due date is recorded late with
  exact days; receiving an order returns a damaged or missing
  sign to place in the same transaction.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Sign locations are viewer-safe. Inspections need an operator;
  the register, orders, and summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

SIGN_KINDS = (
    "fire_exit",
    "first_aid",
    "wayfinding",
    "rules",
    "price",
    "accessibility",
    "hazard",
    "other",
)
INSPECT_DAYS = {"fire_exit": 30, "first_aid": 30, "hazard": 90}
DEFAULT_INSPECT_DAYS = 365
MATERIAL_RATES_CENTS_M2 = {
    "aluminium": 18_000,
    "acrylic": 12_000,
    "vinyl": 4_500,
    "foam_board": 3_000,
}
MM_PER_METRE = 4  # cap height rule: 1 mm per 4 m viewing distance
CRITICAL_KINDS = ("fire_exit", "first_aid", "hazard")


def required_cap_height_mm(viewing_distance_m: int) -> int:
    """Minimum cap height for a viewing distance, house rule."""
    if viewing_distance_m < 1:
        raise ValidationError("viewing_distance_m must be at least 1")
    return -(-viewing_distance_m // MM_PER_METRE)


def is_legible(cap_height_mm: int, viewing_distance_m: int) -> bool:
    """True when cap height meets the distance rule."""
    return cap_height_mm >= required_cap_height_mm(viewing_distance_m)


def replacement_cents(area_m2_tenths: int, material: str) -> int:
    """Replacement quote from area tenths and material rate."""
    if material not in MATERIAL_RATES_CENTS_M2:
        raise ValidationError(f"unknown material {material!r}")
    if area_m2_tenths < 1:
        raise ValidationError("area_m2_tenths must be at least 1")
    return -(-area_m2_tenths * MATERIAL_RATES_CENTS_M2[material] // 10)


def remedy_days(kind: str, condition: str) -> int:
    """Remedy clock in days: critical safety defects move fastest."""
    if kind == "fire_exit" and condition == "missing":
        return 2
    if kind in CRITICAL_KINDS and condition in ("damaged", "missing"):
        return 7
    if condition in ("damaged", "missing"):
        return 30
    return 90


def inspect_interval_days(kind: str) -> int:
    """Inspection interval for a sign kind, exact days."""
    return INSPECT_DAYS.get(kind, DEFAULT_INSPECT_DAYS)


def _validate_sign(_store: Store, values: Record) -> None:
    if int(values["cap_height_mm"]) < 1:
        raise ValidationError("cap_height_mm must be at least 1")


def _validate_order(store: Store, values: Record) -> None:
    sign = store.get("signs", int(values["sign_id"]))
    expected = replacement_cents(int(sign["area_m2_tenths"]), str(sign["material"]))
    if int(values["quoted_cents"]) != expected:
        raise ValidationError(f"quoted_cents must be the computed quote {expected}")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["ordered_at"])):
        raise ValidationError("order due_at must be after ordered_at")


SIGN_SPEC = spec(
    "signs",
    code=text(max_length=20),
    kind=text(choices=SIGN_KINDS),
    location=text(max_length=80),
    material=text(choices=tuple(MATERIAL_RATES_CENTS_M2)),
    cap_height_mm=count(minimum=1, maximum=1_000),
    viewing_distance_m=count(minimum=1, maximum=500),
    area_m2_tenths=count(minimum=1, maximum=10_000),
    last_inspected_at=stamp(required=False),
    status=status("in_place", ("in_place", "damaged", "missing", "removed")),
    unique=("code",),
    transitions={
        "in_place": ("damaged", "missing", "removed"),
        "damaged": ("in_place", "missing", "removed"),
        "missing": ("in_place", "removed"),
    },
    validate=_validate_sign,
)

INSPECTION_SPEC = spec(
    "sign_inspections",
    sign_id=ref(),
    inspected_at=stamp(),
    inspector=text(max_length=60),
    condition=text(choices=("good", "faded", "damaged", "missing")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

ORDER_SPEC = spec(
    "sign_orders",
    sign_id=ref(),
    ordered_at=stamp(),
    supplier=text(max_length=60),
    quoted_cents=money(),
    due_at=stamp(),
    received_at=stamp(required=False),
    status=status("ordered", ("ordered", "received", "cancelled")),
    transitions={"ordered": ("received", "cancelled")},
    validate=_validate_order,
)

SPECS = {s.table: s for s in (SIGN_SPEC, INSPECTION_SPEC, ORDER_SPEC)}


# -- service layer ---------------------------------------------------
def inspect_sign(
    store: Store, sign_id: int, inspected_at: str, condition: str, inspector: str
) -> Record:
    """Inspect a sign; damage, illegibility, remedy clock exact."""
    sign = store.get("signs", sign_id)
    inspected = parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        entry = store.create(
            "sign_inspections",
            {
                "sign_id": sign["id"],
                "inspected_at": inspected_at,
                "inspector": inspector,
                "condition": condition,
            },
        )
        changes: Record = {"last_inspected_at": inspected_at}
        if condition in ("damaged", "missing"):
            changes["status"] = condition
        store.update("signs", int(sign["id"]), changes)
    entry["legible"] = is_legible(int(sign["cap_height_mm"]), int(sign["viewing_distance_m"]))
    entry["critical"] = sign["kind"] == "fire_exit" and condition in ("damaged", "missing")
    entry["remedy_due_at"] = format_ts(
        inspected + timedelta(days=remedy_days(str(sign["kind"]), condition))
    )
    return entry


def sign_quote(store: Store, sign_id: int) -> Record:
    """Replacement quote, legibility, and remedy clock for a sign."""
    sign = store.get("signs", sign_id)
    return {
        "code": sign["code"],
        "kind": sign["kind"],
        "status": sign["status"],
        "legible": is_legible(int(sign["cap_height_mm"]), int(sign["viewing_distance_m"])),
        "required_cap_height_mm": required_cap_height_mm(int(sign["viewing_distance_m"])),
        "replacement_cents": replacement_cents(int(sign["area_m2_tenths"]), str(sign["material"])),
        "remedy_days": remedy_days(str(sign["kind"]), str(sign["status"])),
    }


def overdue_signs(store: Store, at: datetime) -> list[Record]:
    """Signs past their inspection interval at an explicit date."""
    rows: list[Record] = []
    for sign in store.list("signs", order="code"):
        if sign["status"] == "removed":
            continue
        interval = inspect_interval_days(str(sign["kind"]))
        last = sign.get("last_inspected_at")
        if last is None:
            rows.append(
                {
                    "code": sign["code"],
                    "kind": sign["kind"],
                    "last_inspected_at": None,
                    "days_overdue": None,
                }
            )
            continue
        due = parse_ts(str(last)) + timedelta(days=interval)
        if due < at:
            rows.append(
                {
                    "code": sign["code"],
                    "kind": sign["kind"],
                    "last_inspected_at": last,
                    "days_overdue": (at - due).days,
                }
            )
    return rows


def receive_order(store: Store, order_id: int, received_at: str) -> Record:
    """Receive a replacement; the sign returns to place with it."""
    received = parse_ts(received_at, "received_at")
    with store.transaction():
        entry = store.transition("sign_orders", order_id, "received", {"received_at": received_at})
        sign = store.get("signs", int(entry["sign_id"]))
        if sign["status"] in ("damaged", "missing"):
            store.transition("signs", int(sign["id"]), "in_place")
    entry["late"] = received > parse_ts(str(entry["due_at"]))
    entry["days_late"] = max(0, (received - parse_ts(str(entry["due_at"]))).days)
    return entry


def signage_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sign condition, orders, and replacement liability."""
    signs = store.list("signs")
    inspections = store.list_between(
        "sign_inspections",
        "inspected_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    orders = store.list_between("sign_orders", "ordered_at", format_ts(start), format_ts(end))
    live = [s for s in signs if s["status"] != "removed"]
    return {
        "signs": len(live),
        "by_status": commands.counts_by(
            live, "status", ("in_place", "damaged", "missing", "removed")
        ),
        "damaged": commands.count_where(live, "status", "damaged"),
        "missing": commands.count_where(live, "status", "missing"),
        "critical_missing": sum(
            1 for s in live if s["kind"] == "fire_exit" and s["status"] == "missing"
        ),
        "illegible": sum(
            1 for s in live if not is_legible(int(s["cap_height_mm"]), int(s["viewing_distance_m"]))
        ),
        "inspections": len(inspections),
        "orders": len(orders),
        "orders_open": commands.count_where(orders, "status", "ordered"),
        "orders_quoted_cents": commands.total_cents(orders, "quoted_cents"),
        "replacement_liability_cents": sum(
            replacement_cents(int(s["area_m2_tenths"]), str(s["material"]))
            for s in live
            if s["status"] in ("damaged", "missing")
        ),
        "by_kind": commands.counts_by(live, "kind", SIGN_KINDS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    kinds=SIGN_KINDS,
    materials=sorted(MATERIAL_RATES_CENTS_M2),
    mm_per_metre=MM_PER_METRE,
    inspect_days=dict(INSPECT_DAYS),
)
add_sign = commands.creator(
    "signs",
    (
        "code",
        "kind",
        "location",
        "material",
        "cap_height_mm",
        "viewing_distance_m",
        "area_m2_tenths",
    ),
)
list_signs = commands.lister("signs", order="code", filters=("kind", "status"))
add_order = commands.creator(
    "sign_orders", ("sign_id", "ordered_at", "supplier", "quoted_cents", "due_at")
)
list_orders = commands.lister(
    "sign_orders", order="due_at", filters=("status",), int_filters=("sign_id",)
)
restore = commands.dated_transitioner("signs", "in_place")


@commands.options("sign_id", "inspected_at", "condition")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a sign; damage and illegibility are flagged exactly."""
    commands.require_date(args, "inspected_at")
    return inspect_sign(
        ctx.store,
        commands.require_int(args, "sign_id"),
        args["inspected_at"],
        commands.require(args, "condition"),
        ctx.actor.name,
    )


@commands.options("sign_id")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    """Replacement quote and legibility for one sign."""
    return sign_quote(ctx.store, commands.require_int(args, "sign_id"))


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Signs past their inspection interval, explicit date."""
    return overdue_signs(ctx.store, commands.require_date(args, "at"))


@commands.options("id", "received_at")
def receive(ctx: commands.Context, args: commands.Args) -> Record:
    """Receive a replacement sign order (manager)."""
    commands.require_date(args, "received_at")
    return receive_order(ctx.store, commands.require_int(args, "id"), args["received_at"])


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Sign condition and replacement liability (manager)."""
    start, end = commands.date_window(args)
    return signage_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "signage",
    ("catalogue", "Kinds and legibility rule.", catalogue),
    ("signs", "List signs.", list_signs),
    ("quote", "Replacement quote for a sign.", quote),
    ("add", "Add a sign (manager).", add_sign),
    ("inspect", "Inspect a sign.", inspect),
    ("restore", "Restore a sign (manager).", restore),
    ("overdue", "Signs past inspection.", overdue),
    ("order-add", "Order a replacement (manager).", add_order),
    ("orders", "List replacement orders (manager).", list_orders),
    ("order-receive", "Receive a replacement (manager).", receive),
    ("summary", "Signage summary (manager).", summary),
)
