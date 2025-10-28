"""Memberships: plans, member cards, and transfers.

Rules unique to this slice:
- Plans are fixed lengths in days (monthly 30, quarterly 90, annual
  365, family annual 365 for up to four named members on one record)
  at fixed prices in cents. Expiry is always start + plan days; it
  is computed here, never typed in by the operator. Freezing,
  renewal, grace, and reminders live in the lifecycle and history
  slices; this module owns the register itself.
- A member card is a numbered credential (``RL-`` plus six digits),
  one live card per membership, expiring with the membership it
  belongs to — a card never outlives the paid term behind it. The
  first card and a renewal card are free; replacing a lost card
  costs exactly 500 cents, and replacement retires the old card in
  the same transaction so two live numbers never circulate.
- Reporting a card lost kills it at once; a lost card found later
  stays dead and a replacement is issued instead, because a number
  that left the building cannot be trusted again.
- Transferring a membership to another person is a manager act:
  the membership must be live at the explicit transfer date, the
  fee is exactly a tenth of the plan price in cents, the register
  name changes in the same transaction as the transfer row, and
  the approving manager is stamped from the authenticated actor.
  Expired or cancelled memberships do not transfer; they renew or
  rejoin under the new name so the trail stays honest.
- Card numbers and holder names are sensitive: card and transfer
  registers need a manager, while issuing and replacing cards at
  the desk is operator work.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.membership_reminders import (
    PLANS,
    check,
    expiry_for,
    freeze,
    membership_state,
    plan_terms,
    renew,
    renewal_price_cents,
)
from rinkline.memberships_domain import CARD_NUMBER_PATTERN as CARD_NUMBER_PATTERN
from rinkline.memberships_domain import CARD_REASONS as CARD_REASONS
from rinkline.memberships_domain import CARD_SPEC as CARD_SPEC
from rinkline.memberships_domain import MEMBERSHIP_SPEC as MEMBERSHIP_SPEC
from rinkline.memberships_domain import REPLACEMENT_FEE_CENTS as REPLACEMENT_FEE_CENTS
from rinkline.memberships_domain import SPECS as SPECS
from rinkline.memberships_domain import TRANSFER_FEE_DIVISOR as TRANSFER_FEE_DIVISOR
from rinkline.memberships_domain import TRANSFER_SPEC as TRANSFER_SPEC
from rinkline.memberships_domain import card_fee_cents as card_fee_cents
from rinkline.memberships_domain import transfer_fee_cents as transfer_fee_cents
from rinkline.memberships_services import issue_card as issue_card
from rinkline.memberships_services import membership_summary as membership_summary
from rinkline.memberships_services import plans as plans
from rinkline.memberships_services import replace_card as replace_card
from rinkline.memberships_services import report_card_lost as report_card_lost
from rinkline.memberships_services import transfer_membership as transfer_membership

__all__ = [
    "PLANS",
    "check",
    "expiry_for",
    "freeze",
    "membership_state",
    "plan_terms",
    "renew",
    "renewal_price_cents",
]

# -- CLI layer -------------------------------------------------------
add_membership = commands.creator("memberships", ("member_name", "plan", "starts_at"))
list_memberships = commands.lister("memberships", order="expires_at", filters=("plan", "status"))
show_membership = commands.shower("memberships")
cancel_membership = commands.transitioner("memberships", "cancelled")
list_cards = commands.lister(
    "member_cards", order="issued_at", filters=("status",), int_filters=("membership_id",)
)
list_transfers = commands.lister(
    "membership_transfers", order="transferred_at", int_filters=("membership_id",)
)


card_issue = commands.delegate(
    issue_card,
    "membership_id:int",
    "card_number",
    "issued_at",
    "reason?first",
)


card_lost = commands.delegate(report_card_lost, "id:int", "at")


card_replace = commands.delegate(replace_card, "id:int", "card_number", "issued_at")


transfer = commands.delegate(
    transfer_membership,
    "membership_id:int",
    "to_name",
    "transferred_at",
    "reason",
    "@actor",
)


summary = commands.delegate(membership_summary)


COMMANDS = commands.registry(
    "memberships",
    ("plans", "Plan lengths and prices in cents.", plans),
    ("add", "Start a membership (expiry computed).", add_membership),
    ("list", "List memberships by expiry.", list_memberships),
    ("show", "Show one membership.", show_membership),
    ("cancel", "Cancel a membership.", cancel_membership),
    ("card-issue", "Issue a member card.", card_issue),
    ("card-lost", "Report a card lost.", card_lost),
    ("card-replace", "Replace a card; old number dies.", card_replace),
    ("cards", "Member card register (manager).", list_cards),
    ("transfer", "Transfer a live membership (manager).", transfer),
    ("transfers", "Membership transfers (manager).", list_transfers),
    ("summary", "Membership register summary (manager).", summary),
)
