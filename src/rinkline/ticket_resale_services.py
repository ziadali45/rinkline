"""Service layer for ticket_resale: transactional logic over ``ticket_resale_domain``.

Split from ``ticket_resale`` (fan-to-fan ticket resale with an anti-tout price cap) so the
declarative and transactional half reads separately from the CLI
wiring; ``ticket_resale`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.ticket_resale_domain import BOOKING_FEE_BASIS_POINTS as BOOKING_FEE_BASIS_POINTS
from rinkline.ticket_resale_domain import CAP_BASIS_POINTS as CAP_BASIS_POINTS
from rinkline.ticket_resale_domain import COMMISSION_BASIS_POINTS as COMMISSION_BASIS_POINTS
from rinkline.ticket_resale_domain import DISPUTE_OUTCOMES as DISPUTE_OUTCOMES
from rinkline.ticket_resale_domain import DISPUTE_SPEC as DISPUTE_SPEC
from rinkline.ticket_resale_domain import LISTING_SPEC as LISTING_SPEC
from rinkline.ticket_resale_domain import LISTING_STATUSES as LISTING_STATUSES
from rinkline.ticket_resale_domain import MAX_RESALES_PER_TICKET as MAX_RESALES_PER_TICKET
from rinkline.ticket_resale_domain import PAYOUT_SPEC as PAYOUT_SPEC
from rinkline.ticket_resale_domain import SALE_SPEC as SALE_SPEC
from rinkline.ticket_resale_domain import SALE_STATUSES as SALE_STATUSES
from rinkline.ticket_resale_domain import SPECS as SPECS
from rinkline.ticket_resale_domain import _check_listing as _check_listing
from rinkline.ticket_resale_domain import booking_fee_cents as booking_fee_cents
from rinkline.ticket_resale_domain import price_cap_cents as price_cap_cents
from rinkline.ticket_resale_domain import seller_payout_cents as seller_payout_cents


def list_ticket(
    store: Store,
    ticket_ref: str,
    event_name: str,
    event_starts_at: str,
    seat_label: str,
    face_value_cents: int,
    price_cents: int,
    seller_name: str,
    seller_email: str,
    listed_at: str,
) -> Record:
    """List a ticket under the cap; the spec hook pins the rules."""
    prior = [
        row
        for row in store.list("resale_listings", where={"ticket_ref": ticket_ref})
        if row["status"] == "sold"
    ]
    if len(prior) >= MAX_RESALES_PER_TICKET:
        raise ConflictError(f"ticket {ticket_ref!r} has already been resold {len(prior)} times")
    return store.add(
        "resale_listings",
        ticket_ref=ticket_ref,
        event_name=event_name,
        event_starts_at=event_starts_at,
        seat_label=seat_label,
        face_value_cents=face_value_cents,
        price_cents=price_cents,
        seller_name=seller_name,
        seller_email=seller_email,
        resale_count=len(prior),
        listed_at=listed_at,
    )


def buy_ticket(
    store: Store, listing_id: int, buyer_name: str, buyer_email: str, bought_at: str
) -> Record:
    """Buy a listed ticket; price plus fee, never after the start."""
    listing = store.get_in("resale_listings", listing_id, ("listed",), "listing")
    if parse_ts(bought_at, "bought_at") >= parse_ts(
        str(listing["event_starts_at"]), "event_starts_at"
    ):
        store.transition("resale_listings", listing_id, "expired")
        raise ConflictError("the event has started; the listing has expired")
    if str(listing["seller_email"]).lower() == buyer_email.lower():
        raise ValidationError("a seller cannot buy their own listing")
    price = int(listing["price_cents"])
    sale = store.add(
        "resale_sales",
        listing_id=listing_id,
        buyer_name=buyer_name,
        buyer_email=buyer_email,
        price_cents=price,
        fee_cents=booking_fee_cents(price),
        bought_at=bought_at,
    )
    store.transition("resale_listings", listing_id, "sold")
    sale["total_charged_cents"] = price + int(sale["fee_cents"])
    return sale


def sale_position(store: Store, sale_id: int) -> Record:
    """One sale: charged, payout due, dispute state, refund value."""
    sale = store.get("resale_sales", sale_id)
    listing = store.get("resale_listings", int(sale["listing_id"]))
    paid_out = store.sum_field(
        "resale_payouts", "amount_cents", {"sale_id": sale_id, "status": "recorded"}
    )
    return {
        "sale_id": sale_id,
        "status": sale["status"],
        "ticket_ref": listing["ticket_ref"],
        "price_cents": sale["price_cents"],
        "fee_cents": sale["fee_cents"],
        "total_charged_cents": int(sale["price_cents"]) + int(sale["fee_cents"]),
        "seller_payout_cents": seller_payout_cents(int(sale["price_cents"])),
        "paid_out_cents": paid_out,
        "refund_cents": int(sale["price_cents"]) + int(sale["fee_cents"])
        if sale["status"] == "refunded"
        else 0,
    }


def release_payout(store: Store, sale_id: int, at: str) -> Record:
    """Mark a sale payout-ready once the event has started cleanly."""
    sale = store.get_in("resale_sales", sale_id, ("paid",), "sale")
    listing = store.get("resale_listings", int(sale["listing_id"]))
    if parse_ts(at, "at") < parse_ts(str(listing["event_starts_at"]), "event_starts_at"):
        raise ConflictError(f"payout waits until the event starts at {listing['event_starts_at']}")
    return store.transition("resale_sales", sale_id, "payout_ready")


def pay_seller(store: Store, sale_id: int, paid_at: str, operator: str) -> Record:
    """Pay the seller the computed payout, exactly once."""
    store.get_in("resale_sales", sale_id, ("payout_ready",), "sale")
    amount = seller_payout_cents(int(store.get("resale_sales", sale_id)["price_cents"]))
    row = store.add(
        "resale_payouts",
        sale_id=sale_id,
        amount_cents=amount,
        paid_at=paid_at,
        operator_name=operator,
    )
    store.transition("resale_sales", sale_id, "paid_out")
    return row


def lodge_dispute(store: Store, sale_id: int, lodged_at: str, reason: str) -> Record:
    """Freeze a sale's money behind a named dispute."""
    store.get_in("resale_sales", sale_id, ("paid", "payout_ready"), "sale")
    if len(reason.strip()) < 10:
        raise ValidationError("dispute reason needs at least 10 characters")
    row = store.add("resale_disputes", sale_id=sale_id, lodged_at=lodged_at, reason=reason)
    store.transition("resale_sales", sale_id, "disputed")
    return row


def resolve_dispute(store: Store, dispute_id: int, outcome: str, at: str, operator: str) -> Record:
    """Resolve a dispute: refund the buyer or pay the seller."""
    dispute = store.get_in("resale_disputes", dispute_id, ("open",), "dispute")
    if outcome not in DISPUTE_OUTCOMES:
        raise ValidationError(f"outcome must be one of {DISPUTE_OUTCOMES}: {outcome!r}")
    sale_id = int(dispute["sale_id"])
    if outcome == "buyer_refunded":
        store.transition("resale_sales", sale_id, "refunded")
    else:
        amount = seller_payout_cents(int(store.get("resale_sales", sale_id)["price_cents"]))
        store.add(
            "resale_payouts",
            sale_id=sale_id,
            amount_cents=amount,
            paid_at=at,
            operator_name=operator,
        )
        store.transition("resale_sales", sale_id, "paid_out")
    return store.transition("resale_disputes", dispute_id, "resolved", {"outcome": outcome})


def refund_event(store: Store, event_name: str, at: str) -> Record:
    """Refund every unpaid-out sale for a cancelled event in full."""
    parse_ts(at, "at")
    refunded = 0
    total = 0
    for listing in store.list("resale_listings", where={"event_name": event_name}):
        if listing["status"] == "listed":
            store.transition("resale_listings", int(listing["id"]), "expired")
        for sale in store.list("resale_sales", where={"listing_id": listing["id"]}):
            if sale["status"] in ("paid", "payout_ready"):
                store.transition("resale_sales", int(sale["id"]), "refunded")
                refunded += 1
                total += int(sale["price_cents"]) + int(sale["fee_cents"])
    return {"event_name": event_name, "sales_refunded": refunded, "refund_cents": total}


def resale_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Listings, sales, fees, payouts, and disputes over a window."""
    w = store.window(start, end)
    sales = w.rows("resale_sales", "bought_at")
    return {
        "listings": w.count("resale_listings", "listed_at"),
        "listings_by_status": w.groups("resale_listings", "status", LISTING_STATUSES),
        "sales": len(sales),
        "sales_by_status": w.groups("resale_sales", "status", SALE_STATUSES),
        "price_cents": w.total("resale_sales", "price_cents", "bought_at"),
        "fees_cents": w.total("resale_sales", "fee_cents", "bought_at"),
        "payouts_cents": w.total("resale_payouts", "amount_cents", "paid_at"),
        "disputes_open": store.count("resale_disputes", {"status": "open"}),
        "average_markup_basis_points": _average_markup(store, sales),
    }


def _average_markup(store: Store, sales: list[Record]) -> int:
    """Mean markup over face value across window sales, in bp."""
    if not sales:
        return 0
    total = 0
    for sale in sales:
        listing = store.get("resale_listings", int(sale["listing_id"]))
        face = int(listing["face_value_cents"])
        total += (int(sale["price_cents"]) - face) * 10_000 // face
    return total // len(sales)
