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

from rinkline import commands
from rinkline.ticket_resale_services import (
    BOOKING_FEE_BASIS_POINTS,
    CAP_BASIS_POINTS,
    COMMISSION_BASIS_POINTS,
    DISPUTE_OUTCOMES,
    DISPUTE_SPEC,
    LISTING_SPEC,
    LISTING_STATUSES,
    MAX_RESALES_PER_TICKET,
    PAYOUT_SPEC,
    SALE_SPEC,
    SALE_STATUSES,
    SPECS,
    booking_fee_cents,
    buy_ticket,
    list_ticket,
    lodge_dispute,
    pay_seller,
    price_cap_cents,
    refund_event,
    release_payout,
    resale_summary,
    resolve_dispute,
    sale_position,
    seller_payout_cents,
)

__all__ = (
    "BOOKING_FEE_BASIS_POINTS",
    "CAP_BASIS_POINTS",
    "COMMANDS",
    "COMMISSION_BASIS_POINTS",
    "DISPUTE_OUTCOMES",
    "DISPUTE_SPEC",
    "LISTING_SPEC",
    "LISTING_STATUSES",
    "MAX_RESALES_PER_TICKET",
    "PAYOUT_SPEC",
    "SALE_SPEC",
    "SALE_STATUSES",
    "SPECS",
    "board",
    "booking_fee_cents",
    "buy",
    "buy_ticket",
    "catalogue",
    "dispute",
    "list_cmd",
    "list_disputes",
    "list_ticket",
    "lodge_dispute",
    "pay_seller",
    "payout",
    "position",
    "price_cap_cents",
    "refund",
    "refund_event",
    "release",
    "release_payout",
    "resale_summary",
    "resolve",
    "resolve_dispute",
    "sale_position",
    "seller_payout_cents",
    "summary",
    "withdraw",
)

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
