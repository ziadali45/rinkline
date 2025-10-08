"""Service layer for parties: specs, pricing, and the party summary.

Split from ``parties`` so the declarative and transactional half
reads separately from the CLI wiring; ``parties`` re-exports these
names for existing callers. Hosts and payments keep their own
sibling modules as before.
"""

from __future__ import annotations

import math
from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.parties_followup import FOLLOWUP_SPECS
from rinkline.parties_hosts import HOST_SPECS
from rinkline.parties_payments import PAYMENT_SPEC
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

PACKAGE_CENTS_PER_GUEST = {"basic": 1_500, "premium": 2_400, "deluxe": 3_600}
MIN_CHARGED_GUESTS = 10
MAX_GUESTS = 40
MIN_PARTY_MINUTES = 60.0
MAX_PARTY_MINUTES = 180.0
DEPOSIT_FRACTION = 0.25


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


SPECS = {s.table: s for s in (BOOKING_SPEC, PAYMENT_SPEC, GUEST_SPEC, *HOST_SPECS, *FOLLOWUP_SPECS)}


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
        "host_swaps": len(
            store.list_between(
                "party_host_swaps",
                "swapped_at",
                format_ts(start),
                format_ts(end),
                where={"status": "recorded"},
            )
        ),
        "feedback_followups": len(
            store.list_between(
                "party_feedback_followups",
                "called_at",
                format_ts(start),
                format_ts(end),
                where={"status": "recorded"},
            )
        ),
    }
