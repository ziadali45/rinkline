"""Ice-time auctions: surplus slots sold to the highest bidder.

Rules unique to this slice:
- A lot is one surplus ice slot with a reserve and a fixed bid
  increment in exact cents. The first bid must meet the reserve;
  every later bid must clear the standing high bid by at least one
  whole increment, so a one-cent snipe can never steal a slot.
- Bidding runs between explicit open and close stamps, and the
  slot itself must start after bidding closes: nobody auctions ice
  that is already being skated on. A bidder may not outbid
  themselves; raising your own high bid only inflates the price
  you pay.
- Anti-sniping: a bid placed inside the final five minutes pushes
  the close five minutes later, at most six times, so a late bid
  always leaves rivals a fair window to answer.
- Closing at or after the (possibly extended) close stamp settles
  the outcome: at or above reserve the high bidder wins, below it
  the lot is unsold. Cancelling is only possible before any bid.
- The winner pays in tranches; a quarter of the hammer price is
  due as deposit within 48 hours of closing, and the lot is only
  settled once payments reach the hammer price to the cent.
  Overpayment is refused rather than banked as credit.
- Bidder names and emails are sensitive: the bid list and the
  summary need a manager; the lot list stays viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.ice_auction_services import (
    BID_SPEC,
    DEPOSIT_BASIS_POINTS,
    DEPOSIT_HOURS,
    LOT_SPEC,
    LOT_STATUSES,
    MAX_EXTENSIONS,
    MIN_INCREMENT_CENTS,
    SETTLEMENT_SPEC,
    SNIPE_WINDOW_MINUTES,
    SPECS,
    auction_summary,
    cancel_lot,
    close_lot,
    create_lot,
    deposit_due_cents,
    extended_close,
    highest_bid,
    lot_position,
    minimum_next_bid,
    place_bid,
    relist_lot,
    settle_lot,
)

__all__ = (
    "BID_SPEC",
    "COMMANDS",
    "DEPOSIT_BASIS_POINTS",
    "DEPOSIT_HOURS",
    "LOT_SPEC",
    "LOT_STATUSES",
    "MAX_EXTENSIONS",
    "MIN_INCREMENT_CENTS",
    "SETTLEMENT_SPEC",
    "SNIPE_WINDOW_MINUTES",
    "SPECS",
    "auction_summary",
    "bid",
    "cancel",
    "cancel_lot",
    "catalogue",
    "close",
    "close_lot",
    "create",
    "create_lot",
    "deposit_due_cents",
    "extended_close",
    "highest_bid",
    "list_bids",
    "list_lots",
    "lot_position",
    "minimum_next_bid",
    "place_bid",
    "position",
    "relist",
    "relist_lot",
    "settle",
    "settle_lot",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    min_increment_cents=MIN_INCREMENT_CENTS,
    snipe_window_minutes=SNIPE_WINDOW_MINUTES,
    max_extensions=MAX_EXTENSIONS,
    deposit_basis_points=DEPOSIT_BASIS_POINTS,
    deposit_hours=DEPOSIT_HOURS,
)
list_lots = commands.lister("auction_lots", order="closes_at", filters=("status",))
create = commands.delegate(
    create_lot,
    "sheet_label",
    "slot_starts_at",
    "slot_ends_at",
    "opens_at",
    "closes_at",
    "reserve_cents:int",
    "increment_cents:int",
)
bid = commands.delegate(
    place_bid, "lot_id:int", "bidder_name", "bidder_email", "amount_cents:int", "placed_at"
)
list_bids = commands.lister(
    "auction_bids", order="amount_cents", filters=("status",), int_filters=("lot_id",)
)
close = commands.delegate(close_lot, "lot_id:int", "at")
cancel = commands.delegate(cancel_lot, "lot_id:int")
relist = commands.delegate(relist_lot, "lot_id:int", "opens_at", "closes_at")
settle = commands.delegate(
    settle_lot, "lot_id:int", "paid_cents:int", "paid_at", "method", "@actor"
)
position = commands.delegate(lot_position, "lot_id:int")
summary = commands.delegate(auction_summary, "window")

COMMANDS = commands.registry(
    "auction",
    ("catalogue", "Auction increment and deposit rules.", catalogue),
    ("lots", "Auction lots.", list_lots),
    ("create-lot", "Open an ice-time lot (manager).", create),
    ("place-bid", "Place a bid on an open lot.", bid),
    ("bids", "Bids on a lot (manager).", list_bids),
    ("close-lot", "Close bidding on a lot (manager).", close),
    ("cancel-lot", "Cancel a lot with no bids (manager).", cancel),
    ("relist-lot", "Relist an unsold lot (manager).", relist),
    ("settle", "Record a winner payment (manager).", settle),
    ("position", "One lot's bidding position.", position),
    ("summary", "Auction summary (manager).", summary),
)
