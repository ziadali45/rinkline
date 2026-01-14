"""Ice auction domain: increments, deposits, and lot specs.

Minimum next bid, deposit due, snipe-window extension, lot
validator, and specs, split from bidding and settlement.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

MIN_INCREMENT_CENTS = 100
SNIPE_WINDOW_MINUTES = 5
MAX_EXTENSIONS = 6
DEPOSIT_BASIS_POINTS = 2_500
DEPOSIT_HOURS = 48
LOT_STATUSES = ("open", "closed", "settled", "unsold", "cancelled")


def minimum_next_bid(highest_cents: int, reserve_cents: int, increment_cents: int) -> int:
    """First bid meets the reserve; later bids clear high + increment."""
    if reserve_cents <= 0:
        raise ValidationError("reserve_cents must be positive")
    if increment_cents < MIN_INCREMENT_CENTS:
        raise ValidationError(f"increment_cents must be at least {MIN_INCREMENT_CENTS}")
    if highest_cents < 0:
        raise ValidationError("highest_cents cannot be negative")
    if highest_cents == 0:
        return reserve_cents
    return highest_cents + increment_cents


def deposit_due_cents(hammer_cents: int) -> int:
    """A quarter of the hammer price, rounded up to the cent."""
    if hammer_cents <= 0:
        raise ValidationError("hammer_cents must be positive")
    return -(-hammer_cents * DEPOSIT_BASIS_POINTS // 10_000)


def extended_close(closes_at: datetime, placed_at: datetime, extensions: int) -> datetime:
    """A bid inside the snipe window pushes the close out once."""
    if extensions >= MAX_EXTENSIONS:
        return closes_at
    if closes_at - placed_at <= timedelta(minutes=SNIPE_WINDOW_MINUTES):
        return closes_at + timedelta(minutes=SNIPE_WINDOW_MINUTES)
    return closes_at


def _check_lot(store: Store, values: Record) -> None:
    opens = parse_ts(str(values["opens_at"]), "opens_at")
    closes = parse_ts(str(values["closes_at"]), "closes_at")
    starts = parse_ts(str(values["slot_starts_at"]), "slot_starts_at")
    ends = parse_ts(str(values["slot_ends_at"]), "slot_ends_at")
    if closes <= opens:
        raise ValidationError("closes_at must be after opens_at")
    if ends <= starts:
        raise ValidationError("slot_ends_at must be after slot_starts_at")
    if closes > starts:
        raise ValidationError("bidding must close before the slot starts")
    if int(values["increment_cents"]) > int(values["reserve_cents"]):
        raise ValidationError("increment_cents cannot exceed the reserve")


LOT_SPEC = spec(
    "auction_lots",
    sheet_label=text(max_length=60),
    slot_starts_at=stamp(),
    slot_ends_at=stamp(),
    opens_at=stamp(),
    closes_at=stamp(),
    reserve_cents=count(minimum=1, maximum=10_000_000),
    increment_cents=count(minimum=MIN_INCREMENT_CENTS, maximum=1_000_000),
    extensions=count(maximum=MAX_EXTENSIONS, default=0),
    winning_bid_cents=money(default=0),
    winner_name=text(max_length=80, required=False, default=""),
    status=status("open", LOT_STATUSES),
    transitions={
        "open": ("closed", "unsold", "cancelled"),
        "closed": ("settled",),
    },
    validate=_check_lot,
)
BID_SPEC = recorded_spec(
    "auction_bids",
    lot_id=ref(),
    bidder_name=text(max_length=80),
    bidder_email=email(),
    amount_cents=count(minimum=1, maximum=10_000_000),
    placed_at=stamp(),
)
SETTLEMENT_SPEC = recorded_spec(
    "auction_settlements",
    lot_id=ref(),
    paid_cents=count(minimum=1, maximum=10_000_000),
    paid_at=stamp(),
    method=text(choices=("card", "transfer", "cash")),
    operator_name=text(max_length=80),
)
SPECS = specs_of(LOT_SPEC, BID_SPEC, SETTLEMENT_SPEC)
