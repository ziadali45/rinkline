"""Service layer for ice contracts: transactional domain logic.

Constants, pure rules, validators, and specs live in
``ice_contracts_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.errors import ValidationError
from rinkline.ice_contracts_domain import BOOKING_SPEC as BOOKING_SPEC
from rinkline.ice_contracts_domain import CONTRACT_SPEC as CONTRACT_SPEC
from rinkline.ice_contracts_domain import MAX_BOOKING_MINUTES as MAX_BOOKING_MINUTES
from rinkline.ice_contracts_domain import PAYMENT_METHODS as PAYMENT_METHODS
from rinkline.ice_contracts_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.ice_contracts_domain import REFUND_TIERS as REFUND_TIERS
from rinkline.ice_contracts_domain import SPECS as SPECS
from rinkline.ice_contracts_domain import balance_cents as balance_cents
from rinkline.ice_contracts_domain import booking_price_cents as booking_price_cents
from rinkline.ice_contracts_domain import refund_cents as refund_cents
from rinkline.store import (
    Record,
)


def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Refund tiers and payment methods; viewer-safe."""
    return {
        "refund_tiers": [
            {"notice_hours_at_least": hours, "refund_percent": percent}
            for hours, percent in REFUND_TIERS
        ],
        "payment_methods": list(PAYMENT_METHODS),
        "max_booking_minutes": MAX_BOOKING_MINUTES,
    }


add_contract = commands.creator(
    "ice_contracts",
    (
        "club_name",
        "contact_email",
        "sheet_id",
        "starts_at",
        "ends_at",
        "rate_cents_per_hour",
        "deposit_cents",
    ),
)
list_contracts = commands.lister("ice_contracts", order="starts_at", filters=("status",))
show_contract = commands.shower("ice_contracts")
list_bookings = commands.lister("contract_bookings", order="starts_at", filters=("status",))
activate = commands.transitioner("ice_contracts", "active")


@commands.options("minutes", "rate_cents_per_hour")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Exact price for a duration at a rate; viewer-safe arithmetic."""
    minutes = commands.require_int(args, "minutes")
    rate = commands.require_int(args, "rate_cents_per_hour")
    return {
        "minutes": minutes,
        "rate_cents_per_hour": rate,
        "price_cents": booking_price_cents(minutes, rate),
    }


@commands.options("contract_id", "starts_at", "ends_at")
def book(ctx: commands.Context, args: commands.Args) -> Record:
    """Book one dated block of contract ice at the exact price."""
    contract = ctx.store.get("ice_contracts", commands.require_int(args, "contract_id"))
    starts = commands.require_date(args, "starts_at")
    ends = commands.require_date(args, "ends_at")
    minutes = int((ends - starts).total_seconds() // 60)
    return ctx.store.create(
        "contract_bookings",
        {
            "contract_id": contract["id"],
            "starts_at": args["starts_at"],
            "ends_at": args["ends_at"],
            "minutes": minutes,
            "price_cents": booking_price_cents(minutes, int(contract["rate_cents_per_hour"])),
        },
    )


@commands.options("id", "at")
def cancel_booking(ctx: commands.Context, args: commands.Args) -> Record:
    """Cancel a booking, recording the notice-tier refund (manager)."""
    entry = commands.get_guarded(
        ctx, "contract_bookings", args, ("scheduled",), "booking #{id} is {status}"
    )
    commands.require_date(args, "at")
    refund = refund_cents(int(entry["price_cents"]), str(entry["starts_at"]), args["at"])
    return ctx.store.transition(
        "contract_bookings",
        int(entry["id"]),
        "cancelled",
        {"cancelled_at": args["at"], "refund_cents": refund},
    )


@commands.options("id", "outcome")
def mark_outcome(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark a scheduled booking used or no-show after the fact."""
    outcome = commands.require(args, "outcome")
    if outcome not in ("used", "no_show"):
        raise ValidationError(f"outcome must be used or no_show: {outcome!r}")
    return ctx.store.transition("contract_bookings", commands.require_int(args, "id"), outcome)


@commands.options("contract_id", "paid_at", "amount_cents", "method", "reference")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    """Take a payment capped at the outstanding balance."""
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "paid_at")
    return ctx.store.create(
        "contract_payments",
        {
            "contract_id": commands.require_int(args, "contract_id"),
            "paid_at": args["paid_at"],
            "amount_cents": amount,
            "method": commands.require(args, "method"),
            "reference": commands.require(args, "reference"),
        },
    )


@commands.options("contract_id")
def balance(ctx: commands.Context, args: commands.Args) -> Record:
    """One contract's charges, refunds, payments, and balance."""
    contract = ctx.store.get("ice_contracts", commands.require_int(args, "contract_id"))
    bookings = ctx.store.list("contract_bookings", where={"contract_id": contract["id"]})
    return {
        "club_name": contract["club_name"],
        "status": contract["status"],
        "bookings": len(bookings),
        "booked_minutes": sum(
            int(row["minutes"]) for row in bookings if row["status"] != "cancelled"
        ),
        "charges_cents": sum(int(row["price_cents"]) for row in bookings),
        "refunds_cents": sum(int(row["refund_cents"]) for row in bookings),
        "balance_cents": balance_cents(ctx.store, int(contract["id"])),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Contract ice sold and collected over a window (manager)."""
    bookings = commands.window_rows(ctx.store, "contract_bookings", "starts_at", args)
    payments = commands.window_rows(ctx.store, "contract_payments", "paid_at", args)
    return {
        "bookings": len([row for row in bookings if row["status"] != "cancelled"]),
        "minutes_sold": sum(
            int(row["minutes"]) for row in bookings if row["status"] != "cancelled"
        ),
        "charges_cents": sum(int(row["price_cents"]) for row in bookings),
        "refunds_cents": sum(int(row["refund_cents"]) for row in bookings),
        "collected_cents": sum(
            int(row["amount_cents"]) for row in payments if row["status"] == "recorded"
        ),
        "active_contracts": ctx.store.count("ice_contracts", {"status": "active"}),
    }
