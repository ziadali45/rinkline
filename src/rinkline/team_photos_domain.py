"""Team photos domain: constants, pure rules, validators, and specs.

Split from ``team_photos`` so the declarative half reads separately
from the service and CLI layer; ``team_photos`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

PACKAGE_CENTS = {"digital": 1_500, "print_set": 3_500, "framed": 7_500}
SIBLING_DISCOUNT_BPS = 2_000
DAY_WINDOW_HOURS = 4
MAX_PLAYERS_PER_SLOT = 30
SLOT_STATUSES = ("booked", "shot", "retake_needed", "done", "cancelled")
ORDER_STATUSES = ("ordered", "paid", "delivered", "cancelled")


def package_price_cents(package: str, sibling: bool) -> int:
    """Fixed package price, sibling orders twenty percent off."""
    if package not in PACKAGE_CENTS:
        raise ValidationError(f"unknown photo package {package!r}")
    price = PACKAGE_CENTS[package]
    if sibling:
        price -= price * SIBLING_DISCOUNT_BPS // 10_000
    return price


def consent_shortfall(players: int, granted: int) -> int:
    """How many granted consents a slot still needs."""
    if players <= 0:
        raise ValidationError("players must be positive")
    if granted < 0:
        raise ValidationError("granted cannot be negative")
    return max(0, players - granted)


DAY_SPEC = spec(
    "photo_days",
    team_name=text(max_length=80),
    photographer_name=text(max_length=80),
    scheduled_at=stamp(),
    slot_minutes=count(minimum=5, maximum=60, default=10),
    backdrop=text(max_length=60, required=False, default=""),
    status=status("scheduled", ("scheduled", "completed", "cancelled")),
    transitions={"scheduled": ("completed", "cancelled")},
)

SLOT_SPEC = spec(
    "photo_slots",
    day_id=ref(),
    squad_label=text(max_length=60),
    starts_at=stamp(),
    players=count(minimum=1, maximum=MAX_PLAYERS_PER_SLOT),
    status=status("booked", SLOT_STATUSES),
    transitions={
        "booked": ("shot", "cancelled"),
        "shot": ("retake_needed", "done"),
        "retake_needed": ("shot", "cancelled"),
    },
)

CONSENT_SPEC = recorded_spec(
    "photo_consents",
    slot_id=ref(),
    player_name=text(max_length=80),
    guardian_name=text(max_length=80),
    granted=count(maximum=1, default=0),
    recorded_at=stamp(),
)

ORDER_SPEC = spec(
    "photo_orders",
    slot_id=ref(),
    customer_name=text(max_length=80),
    customer_email=email(),
    package=text(choices=tuple(PACKAGE_CENTS)),
    price_cents=money(),
    paid_cents=money(default=0),
    ordered_at=stamp(),
    status=status("ordered", ORDER_STATUSES),
    transitions={"ordered": ("paid", "cancelled"), "paid": ("delivered",)},
)

SPECS = specs_of(DAY_SPEC, SLOT_SPEC, CONSENT_SPEC, ORDER_SPEC)
