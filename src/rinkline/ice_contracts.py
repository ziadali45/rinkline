"""Contract ice: clubs buying recurring sheet time by the hour.

Rules unique to this slice:
- Money is exact or refused. A booking's price is minutes times
  the hourly rate over sixty, and if that does not divide to whole
  cents the booking is rejected rather than rounded: the club and
  the rink must be able to recompute the same number by hand.
- A booking must sit inside its contract window on an active
  contract, and two live bookings for the same sheet never overlap,
  whoever owns them. Back-to-back bookings share an edge, not ice.
- Cancellation refunds follow notice tiers measured in whole hours
  before the start: a week or more refunds in full, three days
  refunds three quarters, one day refunds half, inside a day the
  ice was held and nothing comes back. The refund is recorded on
  the booking, not netted away invisibly.
- Payments are capped at the outstanding balance: charges for live
  and used bookings, minus recorded refunds, minus payments already
  taken. Overpaying a contract is a data error, not a tip.
- Rates and the refund tiers are viewer-safe. Booking and taking
  payment need an operator; creating contracts, cancelling with a
  refund, and every register or balance view need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.ice_contracts_services import (
    BOOKING_SPEC,
    CONTRACT_SPEC,
    MAX_BOOKING_MINUTES,
    PAYMENT_METHODS,
    PAYMENT_SPEC,
    REFUND_TIERS,
    SPECS,
    activate,
    add_contract,
    balance,
    balance_cents,
    book,
    booking_price_cents,
    cancel_booking,
    catalogue,
    list_bookings,
    list_contracts,
    mark_outcome,
    pay,
    quote,
    refund_cents,
    show_contract,
    summary,
)

__all__ = (
    "BOOKING_SPEC",
    "COMMANDS",
    "CONTRACT_SPEC",
    "MAX_BOOKING_MINUTES",
    "PAYMENT_METHODS",
    "PAYMENT_SPEC",
    "REFUND_TIERS",
    "SPECS",
    "activate",
    "add_contract",
    "balance",
    "balance_cents",
    "book",
    "booking_price_cents",
    "cancel_booking",
    "catalogue",
    "list_bookings",
    "list_contracts",
    "mark_outcome",
    "pay",
    "quote",
    "refund_cents",
    "show_contract",
    "summary",
)

COMMANDS = (
    commands.cmd("ice-contracts catalogue", "Refund tiers and methods.", catalogue),
    commands.cmd("ice-contracts quote", "Exact booking price.", quote),
    commands.cmd("ice-contracts add", "Add a club contract (manager).", add_contract),
    commands.cmd("ice-contracts list", "List contracts (manager).", list_contracts),
    commands.cmd("ice-contracts show", "Show one contract (manager).", show_contract),
    commands.cmd("ice-contracts activate", "Activate a contract (manager).", activate),
    commands.cmd("ice-contracts book", "Book contract ice.", book),
    commands.cmd("ice-contracts bookings", "List bookings (manager).", list_bookings),
    commands.cmd("ice-contracts cancel-booking", "Cancel with refund (manager).", cancel_booking),
    commands.cmd("ice-contracts outcome", "Mark used or no-show.", mark_outcome),
    commands.cmd("ice-contracts pay", "Take a contract payment.", pay),
    commands.cmd("ice-contracts balance", "Contract balance (manager).", balance),
    commands.cmd("ice-contracts summary", "Contract ice summary (manager).", summary),
)
