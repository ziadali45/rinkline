"""Party bookings: packages, deposits, payments, guests, refunds.

Rules unique to this slice:
- Packages price per guest (basic 1500, premium 2400, deluxe 3600
  cents) with a 10-guest minimum charge, parties run 1-3 hours, and
  the group may not exceed 40 guests or the sheet's safe capacity.
- A booking holds the ice against other parties and public sessions
  on the same sheet; back-to-back is fine, overlap is not.
- The deposit is 25% of the price, rounded up to the cent, and a
  booking only confirms once the deposit is actually paid. Payments
  are their own rows: each one is checked against the price so the
  rink never takes more than the party costs, and the booking's
  paid total is always the sum of recorded payments.
- Cancellation refunds the deposit by notice given: 7+ days full,
  3-6 days half, under 3 days nothing. The refund is computed from
  an explicit cancellation date and stored on the booking; money
  paid beyond the deposit is not the rink's to keep either way.
- Guests RSVP against the booked headcount: confirmed guests may
  not exceed the guests paid for, so the host amends the booking
  (repriced, deposit recomputed) instead of sneaking people in.
- A party completes only after it ends and only with no balance
  outstanding. Host contacts and guest names are sensitive: listing
  bookings, payments, balances, and guests needs a manager.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.sessions import capacity_for_area
from rinkline.sheets import sheet_area_m2
from rinkline.store import (
    Record,
    Spec,
    Store,
    clash_in,
    count,
    flag,
    money,
    ref,
    stamp,
    status,
    text,
)

PACKAGE_CENTS_PER_GUEST = {"basic": 1_500, "premium": 2_400, "deluxe": 3_600}
MIN_CHARGED_GUESTS = 10
MAX_GUESTS = 40
MIN_PARTY_MINUTES = 60.0
MAX_PARTY_MINUTES = 180.0
DEPOSIT_FRACTION = 0.25
EMAIL_PATTERN = r"[^@\s]+@[^@\s]+\.[^@\s]+"
PAYMENT_METHODS = ("card", "cash", "transfer", "gift_card")


def quote_cents(package: str, guests: int) -> tuple[int, int]:
    """Return (price_cents, deposit_cents) for a package and headcount."""
    try:
        per_guest = PACKAGE_CENTS_PER_GUEST[package]
    except KeyError:
        raise ValidationError(f"unknown party package {package!r}") from None
    if not 1 <= guests <= MAX_GUESTS:
        raise ValidationError(f"guests must be 1-{MAX_GUESTS}: {guests}")
    price = per_guest * max(guests, MIN_CHARGED_GUESTS)
    return price, math.ceil(price * DEPOSIT_FRACTION)


def refund_cents(deposit_cents: int, starts_at: str, cancelled_at: str) -> int:
    notice = parse_ts(starts_at) - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=7):
        return deposit_cents
    if notice >= timedelta(days=3):
        return deposit_cents // 2
    return 0


def guest_ceiling(store: Store, sheet_id: int) -> int:
    """The smaller of the package cap and the sheet's safe capacity."""
    sheet = store.get("ice_sheets", sheet_id)
    return min(MAX_GUESTS, capacity_for_area(sheet_area_m2(sheet)))


def _validate_booking(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "party")
    minutes = minutes_between(starts, ends)
    if not MIN_PARTY_MINUTES <= minutes <= MAX_PARTY_MINUTES:
        raise ValidationError(
            f"party must last {MIN_PARTY_MINUTES:g}-{MAX_PARTY_MINUTES:g} minutes"
        )
    ceiling = guest_ceiling(store, int(values["sheet_id"]))
    if int(values["guests"]) > ceiling:
        raise ValidationError(f"{values['guests']} guests exceeds the {ceiling} limit here")
    price, deposit = quote_cents(str(values["package"]), int(values["guests"]))
    values["price_cents"] = price
    values["deposit_cents"] = deposit
    same_sheet = {"sheet_id": values["sheet_id"]}
    clash = clash_in(
        store.list("party_bookings", where=same_sheet), starts, ends, exclude_id=values.get("id")
    )
    if clash is not None:
        raise ConflictError(f"overlaps party booking #{clash['id']}")
    session = clash_in(store.list("sessions", where=same_sheet), starts, ends)
    if session is not None:
        raise ConflictError(f"overlaps session #{session['id']} {session['title']!r}")


BOOKING_SPEC = Spec(
    table="party_bookings",
    fields=(
        text("host_name"),
        text("contact_email", 120, pattern=EMAIL_PATTERN),
        ref("sheet_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("guests", minimum=1, maximum=MAX_GUESTS),
        text("package", choices=tuple(PACKAGE_CENTS_PER_GUEST)),
        money("price_cents", default=0),
        money("deposit_cents", default=0),
        money("deposit_paid_cents", default=0),
        status("reserved", ("reserved", "confirmed", "cancelled", "completed")),
        money("cancel_refund_cents", default=0),
    ),
    transitions={"reserved": ("confirmed", "cancelled"), "confirmed": ("cancelled", "completed")},
    before_create=_validate_booking,
)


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


def _validate_guest(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    commands.guard_status(
        booking, ("reserved", "confirmed"), "booking #{id} is {status}; guest list is closed"
    )
    for other in store.list("party_guests", where={"booking_id": booking["id"]}):
        same_guest = str(other["guest_name"]).lower() == str(values["guest_name"]).lower()
        if same_guest and other["status"] != "declined":
            raise ConflictError(f"{values['guest_name']!r} is already on the guest list")


GUEST_SPEC = Spec(
    table="party_guests",
    fields=(
        ref("booking_id"),
        text("guest_name"),
        status("invited", ("invited", "confirmed", "declined")),
        text("dietary", 200, required=False, default=""),
        flag("is_child"),
    ),
    transitions={
        "invited": ("confirmed", "declined"),
        "confirmed": ("declined",),
        "declined": ("invited",),
    },
    before_create=_validate_guest,
)

SPECS = {spec.table: spec for spec in (BOOKING_SPEC, PAYMENT_SPEC, GUEST_SPEC)}

list_bookings = commands.lister("party_bookings", order="starts_at", filters=("status", "package"))
show_booking = commands.shower("party_bookings")
list_payments = commands.lister("party_payments", order="paid_at", int_filters=("booking_id",))
list_guests = commands.lister("party_guests", order="guest_name", int_filters=("booking_id",))
add_guest = commands.creator("party_guests", ("booking_id", "guest_name", "dietary", "is_child"))
book = commands.creator(
    "party_bookings",
    ("host_name", "contact_email", "sheet_id", "starts_at", "ends_at", "guests", "package"),
)


@commands.options("package", "guests")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    package = commands.require(args, "package")
    guests = commands.require_int(args, "guests")
    price, deposit = quote_cents(package, guests)
    return {
        "package": package,
        "guests": guests,
        "charged_guests": max(guests, MIN_CHARGED_GUESTS),
        "price_cents": price,
        "deposit_cents": deposit,
        "balance_cents": price - deposit,
    }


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


@commands.options("id", "deposit_paid_cents")
def confirm(ctx: commands.Context, args: commands.Args) -> Record:
    """Confirm once recorded payments (or a stated payment) cover deposit."""
    booking = ctx.store.get("party_bookings", commands.require_int(args, "id"))
    recorded = paid_cents(ctx.store, int(booking["id"]))
    stated = commands.optional_int(args, "deposit_paid_cents", 0)
    paid = max(recorded, stated)
    if paid < int(booking["deposit_cents"]):
        raise ValidationError(f"deposit is {booking['deposit_cents']} cents, only {paid} paid")
    return ctx.store.transition(
        "party_bookings", int(booking["id"]), "confirmed", {"deposit_paid_cents": paid}
    )


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    booking = ctx.store.get("party_bookings", commands.require_int(args, "id"))
    cancelled_at = commands.require(args, "cancelled_at")
    paid = max(paid_cents(ctx.store, int(booking["id"])), int(booking["deposit_paid_cents"]))
    deposit_part = min(paid, int(booking["deposit_cents"]))
    refund = refund_cents(deposit_part, str(booking["starts_at"]), cancelled_at)
    updated = ctx.store.transition(
        "party_bookings", int(booking["id"]), "cancelled", {"cancel_refund_cents": refund}
    )
    updated["deposit_forfeited_cents"] = deposit_part - refund
    updated["overpayment_refund_cents"] = paid - deposit_part
    return updated


@commands.options("id", "guests")
def amend_guests(ctx: commands.Context, args: commands.Args) -> Record:
    """Reprice a booking for a new headcount; deposit follows price."""
    booking = commands.get_guarded(
        ctx, "party_bookings", args, ("reserved", "confirmed"), "booking #{id} is {status}"
    )
    guests = commands.require_int(args, "guests")
    ceiling = guest_ceiling(ctx.store, int(booking["sheet_id"]))
    if guests > ceiling:
        raise ValidationError(f"{guests} guests exceeds the {ceiling} limit here")
    confirmed = ctx.store.count(
        "party_guests", {"booking_id": booking["id"], "status": "confirmed"}
    )
    if guests < confirmed:
        raise ValidationError(f"{confirmed} guests already confirmed; cannot amend below that")
    price, deposit = quote_cents(str(booking["package"]), guests)
    updated = ctx.store.update(
        "party_bookings",
        int(booking["id"]),
        {"guests": guests, "price_cents": price, "deposit_cents": deposit},
    )
    paid = paid_cents(ctx.store, int(booking["id"]))
    updated["balance_cents"] = price - paid
    updated["refund_due_cents"] = max(0, paid - price)
    return updated


@commands.options("id", "status")
def rsvp(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an RSVP; confirmations stop at the booked headcount."""
    guest = ctx.store.get("party_guests", commands.require_int(args, "id"))
    target = commands.require(args, "status")
    if target not in ("confirmed", "declined", "invited"):
        raise ValidationError(f"status must be confirmed, declined, or invited: {target!r}")
    if target == "confirmed" and guest["status"] != "confirmed":
        booking = ctx.store.get("party_bookings", int(guest["booking_id"]))
        confirmed = ctx.store.count(
            "party_guests", {"booking_id": booking["id"], "status": "confirmed"}
        )
        if confirmed >= int(booking["guests"]):
            raise ConflictError(f"all {booking['guests']} booked places are already confirmed")
    return ctx.store.transition("party_guests", int(guest["id"]), target)


@commands.options("id", "at")
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a finished party with nothing left owing."""
    booking = commands.get_guarded(
        ctx, "party_bookings", args, ("confirmed",), "booking #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(booking["ends_at"])):
        raise ConflictError(f"party #{booking['id']} ends at {booking['ends_at']}")
    owed = int(booking["price_cents"]) - paid_cents(ctx.store, int(booking["id"]))
    if owed > 0:
        raise ConflictError(f"booking #{booking['id']} still owes {owed} cents")
    updated = ctx.store.transition("party_bookings", int(booking["id"]), "completed")
    updated["guests_confirmed"] = ctx.store.count(
        "party_guests", {"booking_id": booking["id"], "status": "confirmed"}
    )
    return updated


COMMANDS = (
    commands.cmd("parties quote", "Price and deposit for a package.", quote),
    commands.cmd("parties book", "Reserve a party booking.", book),
    commands.cmd("parties list", "List bookings (contacts are sensitive).", list_bookings),
    commands.cmd("parties show", "Show one booking.", show_booking),
    commands.cmd("parties confirm", "Confirm once the deposit is paid.", confirm),
    commands.cmd("parties cancel", "Cancel; refund by notice given.", cancel),
    commands.cmd("parties pay", "Record a payment against a booking.", pay),
    commands.cmd("parties payments", "List payments (manager).", list_payments),
    commands.cmd("parties balance", "Balance owed on a booking (manager).", balance),
    commands.cmd("parties guests-add", "Add a guest to the list.", add_guest),
    commands.cmd("parties guests-list", "Guest list (names are sensitive).", list_guests),
    commands.cmd("parties guests-rsvp", "Record a guest RSVP.", rsvp),
    commands.cmd("parties amend-guests", "Reprice for a new headcount.", amend_guests),
    commands.cmd("parties complete", "Complete a finished, settled party.", complete),
)
