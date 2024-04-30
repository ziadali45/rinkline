"""Party booking lifecycle and birthday party add-ons.

Confirm, cancel, amend, RSVP, and complete moved here from
``parties`` so that module keeps booking intake and guests; this
module owns a booking's life after it is taken, plus the extras
hosts add to it.

Add-on rules unique to this slice:
- Add-ons price from a fixed catalogue in exact cents (cake 4500,
  mascot 6000, photo booth 7500, balloon arch 3800, extra host
  5500, skate aids 500 each); the operator never types a price.
- Each kind carries a lead time in days (cake 3, mascot and photo
  booth 7, the rest 1) counted back from the party start at an
  explicit order date, because a mascot cannot be conjured on
  the morning of the party.
- Quantity is capped per kind: skate aids at most one per booked
  guest, everything else at most 3, so a typo cannot order forty
  cakes. Add-ons attach only to live bookings.
- Cancelling an add-on at least its lead time before the party
  refunds it in full; inside the lead time the supplier is
  already committed and the refund is zero, stated on the result.
  Add-on lists and the summary need a manager, like the bookings
  they belong to.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.group_bookings import capacity_for_area
from rinkline.parties_payments import paid_cents
from rinkline.sheets import sheet_area_m2
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

PACKAGE_CENTS_PER_GUEST = {"basic": 1_500, "premium": 2_400, "deluxe": 3_600}
MIN_CHARGED_GUESTS = 10
MAX_GUESTS = 40
MIN_PARTY_MINUTES = 60.0
MAX_PARTY_MINUTES = 180.0
DEPOSIT_FRACTION = 0.25

# kind -> (unit_price_cents, lead_days, max_quantity or None for guests)
ADDONS: dict[str, tuple[int, int, int | None]] = {
    "cake": (4_500, 3, 3),
    "mascot": (6_000, 7, 3),
    "photo_booth": (7_500, 7, 3),
    "balloon_arch": (3_800, 1, 3),
    "extra_host": (5_500, 1, 3),
    "skate_aid": (500, 1, None),
}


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


def addon_terms(kind: str) -> tuple[int, int, int | None]:
    try:
        return ADDONS[kind]
    except KeyError:
        kinds = ", ".join(sorted(ADDONS))
        raise ValidationError(f"add-on kind must be one of {kinds}: {kind!r}") from None


def _validate_addon(store: Store, values: Record) -> None:
    booking = store.get("party_bookings", int(values["booking_id"]))
    commands.guard_status(
        booking, ("reserved", "confirmed"), "booking #{id} is {status}; add-ons are closed"
    )
    unit_price, lead_days, max_quantity = addon_terms(str(values["kind"]))
    quantity = int(values["quantity"])
    cap = int(booking["guests"]) if max_quantity is None else max_quantity
    if quantity > cap:
        raise ValidationError(
            f"{values['kind']} quantity {quantity} passes the cap of {cap} for this party"
        )
    ordered = parse_ts(str(values["ordered_at"]), "ordered_at")
    starts = parse_ts(str(booking["starts_at"]))
    if ordered > starts - timedelta(days=lead_days):
        raise ValidationError(
            f"{values['kind']} needs {lead_days} day(s) of lead time before the party"
        )
    values["unit_price_cents"] = unit_price
    values["total_cents"] = unit_price * quantity


ADDON_SPEC = Spec(
    table="party_addons",
    fields=(
        ref("booking_id"),
        text("kind", choices=tuple(ADDONS)),
        count("quantity", minimum=1, maximum=40, default=1),
        money("unit_price_cents", default=0),
        money("total_cents", default=0),
        stamp("ordered_at"),
        status("ordered", ("ordered", "fulfilled", "cancelled")),
        text("notes", 300, required=False, default=""),
    ),
    transitions={"ordered": ("fulfilled", "cancelled")},
    before_create=_validate_addon,
)

SPECS = {ADDON_SPEC.table: ADDON_SPEC}

list_addons = commands.lister(
    "party_addons",
    order="ordered_at",
    filters=("kind", "status"),
    int_filters=("booking_id",),
)
order_addon = commands.creator(
    "party_addons", ("booking_id", "kind", "quantity", "ordered_at", "notes")
)


@commands.options()
def addon_catalogue(_ctx: commands.Context, _args: commands.Args) -> list[Record]:
    return [
        {
            "kind": kind,
            "unit_price_cents": unit_price,
            "lead_days": lead_days,
            "max_quantity": max_quantity,
        }
        for kind, (unit_price, lead_days, max_quantity) in sorted(ADDONS.items())
    ]


@commands.options("id", "cancelled_at")
def cancel_addon(ctx: commands.Context, args: commands.Args) -> Record:
    addon = commands.get_guarded(
        ctx, "party_addons", args, ("ordered",), "add-on #{id} is {status}"
    )
    booking = ctx.store.get("party_bookings", int(addon["booking_id"]))
    cancelled = commands.require_date(args, "cancelled_at")
    _price, lead_days, _cap = addon_terms(str(addon["kind"]))
    starts = parse_ts(str(booking["starts_at"]))
    refund = int(addon["total_cents"]) if cancelled <= starts - timedelta(days=lead_days) else 0
    done = ctx.store.transition("party_addons", int(addon["id"]), "cancelled")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(addon["total_cents"]) - refund
    return done


@commands.options("id", "at")
def fulfil_addon(ctx: commands.Context, args: commands.Args) -> Record:
    addon = commands.get_guarded(
        ctx, "party_addons", args, ("ordered",), "add-on #{id} is {status}"
    )
    booking = ctx.store.get("party_bookings", int(addon["booking_id"]))
    at = commands.require_date(args, "at")
    if at < parse_ts(str(booking["starts_at"])):
        raise ConflictError(f"party starts at {booking['starts_at']}; add-on not due yet")
    return ctx.store.transition("party_addons", int(addon["id"]), "fulfilled")


@commands.options("booking_id")
def addon_total(ctx: commands.Context, args: commands.Args) -> Record:
    """Live add-on total for one booking, beside its package price."""
    booking = ctx.store.get("party_bookings", commands.require_int(args, "booking_id"))
    rows = [
        row
        for row in ctx.store.list("party_addons", where={"booking_id": booking["id"]})
        if row["status"] != "cancelled"
    ]
    addons_cents = commands.total_cents(rows, "total_cents")
    return {
        "booking_id": booking["id"],
        "package_price_cents": booking["price_cents"],
        "addons_cents": addons_cents,
        "grand_total_cents": int(booking["price_cents"]) + addons_cents,
        "paid_cents": paid_cents(ctx.store, int(booking["id"])),
        "addons": rows,
    }


@commands.options("from", "to")
def addon_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Add-on sales over an explicit order window (manager)."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("party_addons", order="ordered_at")
        if start <= parse_ts(str(row["ordered_at"])) < end
    ]
    by_kind: dict[str, Record] = {}
    for row in rows:
        if row["status"] == "cancelled":
            continue
        bucket = by_kind.setdefault(str(row["kind"]), {"orders": 0, "units": 0, "total_cents": 0})
        bucket["orders"] += 1
        bucket["units"] += int(row["quantity"])
        bucket["total_cents"] += int(row["total_cents"])
    live = [row for row in rows if row["status"] != "cancelled"]
    return {
        "orders": len(rows),
        "by_status": commands.by_status(rows),
        "by_kind": by_kind,
        "sales_cents": commands.total_cents(live, "total_cents"),
    }
