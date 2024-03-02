"""Party bookings: packages, deposits, and cancellation refunds.

Rules unique to this slice:
- Packages price per guest (basic 1500, premium 2400, deluxe 3600
  cents) with a 10-guest minimum charge, parties run 1-3 hours, and
  the group may not exceed 40 guests or the sheet's safe capacity.
- A booking holds the ice against other parties and public sessions
  on the same sheet; back-to-back is fine, overlap is not.
- The deposit is 25% of the price, rounded up to the cent, and a
  booking only confirms once the deposit is actually paid.
- Cancellation refunds the deposit by notice given: 7+ days full,
  3-6 days half, under 3 days nothing. The refund is computed from
  an explicit cancellation date and stored on the booking.
- Host contact details are sensitive: listing and showing bookings
  needs a manager.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.sessions import capacity_for_area
from rinkline.sheets import sheet_area_m2
from rinkline.store import Record, Spec, Store, clash_in, count, money, ref, stamp, status, text

PACKAGE_CENTS_PER_GUEST = {"basic": 1_500, "premium": 2_400, "deluxe": 3_600}
MIN_CHARGED_GUESTS = 10
MAX_GUESTS = 40
MIN_PARTY_MINUTES = 60.0
MAX_PARTY_MINUTES = 180.0
DEPOSIT_FRACTION = 0.25
EMAIL_PATTERN = r"[^@\s]+@[^@\s]+\.[^@\s]+"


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
    ceiling = min(MAX_GUESTS, capacity_for_area(sheet_area_m2(sheet)))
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

SPECS = {BOOKING_SPEC.table: BOOKING_SPEC}

list_bookings = commands.lister("party_bookings", order="starts_at", filters=("status", "package"))
show_booking = commands.shower("party_bookings")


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


book = commands.creator(
    "party_bookings",
    ("host_name", "contact_email", "sheet_id", "starts_at", "ends_at", "guests", "package"),
)


@commands.options("id", "deposit_paid_cents")
def confirm(ctx: commands.Context, args: commands.Args) -> Record:
    booking = ctx.store.get("party_bookings", commands.require_int(args, "id"))
    paid = commands.require_int(args, "deposit_paid_cents")
    if paid < int(booking["deposit_cents"]):
        raise ValidationError(f"deposit is {booking['deposit_cents']} cents, only {paid} paid")
    return ctx.store.transition(
        "party_bookings", int(booking["id"]), "confirmed", {"deposit_paid_cents": paid}
    )


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    booking = ctx.store.get("party_bookings", commands.require_int(args, "id"))
    cancelled_at = commands.require(args, "cancelled_at")
    refund = refund_cents(
        int(booking["deposit_paid_cents"]), str(booking["starts_at"]), cancelled_at
    )
    updated = ctx.store.transition(
        "party_bookings", int(booking["id"]), "cancelled", {"cancel_refund_cents": refund}
    )
    updated["deposit_forfeited_cents"] = int(booking["deposit_paid_cents"]) - refund
    return updated


COMMANDS = (
    commands.cmd("parties quote", "Price and deposit for a package.", quote),
    commands.cmd("parties book", "Reserve a party booking.", book),
    commands.cmd("parties list", "List bookings (contacts are sensitive).", list_bookings),
    commands.cmd("parties show", "Show one booking.", show_booking),
    commands.cmd("parties confirm", "Confirm once the deposit is paid.", confirm),
    commands.cmd("parties cancel", "Cancel; refund by notice given.", cancel),
)
