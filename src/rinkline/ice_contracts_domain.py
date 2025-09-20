"""Domain layer for ice contracts: constants, pure rules, validators, specs.

Split from ``ice_contracts_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import (
    Record,
    Spec,
    Store,
    clash_in,
    count,
    email,
    money,
    ref,
    stamp,
    status,
    text,
)
from rinkline.store_spec import specs_of

PAYMENT_METHODS = ("card", "transfer", "cheque", "cash")
REFUND_TIERS = ((168, 100), (72, 75), (24, 50), (0, 0))
MAX_BOOKING_MINUTES = 720


def booking_price_cents(minutes: int, rate_cents_per_hour: int) -> int:
    """Exact whole-cent price, or a refusal to round someone's money."""
    if minutes < 1 or minutes > MAX_BOOKING_MINUTES:
        raise ValidationError(f"booking must be 1-{MAX_BOOKING_MINUTES} minutes: {minutes}")
    if rate_cents_per_hour < 0:
        raise ValidationError("rate_cents_per_hour must not be negative")
    numerator = minutes * rate_cents_per_hour
    if numerator % 60:
        raise ValidationError(
            f"{minutes} minutes at {rate_cents_per_hour} cents/hour is not whole cents"
        )
    return numerator // 60


def refund_cents(price_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-tier refund in whole cents, floored in the rink's favour."""
    notice_seconds = (parse_ts(starts_at) - parse_ts(cancelled_at, "cancelled_at")).total_seconds()
    notice_hours = int(notice_seconds // 3600)
    for threshold, percent in REFUND_TIERS:
        if notice_hours >= threshold:
            return price_cents * percent // 100
    return 0


def _validate_contract(_store: Store, values: Record) -> None:
    if parse_ts(str(values["ends_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("contract ends_at must be after starts_at")


def _sheet_bookings(store: Store, sheet_id: int) -> list[Record]:
    """Live bookings whose contract sits on one sheet, for clash checks."""
    contracts = {
        int(row["id"]): row for row in store.list("ice_contracts", where={"sheet_id": sheet_id})
    }
    return [row for row in store.list("contract_bookings") if int(row["contract_id"]) in contracts]


def _validate_booking(store: Store, values: Record) -> None:
    contract = store.get("ice_contracts", int(values["contract_id"]))
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    if ends <= starts:
        raise ValidationError("booking ends_at must be after starts_at")
    minutes = int((ends - starts).total_seconds() // 60)
    if (ends - starts).total_seconds() != minutes * 60:
        raise ValidationError("bookings are whole minutes; seconds are not sold")
    if int(values["minutes"]) != minutes:
        raise ValidationError("minutes does not match the booking window")
    expected = booking_price_cents(minutes, int(contract["rate_cents_per_hour"]))
    if int(values["price_cents"]) != expected:
        raise ValidationError(f"price_cents must be the exact {expected} for this booking")
    if values["status"] == "scheduled":
        if contract["status"] != "active":
            raise ConflictError(f"contract {contract['club_name']} is {contract['status']}")
        if starts < parse_ts(str(contract["starts_at"])) or ends > parse_ts(
            str(contract["ends_at"])
        ):
            raise ValidationError("booking sits outside the contract window")
        clash = clash_in(
            _sheet_bookings(store, int(contract["sheet_id"])),
            starts,
            ends,
            skip_statuses=("cancelled",),
            exclude_id=values.get("id"),
        )
        if clash is not None:
            raise ConflictError(f"sheet already booked by booking #{clash['id']} then")


def _validate_payment(store: Store, values: Record) -> None:
    contract = store.get("ice_contracts", int(values["contract_id"]))
    if contract["status"] in ("cancelled",):
        raise ConflictError(f"contract {contract['club_name']} is cancelled")
    if values["status"] == "recorded" and "id" not in values:
        owed = balance_cents(store, int(values["contract_id"]))
        if int(values["amount_cents"]) > owed:
            raise ValidationError(f"payment exceeds the {owed} cents outstanding")


def balance_cents(store: Store, contract_id: int) -> int:
    """Charges minus refunds minus payments, all exact cents."""
    bookings = store.list("contract_bookings", where={"contract_id": contract_id})
    # Cancelled bookings stay in charges; their refund comes off
    # below, so the retained cancellation fee remains owed.
    charges = sum(int(row["price_cents"]) for row in bookings)
    refunds = sum(int(row["refund_cents"]) for row in bookings if row["status"] == "cancelled")
    paid = sum(
        int(row["amount_cents"])
        for row in store.list("contract_payments", where={"contract_id": contract_id})
        if row["status"] == "recorded"
    )
    return charges - refunds - paid


CONTRACT_SPEC = Spec(
    table="ice_contracts",
    fields=(
        text("club_name", max_length=80),
        email("contact_email"),
        ref("sheet_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        money("rate_cents_per_hour", maximum=1_000_000),
        count("deposit_cents", maximum=10_000_000, default=0),
        status("draft", ("draft", "active", "suspended", "completed", "cancelled")),
    ),
    transitions={
        "draft": ("active", "cancelled"),
        "active": ("suspended", "completed", "cancelled"),
        "suspended": ("active", "cancelled"),
    },
    validate=_validate_contract,
)

BOOKING_SPEC = Spec(
    table="contract_bookings",
    fields=(
        ref("contract_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("minutes", minimum=1, maximum=MAX_BOOKING_MINUTES),
        money("price_cents"),
        stamp("cancelled_at", required=False),
        money("refund_cents", default=0),
        status("scheduled", ("scheduled", "used", "cancelled", "no_show")),
    ),
    transitions={"scheduled": ("used", "cancelled", "no_show")},
    validate=_validate_booking,
)

PAYMENT_SPEC = Spec(
    table="contract_payments",
    fields=(
        ref("contract_id"),
        stamp("paid_at"),
        money("amount_cents"),
        text("method", choices=PAYMENT_METHODS),
        text("reference", max_length=40),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_payment,
)

SPECS = specs_of(CONTRACT_SPEC, BOOKING_SPEC, PAYMENT_SPEC)
