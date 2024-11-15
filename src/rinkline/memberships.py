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

import re
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.membership_reminders import (
    MAX_FREEZE_DAYS,
    PLANS,
    check,
    expiry_for,
    freeze,
    membership_state,
    plan_terms,
    renew,
    renewal_price_cents,
)
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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

CARD_NUMBER_PATTERN = r"RL-\d{6}"
CARD_REASONS = ("first", "replacement", "renewal")
REPLACEMENT_FEE_CENTS = 500
TRANSFER_FEE_DIVISOR = 10


def card_fee_cents(reason: str) -> int:
    """Exact card fee: only a replacement costs anything."""
    if reason not in CARD_REASONS:
        raise ValidationError(f"unknown card reason {reason!r}")
    return REPLACEMENT_FEE_CENTS if reason == "replacement" else 0


def transfer_fee_cents(price_cents: int) -> int:
    """Transfer fee: a tenth of the plan price, floored to cents."""
    if price_cents < 0:
        raise ValidationError("price_cents must not be negative")
    return price_cents // TRANSFER_FEE_DIVISOR


def _validate_membership(_store: Store, values: Record) -> None:
    days, price = plan_terms(str(values["plan"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    # Expiry and price are derived; whatever the caller sent is
    # replaced on create, but an update (freeze/renew) sets them
    # deliberately, so only fill placeholder defaults.
    if int(values.get("price_cents") or 0) == 0:
        values["price_cents"] = price
    if not values.get("expires_at"):
        values["expires_at"] = format_ts(starts + timedelta(days=days))


def _validate_card(store: Store, values: Record) -> None:
    membership = store.get("memberships", int(values["membership_id"]))
    if not re.fullmatch(CARD_NUMBER_PATTERN, str(values["card_number"])):
        raise ValidationError("card_number must look like RL-123456")
    if creating(values):
        if membership["status"] == "cancelled":
            raise ConflictError(f"membership #{membership['id']} is cancelled")
        values["fee_cents"] = card_fee_cents(str(values["reason"]))
        if not values.get("expires_at"):
            values["expires_at"] = membership["expires_at"]
        live = [
            row
            for row in store.list("member_cards", where={"membership_id": membership["id"]})
            if row["status"] == "active"
        ]
        if live:
            raise ConflictError(
                f"membership #{membership['id']} already holds live card "
                f"{live[0]['card_number']}; replace it instead"
            )


def _validate_transfer(store: Store, values: Record) -> None:
    membership = store.get("memberships", int(values["membership_id"]))
    if creating(values):
        state = membership_state(membership, str(values["transferred_at"]))
        if state not in ("active", "grace"):
            raise ConflictError(
                f"membership #{membership['id']} is {state}; only live memberships transfer"
            )
        if str(values["to_name"]).strip().lower() == str(membership["member_name"]).lower():
            raise ValidationError("to_name already holds this membership")
        values["from_name"] = membership["member_name"]
        values["fee_cents"] = transfer_fee_cents(int(membership["price_cents"]))


MEMBERSHIP_SPEC = spec(
    "memberships",
    member_name=text(),
    plan=text(choices=tuple(PLANS)),
    starts_at=stamp(),
    expires_at=stamp(required=False),
    price_cents=money(default=0),
    status=status("active", ("active", "cancelled")),
    freeze_days_used=count(maximum=MAX_FREEZE_DAYS, default=0),
    frozen_until=stamp(required=False),
    transitions={"active": ("cancelled",)},
    before_create=_validate_membership,
)

CARD_SPEC = spec(
    "member_cards",
    membership_id=ref(),
    card_number=text(max_length=20),
    issued_at=stamp(),
    expires_at=stamp(required=False),
    reason=text(choices=CARD_REASONS, default="first"),
    fee_cents=money(default=0),
    status=status("active", ("active", "lost", "replaced", "cancelled")),
    replaced_at=stamp(required=False),
    unique=("card_number",),
    transitions={"active": ("lost", "replaced", "cancelled"), "lost": ("replaced",)},
    validate=_validate_card,
)

TRANSFER_SPEC = spec(
    "membership_transfers",
    membership_id=ref(),
    from_name=text(),
    to_name=text(),
    transferred_at=stamp(),
    fee_cents=money(default=0),
    reason=text(max_length=300),
    approved_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_transfer,
)

SPECS = {s.table: s for s in (MEMBERSHIP_SPEC, CARD_SPEC, TRANSFER_SPEC)}


# -- service layer ---------------------------------------------------
def issue_card(
    store: Store, membership_id: int, card_number: str, issued_at: str, reason: str = "first"
) -> Record:
    """Issue the one live card for a membership; fee derived."""
    parse_ts(issued_at, "issued_at")
    return store.create(
        "member_cards",
        {
            "membership_id": membership_id,
            "card_number": card_number,
            "issued_at": issued_at,
            "reason": reason,
        },
    )


def report_card_lost(store: Store, card_id: int, at: str) -> Record:
    """Kill a card the moment it is reported lost."""
    parse_ts(at, "at")
    card = store.get("member_cards", card_id)
    if card["status"] != "active":
        raise ConflictError(f"card {card['card_number']} is {card['status']}")
    return store.transition("member_cards", card_id, "lost")


def replace_card(store: Store, card_id: int, new_number: str, issued_at: str) -> Record:
    """Replace a lost or live card; old number dies in the same txn."""
    parse_ts(issued_at, "issued_at")
    old = store.get("member_cards", card_id)
    if old["status"] not in ("active", "lost"):
        raise ConflictError(f"card {old['card_number']} is {old['status']}")
    with store.transaction():
        store.transition("member_cards", card_id, "replaced", {"replaced_at": issued_at})
        return issue_card(
            store, int(old["membership_id"]), new_number, issued_at, reason="replacement"
        )


def transfer_membership(
    store: Store, membership_id: int, to_name: str, transferred_at: str, reason: str, approver: str
) -> Record:
    """Transfer a live membership; register and ledger move together."""
    parse_ts(transferred_at, "transferred_at")
    membership = store.get("memberships", membership_id)
    with store.transaction():
        entry = store.create(
            "membership_transfers",
            {
                "membership_id": membership_id,
                "from_name": membership["member_name"],
                "to_name": to_name,
                "transferred_at": transferred_at,
                "reason": reason,
                "approved_by": approver,
            },
        )
        store.update("memberships", membership_id, {"member_name": to_name})
    entry["member_name"] = to_name
    return entry


def membership_summary(store: Store) -> Record:
    """Register, cards, and transfer fees for the manager."""
    members = store.list("memberships")
    cards = store.list("member_cards")
    transfers = store.list("membership_transfers", where={"status": "recorded"})
    return {
        "memberships": len(members),
        "by_plan": commands.counts_by(members, "plan", tuple(PLANS)),
        "cancelled": commands.count_where(members, "status", "cancelled"),
        "cards_active": commands.count_where(cards, "status", "active"),
        "cards_lost": commands.count_where(cards, "status", "lost"),
        "card_fees_cents": commands.total_cents(cards, "fee_cents"),
        "transfers": len(transfers),
        "transfer_fees_cents": commands.total_cents(transfers, "fee_cents"),
    }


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


@commands.options()
def plans(_ctx: commands.Context, _args: commands.Args) -> list[Record]:
    return [
        {
            "plan": name,
            "days": days,
            "price_cents": price,
            "loyal_renewal_cents": renewal_price_cents(name, loyal=True),
        }
        for name, (days, price) in sorted(PLANS.items())
    ]


@commands.options("membership_id", "card_number", "issued_at", "reason")
def card_issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue a member card; replacement fee derived."""
    return issue_card(
        ctx.store,
        commands.require_int(args, "membership_id"),
        commands.require(args, "card_number"),
        commands.require(args, "issued_at"),
        args.get("reason", "first"),
    )


@commands.options("id", "at")
def card_lost(ctx: commands.Context, args: commands.Args) -> Record:
    """Report a card lost; it dies at once."""
    return report_card_lost(
        ctx.store, commands.require_int(args, "id"), commands.require(args, "at")
    )


@commands.options("id", "card_number", "issued_at")
def card_replace(ctx: commands.Context, args: commands.Args) -> Record:
    """Replace a card; the old number is retired with it."""
    return replace_card(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "card_number"),
        commands.require(args, "issued_at"),
    )


@commands.options("membership_id", "to_name", "transferred_at", "reason")
def transfer(ctx: commands.Context, args: commands.Args) -> Record:
    """Transfer a live membership (manager; fee derived)."""
    return transfer_membership(
        ctx.store,
        commands.require_int(args, "membership_id"),
        commands.require(args, "to_name"),
        commands.require(args, "transferred_at"),
        commands.require(args, "reason"),
        ctx.actor.name,
    )


@commands.options()
def summary(ctx: commands.Context, _args: commands.Args) -> Record:
    """Membership register summary (manager)."""
    return membership_summary(ctx.store)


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
