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
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

GUARD_KINDS = ("boil_and_bite", "custom_single", "custom_dual", "orthodontic")
MIN_THICKNESS_TENTHS_MM = {
    "boil_and_bite": 30,
    "custom_single": 40,
    "custom_dual": 50,
    "orthodontic": 40,
}
BASE_PRICE_CENTS = {
    "boil_and_bite": 1800,
    "custom_single": 6500,
    "custom_dual": 8900,
    "orthodontic": 7400,
}
RUSH_UPLIFT_BPS = 2500
DEPOSIT_BPS = 4000


def quote_cents(kind: str, rush: bool) -> int:
    """Base price for a kind, plus the rush uplift when rushed."""
    if kind not in BASE_PRICE_CENTS:
        raise ValidationError(f"kind must be one of {', '.join(GUARD_KINDS)}")
    base = BASE_PRICE_CENTS[kind]
    if not rush:
        return base
    return base + base * RUSH_UPLIFT_BPS // 10_000


def deposit_due_cents(price_cents: int) -> int:
    """The deposit an order must show before lab work starts."""
    if price_cents < 0:
        raise ValidationError("price_cents cannot be negative")
    return price_cents * DEPOSIT_BPS // 10_000


def fitting_passes(kind: str, thickness_tenths_mm: int) -> bool:
    """True when front-tooth thickness meets the kind's floor."""
    if kind not in MIN_THICKNESS_TENTHS_MM:
        raise ValidationError(f"kind must be one of {', '.join(GUARD_KINDS)}")
    return thickness_tenths_mm >= MIN_THICKNESS_TENTHS_MM[kind]


ORDER_SPEC = spec(
    "mouthguard_orders",
    player_name=text(max_length=80),
    kind=text(choices=GUARD_KINDS),
    ordered_at=stamp(),
    price_cents=money(),
    deposit_cents=money(default=0),
    paid_cents=money(default=0),
    status=status(
        "ordered",
        ("ordered", "impression_taken", "at_lab", "fitted", "collected", "cancelled"),
    ),
    transitions={
        "ordered": ("impression_taken", "cancelled"),
        "impression_taken": ("at_lab", "cancelled"),
        "at_lab": ("fitted", "cancelled"),
        "fitted": ("collected", "at_lab"),
    },
)

IMPRESSION_SPEC = recorded_spec(
    "mouthguard_impressions",
    order_id=ref(),
    taken_at=stamp(),
    tray_size=text(choices=("small", "medium", "large")),
    operator_name=text(max_length=80),
)

DISPATCH_SPEC = recorded_spec(
    "mouthguard_lab_dispatches",
    order_id=ref(),
    dispatched_at=stamp(),
    lab_name=text(max_length=80),
    cost_cents=money(),
)

FITTING_SPEC = recorded_spec(
    "mouthguard_fittings",
    order_id=ref(),
    fitted_at=stamp(),
    thickness_tenths_mm=count(minimum=5, maximum=120),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

PAYMENT_SPEC = recorded_spec(
    "mouthguard_payments",
    order_id=ref(),
    paid_at=stamp(),
    amount_cents=money(),
)

SPECS = specs_of(ORDER_SPEC, IMPRESSION_SPEC, DISPATCH_SPEC, FITTING_SPEC, PAYMENT_SPEC)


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
