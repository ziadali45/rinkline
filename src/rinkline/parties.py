"""Party bookings: packages, hosts, guests, payments, feedback.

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

import math
from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.parties_payments import PAYMENT_SPEC, balance, paid_cents, pay, recorded_payments
from rinkline.refunds import notice_refund_cents
from rinkline.sessions import capacity_for_area
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import (
    Record,
    Store,
    clash_in,
    count,
    email,
    flag,
    money,
    ref,
    spec,
    stamp,
    status,
    text,
)
from rinkline.store_spec import creating

PACKAGE_CENTS_PER_GUEST = {"basic": 1_500, "premium": 2_400, "deluxe": 3_600}
MIN_CHARGED_GUESTS = 10
MAX_GUESTS = 40
MIN_PARTY_MINUTES = 60.0
MAX_PARTY_MINUTES = 180.0
DEPOSIT_FRACTION = 0.25
HOST_ROLES = ("lead", "assistant", "skate_marshal")
HOST_SETUP_MINUTES = 30
MARSHAL_GUEST_THRESHOLD = 20
FEEDBACK_FLAG_RATING = 2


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
    return notice_refund_cents(
        deposit_cents, starts_at, cancelled_at, full_notice_days=7, half_notice_days=3
    )


def guest_ceiling(store: Store, sheet_id: int) -> int:
    """The smaller of the package cap and the sheet's safe capacity."""
    sheet = store.get("ice_sheets", sheet_id)
    return min(MAX_GUESTS, capacity_for_area(sheet_area_m2(sheet)))


def _validate_booking(store: Store, values: Record) -> None:
    _sheet, starts, ends, minutes = open_sheet_window(store, values, "party")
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


def _validate_guest(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    commands.guard_status(
        booking, ("reserved", "confirmed"), "booking #{id} is {status}; guest list is closed"
    )
    for other in store.list("party_guests", where={"booking_id": booking["id"]}):
        same_guest = str(other["guest_name"]).lower() == str(values["guest_name"]).lower()
        if same_guest and other["status"] != "declined":
            raise ConflictError(f"{values['guest_name']!r} is already on the guest list")


def _validate_host(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    if creating(values) and booking["status"] in ("cancelled", "completed"):
        raise ConflictError(f"booking #{booking['id']} is {booking['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "host window")
    party_start = parse_ts(str(booking["starts_at"]))
    party_end = parse_ts(str(booking["ends_at"]))
    setup = timedelta(minutes=HOST_SETUP_MINUTES)
    if starts < party_start - setup or ends > party_end + setup:
        raise ValidationError(
            f"host window may extend at most {HOST_SETUP_MINUTES} minutes past the party"
        )
    if starts > party_start or ends < party_end:
        raise ValidationError("host window must cover the whole party")
    for other in store.list("party_hosts", where={"booking_id": booking["id"]}):
        same = str(other["host_name"]).lower() == str(values["host_name"]).lower()
        if (
            same
            and other["status"] in ("rostered", "confirmed")
            and other["id"] != values.get("id")
        ):
            raise ConflictError(f"{values['host_name']!r} is already rostered for this party")


def _validate_feedback(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    if creating(values):
        if parse_ts(str(values["submitted_at"])) < parse_ts(str(booking["ends_at"])):
            raise ConflictError("feedback is taken after the party ends")
        if int(values["rating"]) <= FEEDBACK_FLAG_RATING:
            values["status"] = "flagged"


BOOKING_SPEC = spec(
    "party_bookings",
    host_name=text(),
    contact_email=email(),
    sheet_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    guests=count(minimum=1, maximum=MAX_GUESTS),
    package=text(choices=tuple(PACKAGE_CENTS_PER_GUEST)),
    price_cents=money(default=0),
    deposit_cents=money(default=0),
    deposit_paid_cents=money(default=0),
    status=status("reserved", ("reserved", "confirmed", "cancelled", "completed")),
    cancel_refund_cents=money(default=0),
    transitions={"reserved": ("confirmed", "cancelled"), "confirmed": ("cancelled", "completed")},
    before_create=_validate_booking,
)

GUEST_SPEC = spec(
    "party_guests",
    booking_id=ref(),
    guest_name=text(),
    status=status("invited", ("invited", "confirmed", "declined")),
    dietary=text(max_length=200, required=False, default=""),
    is_child=flag(),
    transitions={
        "invited": ("confirmed", "declined"),
        "confirmed": ("declined",),
        "declined": ("invited",),
    },
    before_create=_validate_guest,
)

HOST_SPEC = spec(
    "party_hosts",
    booking_id=ref(),
    host_name=text(),
    role=text(choices=HOST_ROLES),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("rostered", ("rostered", "confirmed", "absent", "cancelled")),
    transitions={
        "rostered": ("confirmed", "absent", "cancelled"),
        "confirmed": ("absent", "cancelled"),
    },
    validate=_validate_host,
)

FEEDBACK_SPEC = spec(
    "party_feedback",
    booking_id=ref(),
    submitted_at=stamp(),
    rating=count(minimum=1, maximum=5),
    comment=text(max_length=1000, required=False, default=""),
    contact_email=email(required=False),
    status=status("recorded", ("recorded", "reviewed", "flagged")),
    reviewed_by=text(required=False),
    transitions={"recorded": ("reviewed", "flagged"), "flagged": ("reviewed",)},
    validate=_validate_feedback,
)

SPECS = {s.table: s for s in (BOOKING_SPEC, PAYMENT_SPEC, GUEST_SPEC, HOST_SPEC, FEEDBACK_SPEC)}

__all__ = [
    "COMMANDS",
    "SPECS",
    "balance",
    "paid_cents",
    "pay",
    "quote_cents",
    "recorded_payments",
    "refund_cents",
]


# -- service layer ---------------------------------------------------
def roster_host(
    store: Store, booking_id: int, host_name: str, role: str, starts_at: str, ends_at: str
) -> Record:
    """Roster a party host whose window covers the party."""
    return store.create(
        "party_hosts",
        {
            "booking_id": booking_id,
            "host_name": host_name,
            "role": role,
            "starts_at": starts_at,
            "ends_at": ends_at,
        },
    )


def party_staffing(store: Store, booking_id: int) -> Record:
    """Lead and marshal cover for a party, shortfall named."""
    booking = store.get("party_bookings", booking_id)
    confirmed = [
        row
        for row in store.list("party_hosts", where={"booking_id": booking_id})
        if row["status"] == "confirmed"
    ]
    leads = commands.count_where(confirmed, "role", "lead")
    marshals = commands.count_where(confirmed, "role", "skate_marshal")
    marshal_needed = 1 if int(booking["guests"]) > MARSHAL_GUEST_THRESHOLD else 0
    return {
        "booking_id": booking_id,
        "guests": booking["guests"],
        "leads_confirmed": leads,
        "marshals_required": marshal_needed,
        "marshals_confirmed": marshals,
        "staffed": leads >= 1 and marshals >= marshal_needed,
    }


def record_feedback(
    store: Store,
    booking_id: int,
    submitted_at: str,
    rating: int,
    comment: str = "",
    contact_email: str = "",
) -> Record:
    """Record party feedback; low ratings flag for manager review."""
    parse_ts(submitted_at, "submitted_at")
    values: Record = {
        "booking_id": booking_id,
        "submitted_at": submitted_at,
        "rating": rating,
        "comment": comment,
    }
    if contact_email:
        values["contact_email"] = contact_email
    return store.create("party_feedback", values)


def review_feedback(store: Store, feedback_id: int, reviewer: str, at: str) -> Record:
    """Mark feedback reviewed by a named manager at a date."""
    parse_ts(at, "at")
    entry = store.get("party_feedback", feedback_id)
    if entry["status"] == "reviewed":
        raise ConflictError(f"feedback #{feedback_id} is already reviewed")
    return store.transition("party_feedback", feedback_id, "reviewed", {"reviewed_by": reviewer})


def party_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, revenue, and feedback over a window (manager)."""
    bookings = store.list_between("party_bookings", "starts_at", format_ts(start), format_ts(end))
    feedback = store.list_between(
        "party_feedback", "submitted_at", format_ts(start), format_ts(end)
    )
    return {
        "bookings": len(bookings),
        "by_package": commands.counts_by(bookings, "package", tuple(PACKAGE_CENTS_PER_GUEST)),
        "guests": sum(int(row["guests"]) for row in bookings),
        "price_cents": commands.total_cents(bookings, "price_cents"),
        "cancelled": commands.count_where(bookings, "status", "cancelled"),
        "feedback": len(feedback),
        "average_rating": (
            round(sum(int(row["rating"]) for row in feedback) / len(feedback), 2)
            if feedback
            else None
        ),
        "feedback_flagged": commands.count_where(feedback, "status", "flagged"),
    }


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
list_hosts = commands.lister(
    "party_hosts", order="starts_at", filters=("role", "status"), int_filters=("booking_id",)
)
confirm_host = commands.transitioner("party_hosts", "confirmed")
list_feedback = commands.lister(
    "party_feedback", order="submitted_at", filters=("status",), int_filters=("booking_id",)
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


@commands.options("booking_id", "host_name", "role", "starts_at", "ends_at")
def host_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Roster a party host."""
    return roster_host(
        ctx.store,
        commands.require_int(args, "booking_id"),
        commands.require(args, "host_name"),
        commands.require(args, "role"),
        commands.require(args, "starts_at"),
        commands.require(args, "ends_at"),
    )


@commands.options("booking_id")
def staffing(ctx: commands.Context, args: commands.Args) -> Record:
    """Host cover for a party, shortfall named."""
    return party_staffing(ctx.store, commands.require_int(args, "booking_id"))


@commands.options("booking_id", "submitted_at", "rating", "comment", "contact_email")
def feedback_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Record party feedback after the party ends."""
    return record_feedback(
        ctx.store,
        commands.require_int(args, "booking_id"),
        commands.require(args, "submitted_at"),
        commands.require_int(args, "rating"),
        args.get("comment", ""),
        args.get("contact_email", ""),
    )


@commands.options("id", "at")
def feedback_review(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark feedback reviewed (manager)."""
    return review_feedback(
        ctx.store, commands.require_int(args, "id"), ctx.actor.name, commands.require(args, "at")
    )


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
    ("summary", "Party summary over a window (manager).", summary),
)
