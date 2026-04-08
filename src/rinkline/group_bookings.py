"""Session capacity rules and organised group bookings.

Capacity, admission pricing, session/admission validation, and
refunds moved here from ``sessions`` so that module keeps the
session register; this module owns how many skaters the ice holds
and bookings for whole groups at once.

Group rules unique to this slice:
- A group is 10-200 skaters for 60-240 minutes, never beyond the
  sheet's safe capacity from its area. Price is 900 cents per
  skater with a tier discount computed exactly: 10% from 25
  skaters, 20% from 50, rounded to the cent on the total.
- The booking holds the ice against public sessions, parties, and
  other groups on the same sheet; back-to-back is fine.
- The deposit is 25% of the price rounded up, payments accumulate
  and confirm the booking once the deposit is covered, and never
  pass the price. Cancellation refunds paid money by notice:
  14+ days in full, 7-13 days half, inside a week nothing.
- Check-in counts heads actually through the door, at most the
  booked skaters, inside a window from 30 minutes before the
  start to the end. Organiser emails are sensitive: booking
  reads and the summary need a manager, the quote is viewer-safe.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import Record, Store, clash_in
from rinkline.store_spec import Spec, count, email, money, ref, specs_of, stamp, status, text
from rinkline.units import notice_refund_cents

M2_PER_SKATER = 8.0
MIN_SESSION_MINUTES = 30.0
MAX_SESSION_MINUTES = 240.0
CATEGORY_FACTOR = {"adult": 1.0, "child": 0.6, "concession": 0.75}

GROUP_CENTS_PER_SKATER = 900
MIN_GROUP_SKATERS = 10
MAX_GROUP_SKATERS = 200
MIN_GROUP_MINUTES = 60.0
MAX_GROUP_MINUTES = 240.0
GROUP_DEPOSIT_FRACTION = 0.25
CHECK_IN_EARLY_MINUTES = 30


def capacity_for_area(area_m2: float) -> int:
    return max(1, int(area_m2 // M2_PER_SKATER))


def admission_price_cents(base_price_cents: int, category: str) -> int:
    try:
        factor = CATEGORY_FACTOR[category]
    except KeyError:
        raise ValidationError(f"unknown admission category {category!r}") from None
    return round(base_price_cents * factor)


def group_quote_cents(skaters: int) -> tuple[int, int, int]:
    """Return (price_cents, deposit_cents, discount_pct) for a group."""
    if not MIN_GROUP_SKATERS <= skaters <= MAX_GROUP_SKATERS:
        raise ValidationError(
            f"group skaters must be {MIN_GROUP_SKATERS}-{MAX_GROUP_SKATERS}: {skaters}"
        )
    discount_pct = 20 if skaters >= 50 else 10 if skaters >= 25 else 0
    price = round(skaters * GROUP_CENTS_PER_SKATER * (100 - discount_pct) / 100)
    return price, math.ceil(price * GROUP_DEPOSIT_FRACTION), discount_pct


def group_refund_cents(paid_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Groups refund in full at 14+ days notice, half at 7-13 days."""
    return notice_refund_cents(
        paid_cents, starts_at, cancelled_at, full_notice_days=14, half_notice_days=7
    )


def _validate_group(store: Store, values: Record) -> None:
    sheet, starts, ends, minutes = open_sheet_window(store, values, "group booking")
    if not MIN_GROUP_MINUTES <= minutes <= MAX_GROUP_MINUTES:
        raise ValidationError(
            f"group booking must last {MIN_GROUP_MINUTES:g}-{MAX_GROUP_MINUTES:g} minutes"
        )
    ceiling = capacity_for_area(sheet_area_m2(sheet))
    if int(values["skaters"]) > ceiling:
        raise ValidationError(
            f"{values['skaters']} skaters exceeds safe capacity {ceiling} for this sheet"
        )
    price, deposit, _discount = group_quote_cents(int(values["skaters"]))
    values["price_cents"] = price
    values["deposit_cents"] = deposit
    same_sheet = {"sheet_id": values["sheet_id"]}
    for table, label in (
        ("group_bookings", "group booking"),
        ("sessions", "session"),
        ("party_bookings", "party booking"),
    ):
        clash = clash_in(
            store.list(table, where=same_sheet), starts, ends, exclude_id=values.get("id")
        )
        if clash is not None:
            raise ConflictError(f"overlaps {label} #{clash['id']} on this sheet")


GROUP_SPEC = Spec(
    table="group_bookings",
    fields=(
        text("organiser_name"),
        email(),
        ref("sheet_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("skaters", minimum=MIN_GROUP_SKATERS, maximum=MAX_GROUP_SKATERS),
        money("price_cents", default=0),
        money("deposit_cents", default=0),
        money("paid_cents", default=0),
        count("checked_in", maximum=MAX_GROUP_SKATERS, default=0),
        status("booked", ("booked", "confirmed", "completed", "cancelled")),
    ),
    transitions={
        "booked": ("confirmed", "cancelled"),
        "confirmed": ("completed", "cancelled"),
    },
    before_create=_validate_group,
)

SPECS = specs_of(GROUP_SPEC)

list_groups = commands.lister(
    "group_bookings", order="starts_at", filters=("status",), int_filters=("sheet_id",)
)
show_group = commands.shower("group_bookings")
book_group = commands.creator(
    "group_bookings",
    ("organiser_name", "contact_email", "sheet_id", "starts_at", "ends_at", "skaters"),
)


@commands.options("skaters")
def group_quote(_ctx: commands.Context, args: commands.Args) -> Record:
    skaters = commands.require_int(args, "skaters")
    price, deposit, discount_pct = group_quote_cents(skaters)
    return {
        "skaters": skaters,
        "per_skater_cents": GROUP_CENTS_PER_SKATER,
        "discount_pct": discount_pct,
        "price_cents": price,
        "deposit_cents": deposit,
        "balance_cents": price - deposit,
    }


@commands.options("id", "amount_cents", "at")
def pay_group(ctx: commands.Context, args: commands.Args) -> Record:
    booking = commands.get_guarded(
        ctx, "group_bookings", args, ("booked", "confirmed"), "group booking #{id} is {status}"
    )
    amount = commands.require_payment_cents(args)
    paid = commands.paid_total_cents(booking, amount, "price_cents", "price")
    changes: dict[str, object] = {"paid_cents": paid}
    if booking["status"] == "booked" and paid >= int(booking["deposit_cents"]):
        changes["status"] = "confirmed"
    updated = ctx.store.update("group_bookings", int(booking["id"]), changes)
    updated["balance_cents"] = int(booking["price_cents"]) - paid
    return updated


@commands.options("id", "count", "at")
def check_in_group(ctx: commands.Context, args: commands.Args) -> Record:
    """Count heads through the door, inside the check-in window."""
    booking = commands.get_guarded(
        ctx, "group_bookings", args, ("confirmed",), "group booking #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    opens = parse_ts(str(booking["starts_at"])) - timedelta(minutes=CHECK_IN_EARLY_MINUTES)
    if at < opens or at > parse_ts(str(booking["ends_at"])):
        raise ConflictError(f"check-in runs {format_ts(opens)} to {booking['ends_at']}")
    heads = commands.require_int(args, "count")
    if heads < 1:
        raise ValidationError("count must be at least 1")
    total = int(booking["checked_in"]) + heads
    if total > int(booking["skaters"]):
        raise ConflictError(
            f"{total} checked in would pass the {booking['skaters']} booked skaters"
        )
    updated = ctx.store.update("group_bookings", int(booking["id"]), {"checked_in": total})
    updated["still_expected"] = int(booking["skaters"]) - total
    return updated


@commands.options("id", "cancelled_at")
def cancel_group(ctx: commands.Context, args: commands.Args) -> Record:
    booking = commands.get_guarded(
        ctx, "group_bookings", args, ("booked", "confirmed"), "group booking #{id} is {status}"
    )
    cancelled_at = commands.require(args, "cancelled_at")
    refund = group_refund_cents(int(booking["paid_cents"]), str(booking["starts_at"]), cancelled_at)
    done = ctx.store.transition("group_bookings", int(booking["id"]), "cancelled")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(booking["paid_cents"]) - refund
    return done


@commands.options("id", "at")
def complete_group(ctx: commands.Context, args: commands.Args) -> Record:
    booking = commands.get_guarded(
        ctx, "group_bookings", args, ("confirmed",), "group booking #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(booking["ends_at"])):
        raise ConflictError(f"group booking #{booking['id']} ends at {booking['ends_at']}")
    owed = int(booking["price_cents"]) - int(booking["paid_cents"])
    if owed > 0:
        raise ConflictError(f"group booking #{booking['id']} still owes {owed} cents")
    done = ctx.store.transition("group_bookings", int(booking["id"]), "completed")
    done["no_show_skaters"] = int(booking["skaters"]) - int(booking["checked_in"])
    return done


@commands.options("from", "to")
def group_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Group totals over an explicit start window (manager).

    Every figure is a bound-parameter SQL aggregate over the
    half-open window; live rows are the non-cancelled statuses
    named in the ``IN`` set, so no booking row leaves the
    database to be summed in Python.
    """
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    live = ("booked", "confirmed", "completed")
    booked_total = window.total("group_bookings", "price_cents", "starts_at", status=live)
    collected = window.total("group_bookings", "paid_cents", "starts_at", status=live)
    return {
        "bookings": window.count("group_bookings", "starts_at"),
        "by_status": ctx.store.group_counts(
            "group_bookings", "status", window=("starts_at", start, end)
        ),
        "skaters_booked": window.total("group_bookings", "skaters", "starts_at", status=live),
        "skaters_checked_in": window.total(
            "group_bookings", "checked_in", "starts_at", status=live
        ),
        "booked_total_cents": booked_total,
        "collected_cents": collected,
        "outstanding_cents": booked_total - collected,
    }


COMMANDS = (
    commands.cmd("groups quote", "Group price, discount, and deposit.", group_quote),
    commands.cmd("groups book", "Book organised group ice time.", book_group),
    commands.cmd("groups list", "List group bookings (emails sensitive).", list_groups),
    commands.cmd("groups show", "Show one group booking (manager).", show_group),
    commands.cmd("groups pay", "Pay toward a group booking; deposit confirms.", pay_group),
    commands.cmd("groups check-in", "Check group skaters in at the door.", check_in_group),
    commands.cmd("groups cancel", "Cancel a group booking; refund by notice.", cancel_group),
    commands.cmd("groups complete", "Complete a finished, settled group booking.", complete_group),
    commands.cmd("groups summary", "Group totals over a window (manager).", group_summary),
)
