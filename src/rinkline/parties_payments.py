"""Party payments: recorded payment rows and the money position.

Split from ``parties``; a booking's paid total is always the sum of
these rows, never a number typed onto the booking.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec, Store, money, ref, stamp, status, text

PAYMENT_METHODS = ("card", "cash", "transfer", "gift_card")


def recorded_payments(store: Store, booking_id: int) -> list[Record]:
    return store.list(
        "party_payments", where={"booking_id": booking_id, "status": "recorded"}, order="paid_at"
    )


def paid_cents(store: Store, booking_id: int) -> int:
    return commands.total_cents(recorded_payments(store, booking_id), "amount_cents")


def _validate_payment(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    commands.guard_status(
        booking, ("reserved", "confirmed"), "booking #{id} is {status}; cannot take payment"
    )
    amount = int(values["amount_cents"])
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    already = paid_cents(store, int(booking["id"]))
    if already + amount > int(booking["price_cents"]):
        raise ValidationError(
            f"payment of {amount} exceeds the {int(booking['price_cents']) - already} "
            "cents still owed"
        )
    if parse_ts(str(values["paid_at"]), "paid_at") > parse_ts(str(booking["ends_at"])):
        raise ValidationError("paid_at is after the party ends")


PAYMENT_SPEC = Spec(
    table="party_payments",
    fields=(
        ref("booking_id"),
        money("amount_cents"),
        stamp("paid_at"),
        text("method", choices=PAYMENT_METHODS, default="card"),
        status("recorded", ("recorded", "refunded", "void")),
    ),
    transitions={"recorded": ("refunded", "void")},
    before_create=_validate_payment,
)


@commands.options("booking_id", "amount_cents", "paid_at", "method")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a payment and refresh the booking's paid total atomically."""
    with ctx.store.transaction():
        payment = ctx.store.create(
            "party_payments",
            {
                "booking_id": commands.require_int(args, "booking_id"),
                "amount_cents": commands.require_int(args, "amount_cents"),
                "paid_at": commands.require(args, "paid_at"),
                "method": args.get("method", "card"),
            },
        )
        booking_id = int(payment["booking_id"])
        total = paid_cents(ctx.store, booking_id)
        booking = ctx.store.update("party_bookings", booking_id, {"deposit_paid_cents": total})
    payment["paid_total_cents"] = total
    payment["balance_cents"] = int(booking["price_cents"]) - total
    payment["deposit_covered"] = total >= int(booking["deposit_cents"])
    return payment


@commands.options("id")
def balance(ctx: commands.Context, args: commands.Args) -> Record:
    """Money position of one booking, from payment rows not memory."""
    booking = ctx.store.get("party_bookings", commands.require_int(args, "id"))
    payments = recorded_payments(ctx.store, int(booking["id"]))
    paid = commands.total_cents(payments, "amount_cents")
    return {
        "booking_id": booking["id"],
        "status": booking["status"],
        "price_cents": booking["price_cents"],
        "deposit_cents": booking["deposit_cents"],
        "paid_cents": paid,
        "balance_cents": int(booking["price_cents"]) - paid,
        "deposit_covered": paid >= int(booking["deposit_cents"]),
        "payments": len(payments),
    }
