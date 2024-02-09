"""Gift cards: issue, partial redemption, expiry, and voiding.

Rules unique to this slice:
- Cards are issued in 500-cent steps between 1000 and 20000 cents;
  odd amounts are till errors, not denominations.
- Codes look like ``GC-482910-7`` where the last digit is a check
  digit (sum of the six digits mod 10), so a mistyped code fails
  validation instead of probing someone else's balance.
- A card expires 365 days after issue. Redemption after expiry, of
  more than the balance, or on a void card is refused; redeeming the
  exact balance moves the card to ``redeemed``.
- Every redemption is its own row with the balance after it, so the
  card's history reconciles to the cent. Codes are bearer secrets:
  showing or listing cards needs an operator or above.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline.commands import Args, Command, Context, lister, require, require_int, transitioner
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, money, ref, stamp, status, text

MIN_ISSUE_CENTS = 1_000
MAX_ISSUE_CENTS = 20_000
ISSUE_STEP_CENTS = 500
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
        status("active", ("active", "redeemed", "expired", "void")),
    ),
    unique=("code",),
    status_field="status",
    transitions={
        "active": ("redeemed", "expired", "void"),
        "redeemed": (),
        "expired": (),
        "void": (),
    },
    before_create=_validate_card,
)


def _validate_redemption(store: Store, values: Record) -> None:
    card = store.get("gift_cards", int(values["card_id"]))
    if card["status"] != "active":
        raise ConflictError(f"gift card {card['code']} is {card['status']}")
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

SPECS = {CARD_SPEC.table: CARD_SPEC, REDEMPTION_SPEC.table: REDEMPTION_SPEC}

list_cards = lister("gift_cards", order="expires_at", filters=("status",))
void_card = transitioner("gift_cards", "void")


def _card_by_code(ctx: Context, args: Args) -> Record:
    code = validate_code(require(args, "code"))
    card = ctx.store.find("gift_cards", code=code)
    if card is None:
        raise ConflictError(f"gift card {code} does not exist")
    return card


def issue(ctx: Context, args: Args) -> Record:
    return ctx.store.create(
        "gift_cards",
        {
            "code": require(args, "code"),
            "initial_cents": require_int(args, "initial_cents"),
            "issued_at": require(args, "issued_at"),
            "purchaser_name": require(args, "purchaser_name"),
            "recipient_name": require(args, "recipient_name"),
        },
    )


def show_card(ctx: Context, args: Args) -> Record:
    card = _card_by_code(ctx, args)
    card["redemptions"] = ctx.store.list("gift_card_redemptions", where={"card_id": card["id"]})
    return card


def redeem(ctx: Context, args: Args) -> Record:
    card = _card_by_code(ctx, args)
    amount = require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    with ctx.store.transaction():
        redemption = ctx.store.create(
            "gift_card_redemptions",
            {
                "card_id": card["id"],
                "amount_cents": amount,
                "redeemed_at": require(args, "redeemed_at"),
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


def expire_cards(ctx: Context, args: Args) -> list[Record]:
    """Move active cards past expiry (as of an explicit date) to expired."""
    at = parse_ts(require(args, "at"), "at")
    expired = []
    with ctx.store.transaction():
        for card in ctx.store.list("gift_cards", where={"status": "active"}):
            if parse_ts(str(card["expires_at"])) < at:
                updated = ctx.store.transition("gift_cards", int(card["id"]), "expired")
                updated["forfeited_cents"] = int(card["balance_cents"])
                expired.append(updated)
    return expired


def liability(ctx: Context, _args: Args) -> Record:
    """Outstanding gift-card liability: money owed to card holders."""
    active = ctx.store.list("gift_cards", where={"status": "active"})
    return {
        "active_cards": len(active),
        "outstanding_cents": sum(int(card["balance_cents"]) for card in active),
        "issued_cents": sum(int(card["initial_cents"]) for card in active),
    }


COMMANDS = (
    Command(
        "giftcards issue",
        "Issue a gift card (check-digit code).",
        issue,
        ("code", "initial_cents", "issued_at", "purchaser_name", "recipient_name"),
    ),
    Command("giftcards show", "Show a card and its redemptions.", show_card, ("code",)),
    Command(
        "giftcards list", "List cards by expiry (codes are sensitive).", list_cards, ("status",)
    ),
    Command(
        "giftcards redeem",
        "Redeem part or all of a balance.",
        redeem,
        ("code", "amount_cents", "redeemed_at", "note"),
    ),
    Command("giftcards void", "Void a card (manager only).", void_card, ("id",)),
    Command("giftcards expire", "Expire cards past validity as of a date.", expire_cards, ("at",)),
    Command("giftcards liability", "Outstanding balance owed to holders.", liability),
)
