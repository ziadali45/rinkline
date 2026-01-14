"""Service layer for ice_auction: transactional logic over ``ice_auction_domain``.

Split from ``ice_auction`` (ice-time auctions: surplus slots sold to the highest bidder) so the
declarative and transactional half reads separately from the CLI
wiring; ``ice_auction`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.ice_auction_domain import BID_SPEC as BID_SPEC
from rinkline.ice_auction_domain import DEPOSIT_BASIS_POINTS as DEPOSIT_BASIS_POINTS
from rinkline.ice_auction_domain import DEPOSIT_HOURS as DEPOSIT_HOURS
from rinkline.ice_auction_domain import LOT_SPEC as LOT_SPEC
from rinkline.ice_auction_domain import LOT_STATUSES as LOT_STATUSES
from rinkline.ice_auction_domain import MAX_EXTENSIONS as MAX_EXTENSIONS
from rinkline.ice_auction_domain import MIN_INCREMENT_CENTS as MIN_INCREMENT_CENTS
from rinkline.ice_auction_domain import SETTLEMENT_SPEC as SETTLEMENT_SPEC
from rinkline.ice_auction_domain import SNIPE_WINDOW_MINUTES as SNIPE_WINDOW_MINUTES
from rinkline.ice_auction_domain import SPECS as SPECS
from rinkline.ice_auction_domain import _check_lot as _check_lot
from rinkline.ice_auction_domain import deposit_due_cents as deposit_due_cents
from rinkline.ice_auction_domain import extended_close as extended_close
from rinkline.ice_auction_domain import minimum_next_bid as minimum_next_bid
from rinkline.store import Record, Store


def create_lot(
    store: Store,
    sheet_label: str,
    slot_starts_at: str,
    slot_ends_at: str,
    opens_at: str,
    closes_at: str,
    reserve_cents: int,
    increment_cents: int,
) -> Record:
    """Open a lot; the spec hook pins the stamp ordering."""
    return store.add(
        "auction_lots",
        sheet_label=sheet_label,
        slot_starts_at=slot_starts_at,
        slot_ends_at=slot_ends_at,
        opens_at=opens_at,
        closes_at=closes_at,
        reserve_cents=reserve_cents,
        increment_cents=increment_cents,
    )


def highest_bid(store: Store, lot_id: int) -> Record | None:
    """The standing high bid on a lot, or None before any bid."""
    return store.latest(
        "auction_bids", where={"lot_id": lot_id, "status": "recorded"}, order="amount_cents"
    )


def place_bid(
    store: Store,
    lot_id: int,
    bidder_name: str,
    bidder_email: str,
    amount_cents: int,
    placed_at: str,
) -> Record:
    """Place a bid, enforcing reserve, increment, and snipe rules."""
    lot = store.get_in("auction_lots", lot_id, ("open",), "auction lot")
    placed = parse_ts(placed_at, "placed_at")
    opens = parse_ts(str(lot["opens_at"]), "opens_at")
    closes = parse_ts(str(lot["closes_at"]), "closes_at")
    if placed < opens:
        raise ConflictError(f"lot #{lot_id} does not open until {lot['opens_at']}")
    if placed > closes:
        raise ConflictError(f"lot #{lot_id} closed at {lot['closes_at']}")
    standing = highest_bid(store, lot_id)
    highest = int(standing["amount_cents"]) if standing else 0
    if standing is not None and str(standing["bidder_email"]) == bidder_email:
        raise ConflictError("the high bidder cannot outbid themselves")
    floor = minimum_next_bid(highest, int(lot["reserve_cents"]), int(lot["increment_cents"]))
    if amount_cents < floor:
        raise ValidationError(f"bid must be at least {floor} cents")
    bid = store.add(
        "auction_bids",
        lot_id=lot_id,
        bidder_name=bidder_name,
        bidder_email=bidder_email,
        amount_cents=amount_cents,
        placed_at=placed_at,
    )
    slot_start = parse_ts(str(lot["slot_starts_at"]), "slot_starts_at")
    new_close = min(extended_close(closes, placed, int(lot["extensions"])), slot_start)
    if new_close != closes:
        store.patch(
            "auction_lots",
            lot_id,
            closes_at=format_ts(new_close),
            extensions=int(lot["extensions"]) + 1,
        )
    return bid


def close_lot(store: Store, lot_id: int, at: str) -> Record:
    """Close bidding: winner at/above reserve, otherwise unsold."""
    lot = store.get_in("auction_lots", lot_id, ("open",), "auction lot")
    closes = parse_ts(str(lot["closes_at"]), "closes_at")
    if parse_ts(at, "at") < closes:
        raise ConflictError(f"lot #{lot_id} cannot close before {lot['closes_at']}")
    standing = highest_bid(store, lot_id)
    if standing is None or int(standing["amount_cents"]) < int(lot["reserve_cents"]):
        return store.transition("auction_lots", lot_id, "unsold")
    return store.transition(
        "auction_lots",
        lot_id,
        "closed",
        {
            "winning_bid_cents": int(standing["amount_cents"]),
            "winner_name": str(standing["bidder_name"]),
        },
    )


def relist_lot(store: Store, lot_id: int, opens_at: str, closes_at: str) -> Record:
    """Relist an unsold lot under a fresh bidding window."""
    lot = store.get_in("auction_lots", lot_id, ("unsold",), "auction lot")
    return create_lot(
        store,
        str(lot["sheet_label"]),
        str(lot["slot_starts_at"]),
        str(lot["slot_ends_at"]),
        opens_at,
        closes_at,
        int(lot["reserve_cents"]),
        int(lot["increment_cents"]),
    )


def cancel_lot(store: Store, lot_id: int) -> Record:
    """Cancel a lot only while it has attracted no bids."""
    store.get_in("auction_lots", lot_id, ("open",), "auction lot")
    if highest_bid(store, lot_id) is not None:
        raise ConflictError(f"lot #{lot_id} already has bids and cannot be cancelled")
    return store.transition("auction_lots", lot_id, "cancelled")


def settle_lot(
    store: Store, lot_id: int, paid_cents: int, paid_at: str, method: str, operator_name: str
) -> Record:
    """Record a winner payment; settled once the hammer is covered."""
    lot = store.get_in("auction_lots", lot_id, ("closed",), "auction lot")
    hammer = int(lot["winning_bid_cents"])
    already = store.sum_field(
        "auction_settlements", "paid_cents", {"lot_id": lot_id, "status": "recorded"}
    )
    if already + paid_cents > hammer:
        raise ValidationError(
            f"payment exceeds the hammer price: {already} of {hammer} already paid"
        )
    payment = store.add(
        "auction_settlements",
        lot_id=lot_id,
        paid_cents=paid_cents,
        paid_at=paid_at,
        method=method,
        operator_name=operator_name,
    )
    if already + paid_cents == hammer:
        store.transition("auction_lots", lot_id, "settled")
    return payment


def lot_position(store: Store, lot_id: int) -> Record:
    """One lot's standing: high bid, next floor, deposit, paid so far."""
    lot = store.get("auction_lots", lot_id)
    standing = highest_bid(store, lot_id)
    highest = int(standing["amount_cents"]) if standing else 0
    paid = store.sum_field(
        "auction_settlements", "paid_cents", {"lot_id": lot_id, "status": "recorded"}
    )
    hammer = int(lot["winning_bid_cents"])
    return {
        "lot_id": lot_id,
        "status": lot["status"],
        "closes_at": lot["closes_at"],
        "extensions": lot["extensions"],
        "highest_bid_cents": highest,
        "minimum_next_bid_cents": minimum_next_bid(
            highest, int(lot["reserve_cents"]), int(lot["increment_cents"])
        )
        if lot["status"] == "open"
        else None,
        "deposit_due_cents": deposit_due_cents(hammer) if hammer else 0,
        "paid_cents": paid,
        "outstanding_cents": hammer - paid if hammer else 0,
    }


def auction_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bids, hammer money, and sell-through over a window."""
    w = store.window(start, end)
    closed = w.count("auction_lots", "closes_at", status="closed")
    settled = w.count("auction_lots", "closes_at", status="settled")
    unsold = w.count("auction_lots", "closes_at", status="unsold")
    decided = closed + settled + unsold
    return {
        "lots_by_status": w.groups("auction_lots", "status", LOT_STATUSES),
        "bids": w.count("auction_bids", "placed_at"),
        "bid_total_cents": w.total("auction_bids", "amount_cents", "placed_at"),
        "hammer_cents": w.total("auction_lots", "winning_bid_cents", "closes_at"),
        "settlements_cents": w.total("auction_settlements", "paid_cents", "paid_at"),
        "sell_through_basis_points": (closed + settled) * 10_000 // decided if decided else 0,
    }
