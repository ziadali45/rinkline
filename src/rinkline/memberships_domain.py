"""Domain layer for memberships: constants, pure rules, validators, specs.

Split from ``memberships`` so the declarative half reads separately
from the transactional service functions; ``memberships`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.membership_reminders import MAX_FREEZE_DAYS, PLANS, membership_state, plan_terms
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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
