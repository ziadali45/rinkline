"""Fan-to-fan ticket resale with an anti-tout price cap.

Rules unique to this slice:
- A season or match ticket the holder cannot use may be listed
  for resale at no more than face value plus ten percent, in
  exact cents. The cap is computed from the face value on the
  listing, so a tout cannot argue the arithmetic, and a listing
  priced past the cap is refused inside the creating transaction.
- One live listing per ticket reference: the same seat cannot be
  sold twice from two listings, and relisting after a sale is
  refused because the reference has changed hands for good.
- A listing expires at the event start. Buying after the start,
  or after the seller withdraws, is refused; the buyer pays the
  listed price plus a booking fee of five percent floored to
  the cent, stated before they commit.
- The seller is paid only once the event has started without a
  dispute: payout is the listed price minus the house commission
  of eight percent floored, and a dispute lodged before payout
  freezes the money until a manager resolves it either way.
- A buyer who cannot attend may relist under the same cap, but
  the chain is capped at two resales per reference, so a ticket
  cannot circulate through the exchange all season.
- Refunds follow the event, not the argument: if the event is
  cancelled the buyer is refunded price and fee in full and the
  seller payout is void, recorded as its own row either way.
- Seller and buyer emails are sensitive: listings with contacts,
  payouts, disputes, and the summary need a manager; the public
  listing board shows seat and price without names.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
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


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    cap_basis_points=CAP_BASIS_POINTS,
    booking_fee_basis_points=BOOKING_FEE_BASIS_POINTS,
    commission_basis_points=COMMISSION_BASIS_POINTS,
    max_resales_per_ticket=MAX_RESALES_PER_TICKET,
)
board = commands.lister("resale_listings", order="event_starts_at", filters=("status",))
list_cmd = commands.delegate(
    list_ticket,
    "ticket_ref",
    "event_name",
    "event_starts_at",
    "seat_label",
    "face_value_cents:int",
    "price_cents:int",
    "seller_name",
    "seller_email",
    "listed_at",
)
withdraw = commands.transitioner("resale_listings", "withdrawn")
buy = commands.delegate(buy_ticket, "id:int", "buyer_name", "buyer_email", "bought_at")
position = commands.delegate(sale_position, "id:int")
release = commands.delegate(release_payout, "id:int", "at")
payout = commands.delegate(pay_seller, "id:int", "paid_at", "@actor")
dispute = commands.delegate(lodge_dispute, "id:int", "lodged_at", "reason")
resolve = commands.delegate(resolve_dispute, "id:int", "outcome", "at", "@actor")
list_disputes = commands.lister("resale_disputes", order="lodged_at", filters=("status",))
refund = commands.delegate(refund_event, "event_name", "at")
summary = commands.delegate(resale_summary, "window")

COMMANDS = commands.registry(
    "resale",
    ("catalogue", "Resale cap and fee rules.", catalogue),
    ("board", "Tickets listed for resale.", board),
    ("list", "List a ticket under the cap.", list_cmd),
    ("withdraw", "Withdraw a listing.", withdraw),
    ("buy", "Buy a listed ticket.", buy),
    ("position", "One sale's position (manager).", position),
    ("release-payout", "Release seller payout (manager).", release),
    ("pay-seller", "Pay the seller (manager).", payout),
    ("dispute", "Lodge a dispute; money freezes.", dispute),
    ("disputes", "Resale disputes (manager).", list_disputes),
    ("resolve-dispute", "Resolve a dispute (manager).", resolve),
    ("refund-event", "Refund a cancelled event (manager).", refund),
    ("summary", "Resale summary (manager).", summary),
)
