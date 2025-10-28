"""Service layer for memberships: transactional logic.

Constants, pure rules, validators, and specs live in
``memberships_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.membership_reminders import PLANS, renewal_price_cents
from rinkline.store import Record, Store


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
