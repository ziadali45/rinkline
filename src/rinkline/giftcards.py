"""Gift cards: issue, redemption, top-up, freeze, expiry, transfer.

Rules unique to this slice:
- Cards are issued in 500-cent steps between 1000 and 20000 cents;
  odd amounts are till errors, not denominations.
- Codes look like ``GC-482910-7`` where the last digit is a check
  digit (sum of the six digits mod 10), so a mistyped code fails
  validation instead of probing someone else's balance.
- A card expires 365 days after issue. Redemption after expiry, of
  more than the balance, or on a void or frozen card is refused;
  redeeming the exact balance moves the card to ``redeemed``.
- Every redemption is its own row with the balance after it, so the
  card's history reconciles to the cent. Top-ups follow the same
  ledger discipline, in 500-cent steps, never pushing the balance
  past the 20000-cent ceiling, and a top-up renews validity to a
  year from the top-up when that is later than the current expiry.
- A lost card is frozen by a manager, not voided: freezing blocks
  redemption and top-up while keeping the balance owed, and
  unfreezing restores it. Voiding is for fraud, and is final.
- Transferring a card to a new recipient is a recorded row, not an
  edit, so who held the card when is always answerable. Codes are
  bearer instruments: showing, listing, or reading history needs an
  operator or above, and expiry liability needs a manager.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, money, ref, stamp, status, text

MIN_ISSUE_CENTS = 1_000
MAX_ISSUE_CENTS = 20_000
ISSUE_STEP_CENTS = 500
VALID_DAYS = 365
MIN_TOPUP_CENTS = 500
MAX_TOPUP_CENTS = 10_000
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


def _validate_card(_store: Store, values: Record) -> None:
    values["code"] = validate_code(str(values["code"]))
    initial = int(values["initial_cents"])
    if not MIN_ISSUE_CENTS <= initial <= MAX_ISSUE_CENTS or initial % ISSUE_STEP_CENTS:
        raise ValidationError(
            f"initial_cents must be {MIN_ISSUE_CENTS}-{MAX_ISSUE_CENTS} "
            f"in {ISSUE_STEP_CENTS}-cent steps: {initial}"
        )
    if int(values.get("balance_cents") or 0) == 0:
        values["balance_cents"] = initial
    if not values.get("expires_at"):
        issued = parse_ts(str(values["issued_at"]), "issued_at")
        values["expires_at"] = format_ts(issued + timedelta(days=VALID_DAYS))


CARD_SPEC = Spec(
    table="gift_cards",
    fields=(
        text("code", 20),
        money("initial_cents", maximum=MAX_ISSUE_CENTS),
        money("balance_cents", default=0, maximum=MAX_ISSUE_CENTS),
        stamp("issued_at"),
        stamp("expires_at", required=False),
        text("purchaser_name"),
        text("recipient_name"),
        status("active", ("active", "frozen", "redeemed", "expired", "void")),
    ),
    unique=("code",),
    transitions={
        "active": ("redeemed", "expired", "void", "frozen"),
        "frozen": ("active", "expired", "void"),
    },
    before_create=_validate_card,
)


def _validate_redemption(store: Store, values: Record) -> None:
    card = store.get("gift_cards", int(values["card_id"]))
    commands.guard_status(card, ("active",), f"gift card {card['code']} is {{status}}")
    if parse_ts(str(values["redeemed_at"])) > parse_ts(str(card["expires_at"])):
        raise ConflictError(f"gift card {card['code']} expired at {card['expires_at']}")
    amount = int(values["amount_cents"])
    if amount > int(card["balance_cents"]):
        raise ValidationError(
            f"amount {amount} exceeds balance {card['balance_cents']} on {card['code']}"
        )
    values["balance_after_cents"] = int(card["balance_cents"]) - amount


REDEMPTION_SPEC = Spec(
    table="gift_card_redemptions",
    fields=(
        ref("card_id"),
        money("amount_cents", maximum=MAX_ISSUE_CENTS),
        money("balance_after_cents", default=0, maximum=MAX_ISSUE_CENTS),
        stamp("redeemed_at"),
        text("note", 200, required=False, default=""),
    ),
    before_create=_validate_redemption,
)


def _validate_topup(store: Store, values: Record) -> None:
    card = store.get("gift_cards", int(values["card_id"]))
    commands.guard_status(card, ("active",), f"gift card {card['code']} is {{status}}")
    amount = int(values["amount_cents"])
    if not MIN_TOPUP_CENTS <= amount <= MAX_TOPUP_CENTS or amount % ISSUE_STEP_CENTS:
        raise ValidationError(
            f"top-up must be {MIN_TOPUP_CENTS}-{MAX_TOPUP_CENTS} "
            f"in {ISSUE_STEP_CENTS}-cent steps: {amount}"
        )
    if parse_ts(str(values["topped_up_at"]), "topped_up_at") > parse_ts(str(card["expires_at"])):
        raise ConflictError(f"gift card {card['code']} expired at {card['expires_at']}")
    balance_after = int(card["balance_cents"]) + amount
    if balance_after > MAX_ISSUE_CENTS:
        raise ValidationError(
            f"top-up would take balance to {balance_after}, over the {MAX_ISSUE_CENTS} ceiling"
        )
    values["balance_after_cents"] = balance_after


TOPUP_SPEC = Spec(
    table="gift_card_topups",
    fields=(
        ref("card_id"),
        money("amount_cents", maximum=MAX_TOPUP_CENTS),
        money("balance_after_cents", default=0, maximum=MAX_ISSUE_CENTS),
        stamp("topped_up_at"),
        text("method", choices=("card", "cash", "transfer"), default="card"),
        status("recorded", ("recorded", "reversed")),
    ),
    transitions={"recorded": ("reversed",)},
    before_create=_validate_topup,
)


def _validate_transfer(store: Store, values: Record) -> None:
    card = store.get("gift_cards", int(values["card_id"]))
    commands.guard_status(card, ("active", "frozen"), f"gift card {card['code']} is {{status}}")
    if str(values["to_recipient"]).lower() == str(values["from_recipient"]).lower():
        raise ValidationError("to_recipient already holds this card")


TRANSFER_SPEC = Spec(
    table="gift_card_transfers",
    fields=(
        ref("card_id"),
        text("from_recipient"),
        text("to_recipient"),
        stamp("transferred_at"),
    ),
    before_create=_validate_transfer,
)

SPECS = {spec.table: spec for spec in (CARD_SPEC, REDEMPTION_SPEC, TOPUP_SPEC, TRANSFER_SPEC)}

list_cards = commands.lister("gift_cards", order="expires_at", filters=("status",))
void_card = commands.transitioner("gift_cards", "void")
freeze_card = commands.transitioner("gift_cards", "frozen")
unfreeze_card = commands.transitioner("gift_cards", "active")
issue = commands.creator(
    "gift_cards", ("code", "initial_cents", "issued_at", "purchaser_name", "recipient_name")
)


def _card_by_code(ctx: commands.Context, args: commands.Args) -> Record:
    code = validate_code(commands.require(args, "code"))
    card = ctx.store.find("gift_cards", code=code)
    if card is None:
        raise ConflictError(f"gift card {code} does not exist")
    return card


@commands.options("code")
def show_card(ctx: commands.Context, args: commands.Args) -> Record:
    card = _card_by_code(ctx, args)
    card["redemptions"] = ctx.store.list("gift_card_redemptions", where={"card_id": card["id"]})
    card["topups"] = ctx.store.list("gift_card_topups", where={"card_id": card["id"]})
    return card


@commands.options("code", "amount_cents", "redeemed_at", "note")
def redeem(ctx: commands.Context, args: commands.Args) -> Record:
    card = _card_by_code(ctx, args)
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    with ctx.store.transaction():
        redemption = ctx.store.create(
            "gift_card_redemptions",
            {
                "card_id": card["id"],
                "amount_cents": amount,
                "redeemed_at": commands.require(args, "redeemed_at"),
                "note": args.get("note", ""),
            },
        )
        balance_after = int(redemption["balance_after_cents"])
        changes: dict[str, object] = {"balance_cents": balance_after}
        if balance_after == 0:
            changes["status"] = "redeemed"
        ctx.store.update("gift_cards", int(card["id"]), changes)
    redemption["code"] = card["code"]
    return redemption


@commands.options("code", "amount_cents", "topped_up_at", "method")
def topup(ctx: commands.Context, args: commands.Args) -> Record:
    """Add value in denomination steps and renew validity, atomically."""
    card = _card_by_code(ctx, args)
    topped_up_at = commands.require(args, "topped_up_at")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "gift_card_topups",
            {
                "card_id": card["id"],
                "amount_cents": commands.require_int(args, "amount_cents"),
                "topped_up_at": topped_up_at,
                "method": args.get("method", "card"),
            },
        )
        updated = ctx.store.update(
            "gift_cards",
            int(card["id"]),
            {
                "balance_cents": entry["balance_after_cents"],
                "expires_at": renewed_expiry(str(card["expires_at"]), topped_up_at),
            },
        )
    entry["code"] = card["code"]
    entry["expires_at"] = updated["expires_at"]
    return entry


@commands.options("code")
def history(ctx: commands.Context, args: commands.Args) -> Record:
    """One chronological ledger: redemptions, top-ups, transfers."""
    card = _card_by_code(ctx, args)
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
    card = _card_by_code(ctx, args)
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


COMMANDS = (
    commands.cmd("giftcards issue", "Issue a gift card (check-digit code).", issue),
    commands.cmd("giftcards show", "Show a card and its redemptions.", show_card),
    commands.cmd("giftcards list", "List cards by expiry (codes are sensitive).", list_cards),
    commands.cmd("giftcards redeem", "Redeem part or all of a balance.", redeem),
    commands.cmd("giftcards topup", "Top up a balance; validity renews.", topup),
    commands.cmd("giftcards freeze", "Freeze a lost card (manager only).", freeze_card),
    commands.cmd("giftcards unfreeze", "Unfreeze a card (manager only).", unfreeze_card),
    commands.cmd("giftcards history", "Chronological card ledger.", history),
    commands.cmd("giftcards transfer", "Transfer a card to a new recipient.", transfer),
    commands.cmd("giftcards void", "Void a card (manager only).", void_card),
    commands.cmd("giftcards expire", "Expire cards past validity as of a date.", expire_cards),
    commands.cmd("giftcards expiring", "Balances expiring within a window.", expiring),
    commands.cmd("giftcards liability", "Outstanding balance owed to holders.", liability),
)
