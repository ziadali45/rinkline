"""Mouthguards domain: constants, pure rules, validators, and specs.

Split from ``mouthguards`` so the declarative half reads separately
from the service and CLI layer; ``mouthguards`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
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
