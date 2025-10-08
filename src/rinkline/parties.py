"""Party bookings: packages, guests, and payments.

Hosts, feedback, swaps, and follow-up calls live in
``parties_hosts``; this module keeps the booking, the guest list,
and the command registry that joins both halves.

Rules unique to this slice:
- Packages price per guest (basic 1500, premium 2400, deluxe 3600
  cents) with a 10-guest minimum charge, parties run 1-3 hours,
  and the group may not exceed 40 guests or the sheet's capacity.
- A booking holds the ice against other parties and public
  sessions on the same sheet; back-to-back is fine, overlap is
  not. The deposit is 25% of the price, rounded up, and a booking
  only confirms once the deposit is actually paid. Payments are
  their own rows checked against the price.
- Cancellation refunds the deposit by notice given: 7+ days full,
  3-6 days half, under 3 days nothing, computed from an explicit
  cancellation date. Guests RSVP against the booked headcount.
- Party hosts are rostered staff — lead, assistant, skate
  marshal — whose window must cover the party with at most 30
  minutes of setup either side, so host hours cannot quietly
  balloon. A confirmed party over 20 guests needs a lead and a
  marshal; the staffing check names what is missing.
- Feedback is taken only after the party ends, rated 1-5 with a
  comment; a rating of 2 or under is flagged for manager review
  in the same transaction, because a unhappy host should be
  called back, not averaged away.
- A party completes only after it ends with no balance owing.
  Host contacts, guest names, host rosters, and feedback
  comments are sensitive and need a manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.parties_followup import (
    feedback_followup,
    feedback_position,
    followup_position,
    host_swap,
    list_followups,
    list_swaps,
    record_followup,
    swap_host,
)
from rinkline.parties_hosts import (
    confirm_host,
    feedback_add,
    feedback_review,
    host_add,
    list_feedback,
    list_hosts,
    party_staffing,
    record_feedback,
    review_feedback,
    roster_host,
    staffing,
)
from rinkline.parties_payments import balance, paid_cents, pay, recorded_payments
from rinkline.parties_services import (
    BOOKING_SPEC,
    DEPOSIT_FRACTION,
    GUEST_SPEC,
    MAX_GUESTS,
    MAX_PARTY_MINUTES,
    MIN_CHARGED_GUESTS,
    MIN_PARTY_MINUTES,
    PACKAGE_CENTS_PER_GUEST,
    SPECS,
    guest_ceiling,
    party_summary,
    quote_cents,
    refund_cents,
)
from rinkline.store import Record

__all__ = [
    "BOOKING_SPEC",
    "COMMANDS",
    "DEPOSIT_FRACTION",
    "GUEST_SPEC",
    "MAX_GUESTS",
    "MAX_PARTY_MINUTES",
    "MIN_CHARGED_GUESTS",
    "MIN_PARTY_MINUTES",
    "PACKAGE_CENTS_PER_GUEST",
    "SPECS",
    "balance",
    "followup_position",
    "guest_ceiling",
    "paid_cents",
    "party_staffing",
    "party_summary",
    "pay",
    "quote_cents",
    "record_feedback",
    "record_followup",
    "recorded_payments",
    "refund_cents",
    "review_feedback",
    "roster_host",
    "swap_host",
]

# -- CLI layer -------------------------------------------------------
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


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Party summary over a window (manager)."""
    start, end = commands.date_window(args)
    return party_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "parties",
    ("quote", "Price and deposit for a package.", quote),
    ("book", "Reserve a party booking.", book),
    ("list", "List bookings (contacts are sensitive).", list_bookings),
    ("show", "Show one booking.", show_booking),
    ("confirm", "Confirm once the deposit is paid.", confirm),
    ("cancel", "Cancel; refund by notice given.", cancel),
    ("pay", "Record a payment against a booking.", pay),
    ("payments", "List payments (manager).", list_payments),
    ("balance", "Balance owed on a booking (manager).", balance),
    ("guests-add", "Add a guest to the list.", add_guest),
    ("guests-list", "Guest list (names are sensitive).", list_guests),
    ("guests-rsvp", "Record a guest RSVP.", rsvp),
    ("amend-guests", "Reprice for a new headcount.", amend_guests),
    ("complete", "Complete a finished, settled party.", complete),
    ("host-add", "Roster a party host.", host_add),
    ("hosts", "Party host roster (manager).", list_hosts),
    ("host-confirm", "Confirm a rostered host.", confirm_host),
    ("staffing", "Host cover for a party.", staffing),
    ("feedback-add", "Record party feedback.", feedback_add),
    ("feedback", "Party feedback (manager).", list_feedback),
    ("feedback-review", "Mark feedback reviewed (manager).", feedback_review),
    ("host-swap", "Swap a rostered host before the party (manager).", host_swap),
    ("host-swaps", "Host swap register (manager).", list_swaps),
    ("feedback-followup", "Record a follow-up call (manager).", feedback_followup),
    ("feedback-followups", "Follow-up call register (manager).", list_followups),
    ("feedback-position", "Follow-up position on feedback (manager).", feedback_position),
    ("summary", "Party summary over a window (manager).", summary),
)
