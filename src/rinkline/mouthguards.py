"""Mouthguards: impressions, lab work, thickness, and fitting.

Rules unique to this slice:
- A guard protects by thickness where it matters. Thickness is
  stated in tenths of a millimetre at the front teeth, and each
  kind carries its own floor: a boil-and-bite that thins below
  3.0 mm while moulding, or a custom guard below 4.0 mm, is a
  failed fitting however comfortable it feels.
- The order moves in one direction — ordered, impression taken,
  at the lab, fitted, collected — and every move carries an
  explicit operator date. A guard cannot be fitted before the lab
  returns it, and cannot be collected on a failed fitting.
- Money is exact cents: the quote is the kind's base price plus a
  stated rush uplift in basis points, the deposit is recorded
  against the order, and collection refuses while a balance the
  order itself states is still owing.
- Player names sit on orders, so the order register, lab costs,
  and the summary are manager-only. The catalogue and price quote
  name no one and stay viewer-safe; impressions and fittings are
  operator work at the bench.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.mouthguards_domain import BASE_PRICE_CENTS as BASE_PRICE_CENTS
from rinkline.mouthguards_domain import DEPOSIT_BPS as DEPOSIT_BPS
from rinkline.mouthguards_domain import DISPATCH_SPEC as DISPATCH_SPEC
from rinkline.mouthguards_domain import FITTING_SPEC as FITTING_SPEC
from rinkline.mouthguards_domain import GUARD_KINDS as GUARD_KINDS
from rinkline.mouthguards_domain import IMPRESSION_SPEC as IMPRESSION_SPEC
from rinkline.mouthguards_domain import MIN_THICKNESS_TENTHS_MM as MIN_THICKNESS_TENTHS_MM
from rinkline.mouthguards_domain import ORDER_SPEC as ORDER_SPEC
from rinkline.mouthguards_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.mouthguards_domain import RUSH_UPLIFT_BPS as RUSH_UPLIFT_BPS
from rinkline.mouthguards_domain import SPECS as SPECS
from rinkline.mouthguards_domain import deposit_due_cents as deposit_due_cents
from rinkline.mouthguards_domain import fitting_passes as fitting_passes
from rinkline.mouthguards_domain import quote_cents as quote_cents
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def place_order(
    store: Store, player_name: str, kind: str, ordered_at: str, rush: bool, deposit_cents: int
) -> Record:
    """Place an order at the quoted price with its deposit shown."""
    parse_ts(ordered_at, "ordered_at")
    price = quote_cents(kind, rush)
    if deposit_cents < deposit_due_cents(price):
        raise ValidationError(
            f"deposit_cents must cover the {deposit_due_cents(price)} cent deposit"
        )
    if deposit_cents > price:
        raise ValidationError("deposit_cents cannot pass the quoted price")
    entry = store.add(
        "mouthguard_orders",
        player_name=player_name,
        kind=kind,
        ordered_at=ordered_at,
        price_cents=price,
        deposit_cents=deposit_cents,
        paid_cents=deposit_cents,
    )
    entry["balance_cents"] = price - deposit_cents
    return entry


def take_impression(
    store: Store, order_id: int, taken_at: str, tray_size: str, operator_name: str
) -> Record:
    """Take the dental impression; the order leaves ``ordered``."""
    parse_ts(taken_at, "taken_at")
    with store.transaction():
        store.get_in("mouthguard_orders", order_id, ("ordered",), "mouthguard order")
        entry = store.add(
            "mouthguard_impressions",
            order_id=order_id,
            taken_at=taken_at,
            tray_size=tray_size,
            operator_name=operator_name,
        )
        store.transition("mouthguard_orders", order_id, "impression_taken")
    return entry


def dispatch_to_lab(
    store: Store, order_id: int, dispatched_at: str, lab_name: str, cost_cents: int
) -> Record:
    """Send the impression to the lab at a stated cost (manager)."""
    parse_ts(dispatched_at, "dispatched_at")
    with store.transaction():
        store.get_in("mouthguard_orders", order_id, ("impression_taken",), "mouthguard order")
        entry = store.add(
            "mouthguard_lab_dispatches",
            order_id=order_id,
            dispatched_at=dispatched_at,
            lab_name=lab_name,
            cost_cents=cost_cents,
        )
        store.transition("mouthguard_orders", order_id, "at_lab")
    return entry


def fit_guard(
    store: Store, order_id: int, fitted_at: str, thickness_tenths_mm: int, operator_name: str
) -> Record:
    """Fit the returned guard; thickness decides pass or return."""
    parse_ts(fitted_at, "fitted_at")
    with store.transaction():
        order = store.get_in("mouthguard_orders", order_id, ("at_lab",), "mouthguard order")
        passed = fitting_passes(str(order["kind"]), thickness_tenths_mm)
        entry = store.add(
            "mouthguard_fittings",
            order_id=order_id,
            fitted_at=fitted_at,
            thickness_tenths_mm=thickness_tenths_mm,
            passed=1 if passed else 0,
            operator_name=operator_name,
        )
        if passed:
            store.transition("mouthguard_orders", order_id, "fitted")
    entry["minimum_tenths_mm"] = MIN_THICKNESS_TENTHS_MM[str(order["kind"])]
    return entry


def pay_balance(store: Store, order_id: int, paid_at: str, amount_cents: int) -> Record:
    """Record a payment; overpaying the quoted price is refused."""
    parse_ts(paid_at, "paid_at")
    with store.transaction():
        order = store.get_in(
            "mouthguard_orders",
            order_id,
            ("ordered", "impression_taken", "at_lab", "fitted"),
            "mouthguard order",
        )
        paid = int(order["paid_cents"]) + amount_cents
        if amount_cents <= 0 or paid > int(order["price_cents"]):
            raise ConflictError("payment would pass the quoted price")
        entry = store.add(
            "mouthguard_payments", order_id=order_id, paid_at=paid_at, amount_cents=amount_cents
        )
        store.patch("mouthguard_orders", order_id, paid_cents=paid)
    entry["balance_cents"] = int(order["price_cents"]) - paid
    return entry


def collect_guard(store: Store, order_id: int, collected_at: str) -> Record:
    """Collect a fitted, fully paid guard at an explicit stamp."""
    parse_ts(collected_at, "collected_at")
    with store.transaction():
        order = store.get_in("mouthguard_orders", order_id, ("fitted",), "mouthguard order")
        balance = int(order["price_cents"]) - int(order["paid_cents"])
        if balance > 0:
            raise ConflictError(f"mouthguard order still owes {balance} cents")
        entry = store.transition("mouthguard_orders", order_id, "collected")
    entry["collected_at"] = collected_at
    return entry


def mouthguard_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Orders, fittings, lab cost, and takings over a window."""
    w = store.window(start, end)
    return {
        "orders": w.count("mouthguard_orders", "ordered_at"),
        "quoted_cents": w.total("mouthguard_orders", "price_cents", "ordered_at"),
        "impressions": w.count("mouthguard_impressions", "taken_at"),
        "lab_dispatches": w.count("mouthguard_lab_dispatches", "dispatched_at"),
        "lab_cost_cents": w.total("mouthguard_lab_dispatches", "cost_cents", "dispatched_at"),
        "fittings": w.count("mouthguard_fittings", "fitted_at"),
        "fittings_failed": w.count("mouthguard_fittings", "fitted_at", passed=0),
        "payments_cents": w.total("mouthguard_payments", "amount_cents", "paid_at"),
        "orders_by_status": w.groups(
            "mouthguard_orders",
            "status",
            ("ordered", "impression_taken", "at_lab", "fitted", "collected", "cancelled"),
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    guard_kinds=GUARD_KINDS,
    min_thickness_tenths_mm=MIN_THICKNESS_TENTHS_MM,
    base_price_cents=BASE_PRICE_CENTS,
    rush_uplift_bps=RUSH_UPLIFT_BPS,
    deposit_bps=DEPOSIT_BPS,
)
quote = commands.calculator(quote_cents, "kind", "rush:flag")
list_orders = commands.lister("mouthguard_orders", order="ordered_at", filters=("kind", "status"))
order = commands.delegate(
    place_order, "player_name", "kind", "ordered_at", "rush:flag", "deposit_cents:int"
)
impression = commands.delegate(
    take_impression, "order_id:int", "taken_at", "tray_size", "operator_name"
)
dispatch = commands.delegate(
    dispatch_to_lab, "order_id:int", "dispatched_at", "lab_name", "cost_cents:int"
)
fitting = commands.delegate(
    fit_guard, "order_id:int", "fitted_at", "thickness_tenths_mm:int", "operator_name"
)
payment = commands.delegate(pay_balance, "order_id:int", "paid_at", "amount_cents:int")
collect = commands.delegate(collect_guard, "order_id:int", "collected_at")
summary = commands.delegate(mouthguard_summary, "window")

COMMANDS = commands.registry(
    "mouthguards",
    ("catalogue", "Guard kinds, thickness floors, prices.", catalogue),
    ("quote", "Quote a guard by kind and rush.", quote),
    ("orders", "Mouthguard orders (manager).", list_orders),
    ("order", "Place a mouthguard order (manager).", order),
    ("impression", "Take a dental impression.", impression),
    ("dispatch", "Dispatch to the lab (manager).", dispatch),
    ("fitting", "Fit a returned guard.", fitting),
    ("pay", "Pay toward an order (manager).", payment),
    ("collect", "Collect a fitted guard.", collect),
    ("summary", "Mouthguard summary (manager).", summary),
)
