"""Gift-card codes and ledger reporting.

Check-digit codes, validity renewal, the chronological ledger, expiry
exposure, and outstanding liability live here; ``giftcards`` keeps the
card lifecycle commands and re-exports these names.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

VALID_DAYS = 365
_CODE_RE = re.compile(r"GC-(\d{6})-(\d)")


def check_digit(six_digits: str) -> int:
    return sum(int(char) for char in six_digits) % 10


def validate_code(code: str) -> str:
    match = _CODE_RE.fullmatch(code.strip().upper())
    if match is None:
        raise ValidationError(f"gift card code must look like GC-123456-7: {code!r}")
    digits, given = match.group(1), int(match.group(2))
    if check_digit(digits) != given:
        raise ValidationError(f"gift card code {code!r} has a bad check digit")
    return f"GC-{digits}-{given}"


def make_code(six_digits: str) -> str:
    if not re.fullmatch(r"\d{6}", six_digits):
        raise ValidationError(f"code body must be six digits: {six_digits!r}")
    return f"GC-{six_digits}-{check_digit(six_digits)}"


def renewed_expiry(current_expires_at: str, topped_up_at: str) -> str:
    """A top-up extends validity to a year out, never shortens it."""
    candidate = parse_ts(topped_up_at, "topped_up_at") + timedelta(days=VALID_DAYS)
    return format_ts(max(parse_ts(current_expires_at), candidate))


def card_by_code(ctx: commands.Context, args: commands.Args) -> Record:
    code = validate_code(commands.require(args, "code"))
    card = ctx.store.find("gift_cards", code=code)
    if card is None:
        raise ConflictError(f"gift card {code} does not exist")
    return card


@commands.options("code")
def history(ctx: commands.Context, args: commands.Args) -> Record:
    """One chronological ledger: redemptions, top-ups, transfers."""
    card = card_by_code(ctx, args)
    events: list[Record] = []
    for row in ctx.store.list("gift_card_redemptions", where={"card_id": card["id"]}):
        events.append(
            {
                "kind": "redemption",
                "at": row["redeemed_at"],
                "amount_cents": -int(row["amount_cents"]),
                "balance_after_cents": row["balance_after_cents"],
            }
        )
    for row in ctx.store.list("gift_card_topups", where={"card_id": card["id"]}):
        events.append(
            {
                "kind": "topup",
                "at": row["topped_up_at"],
                "amount_cents": int(row["amount_cents"]),
                "balance_after_cents": row["balance_after_cents"],
            }
        )
    for row in ctx.store.list("gift_card_transfers", where={"card_id": card["id"]}):
        events.append(
            {
                "kind": "transfer",
                "at": row["transferred_at"],
                "amount_cents": 0,
                "from_recipient": row["from_recipient"],
                "to_recipient": row["to_recipient"],
            }
        )
    events.sort(key=lambda event: str(event["at"]))
    return {
        "code": card["code"],
        "status": card["status"],
        "balance_cents": card["balance_cents"],
        "expires_at": card["expires_at"],
        "recipient_name": card["recipient_name"],
        "events": events,
    }


@commands.options("code", "to_recipient", "transferred_at")
def transfer(ctx: commands.Context, args: commands.Args) -> Record:
    card = card_by_code(ctx, args)
    with ctx.store.transaction():
        moved = ctx.store.create(
            "gift_card_transfers",
            {
                "card_id": card["id"],
                "from_recipient": card["recipient_name"],
                "to_recipient": commands.require(args, "to_recipient"),
                "transferred_at": commands.require(args, "transferred_at"),
            },
        )
        ctx.store.update("gift_cards", int(card["id"]), {"recipient_name": moved["to_recipient"]})
    moved["code"] = card["code"]
    return moved


@commands.options("at")
def expire_cards(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Move active cards past expiry (as of an explicit date) to expired."""
    at = parse_ts(commands.require(args, "at"), "at")
    expired = []
    with ctx.store.transaction():
        for card in ctx.store.list("gift_cards", where={"status": "active"}):
            if parse_ts(str(card["expires_at"])) < at:
                updated = ctx.store.transition("gift_cards", int(card["id"]), "expired")
                updated["forfeited_cents"] = int(card["balance_cents"])
                expired.append(updated)
    return expired


@commands.options("at", "within_days")
def expiring(ctx: commands.Context, args: commands.Args) -> Record:
    """Balances expiring soon, so holders can be warned before loss."""
    at = commands.require_date(args, "at")
    within = commands.require_int(args, "within_days")
    if not 1 <= within <= 365:
        raise ValidationError(f"within_days must be 1-365: {within}")
    horizon = at + timedelta(days=within)
    cards = [
        card
        for card in ctx.store.list("gift_cards", order="expires_at")
        if card["status"] in ("active", "frozen")
        and at <= parse_ts(str(card["expires_at"])) <= horizon
    ]
    return {
        "at": args["at"],
        "within_days": within,
        "cards": cards,
        "liability_at_risk_cents": commands.total_cents(cards, "balance_cents"),
    }


@commands.options()
def liability(ctx: commands.Context, _args: commands.Args) -> Record:
    """Outstanding gift-card liability: money owed to card holders."""
    active = ctx.store.list("gift_cards", where={"status": "active"})
    frozen = ctx.store.list("gift_cards", where={"status": "frozen"})
    return {
        "active_cards": len(active),
        "outstanding_cents": commands.total_cents(active, "balance_cents"),
        "issued_cents": commands.total_cents(active, "initial_cents"),
        "frozen_cards": len(frozen),
        "frozen_cents": commands.total_cents(frozen, "balance_cents"),
    }
