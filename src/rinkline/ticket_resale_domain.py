"""Ticket resale domain: price cap, fees, and listing specs.

Cap/booking/commission basis points, payout arithmetic, listing
validator, and specs, split from sales and dispute handling.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

CAP_BASIS_POINTS = 1_000
BOOKING_FEE_BASIS_POINTS = 500
COMMISSION_BASIS_POINTS = 800
MAX_RESALES_PER_TICKET = 2
LISTING_STATUSES = ("listed", "sold", "withdrawn", "expired")
SALE_STATUSES = ("paid", "payout_ready", "paid_out", "disputed", "refunded")
DISPUTE_OUTCOMES = ("buyer_refunded", "seller_paid")


def price_cap_cents(face_value_cents: int) -> int:
    """Face value plus ten percent, floored: the anti-tout ceiling."""
    if face_value_cents <= 0:
        raise ValidationError("face_value_cents must be positive")
    return face_value_cents + face_value_cents * CAP_BASIS_POINTS // 10_000


def booking_fee_cents(price_cents: int) -> int:
    """Five percent of the listed price, floored to the cent."""
    if price_cents <= 0:
        raise ValidationError("price_cents must be positive")
    return price_cents * BOOKING_FEE_BASIS_POINTS // 10_000


def seller_payout_cents(price_cents: int) -> int:
    """Listed price minus the eight percent house commission."""
    if price_cents <= 0:
        raise ValidationError("price_cents must be positive")
    return price_cents - price_cents * COMMISSION_BASIS_POINTS // 10_000


def _check_listing(store: Store, values: Record) -> None:
    cap = price_cap_cents(int(values["face_value_cents"]))
    if int(values["price_cents"]) > cap:
        raise ValidationError(
            f"resale price {values['price_cents']} passes the {cap} cent cap "
            f"on a {values['face_value_cents']} cent ticket"
        )
    if parse_ts(str(values["listed_at"]), "listed_at") >= parse_ts(
        str(values["event_starts_at"]), "event_starts_at"
    ):
        raise ValidationError("a ticket cannot be listed once the event has started")
    for other in store.list("resale_listings", where={"ticket_ref": values["ticket_ref"]}):
        if other["id"] == values.get("id"):
            continue
        if other["status"] == "listed":
            raise ConflictError(f"ticket {values['ticket_ref']!r} is already listed")
        if other["status"] == "sold" and int(values["resale_count"]) <= int(other["resale_count"]):
            raise ConflictError(f"ticket {values['ticket_ref']!r} has already changed hands")


LISTING_SPEC = spec(
    "resale_listings",
    ticket_ref=text(max_length=40),
    event_name=text(max_length=100),
    event_starts_at=stamp(),
    seat_label=text(max_length=40),
    face_value_cents=count(minimum=1, maximum=1_000_000),
    price_cents=count(minimum=1, maximum=1_100_000),
    seller_name=text(max_length=80),
    seller_email=email(),
    resale_count=count(maximum=MAX_RESALES_PER_TICKET, default=0),
    listed_at=stamp(),
    status=status("listed", LISTING_STATUSES),
    transitions={"listed": ("sold", "withdrawn", "expired")},
    validate=_check_listing,
)
SALE_SPEC = spec(
    "resale_sales",
    listing_id=ref(),
    buyer_name=text(max_length=80),
    buyer_email=email(),
    price_cents=count(minimum=1, maximum=1_100_000),
    fee_cents=count(maximum=100_000, default=0),
    bought_at=stamp(),
    status=status("paid", SALE_STATUSES),
    transitions={
        "paid": ("payout_ready", "disputed", "refunded"),
        "payout_ready": ("paid_out", "disputed", "refunded"),
        "disputed": ("paid_out", "refunded"),
    },
)
PAYOUT_SPEC = recorded_spec(
    "resale_payouts",
    sale_id=ref(),
    amount_cents=count(minimum=1, maximum=1_100_000),
    paid_at=stamp(),
    operator_name=text(max_length=80),
)
DISPUTE_SPEC = spec(
    "resale_disputes",
    sale_id=ref(),
    lodged_at=stamp(),
    reason=text(max_length=300),
    outcome=text(required=False, default=""),
    status=status("open", ("open", "resolved")),
    transitions={"open": ("resolved",)},
)
SPECS = specs_of(LISTING_SPEC, SALE_SPEC, PAYOUT_SPEC, DISPUTE_SPEC)
