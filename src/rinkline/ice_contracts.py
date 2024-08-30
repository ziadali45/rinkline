"""Contract ice: clubs buying recurring sheet time by the hour.

Rules unique to this slice:
- Money is exact or refused. A booking's price is minutes times
  the hourly rate over sixty, and if that does not divide to whole
  cents the booking is rejected rather than rounded: the club and
  the rink must be able to recompute the same number by hand.
- A booking must sit inside its contract window on an active
  contract, and two live bookings for the same sheet never overlap,
  whoever owns them. Back-to-back bookings share an edge, not ice.
- Cancellation refunds follow notice tiers measured in whole hours
  before the start: a week or more refunds in full, three days
  refunds three quarters, one day refunds half, inside a day the
  ice was held and nothing comes back. The refund is recorded on
  the booking, not netted away invisibly.
- Payments are capped at the outstanding balance: charges for live
  and used bookings, minus recorded refunds, minus payments already
  taken. Overpaying a contract is a data error, not a tip.
- Rates and the refund tiers are viewer-safe. Booking and taking
  payment need an operator; creating contracts, cancelling with a
  refund, and every register or balance view need a manager.
"""

from __future__ import annotations

from rinkline import commands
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

SPECS = {spec.table: spec for spec in (CONTRACT_SPEC, BOOKING_SPEC, PAYMENT_SPEC)}


@commands.options()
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


COMMANDS = (
    commands.cmd("ice-contracts catalogue", "Refund tiers and methods.", catalogue),
    commands.cmd("ice-contracts quote", "Exact booking price.", quote),
    commands.cmd("ice-contracts add", "Add a club contract (manager).", add_contract),
    commands.cmd("ice-contracts list", "List contracts (manager).", list_contracts),
    commands.cmd("ice-contracts show", "Show one contract (manager).", show_contract),
    commands.cmd("ice-contracts activate", "Activate a contract (manager).", activate),
    commands.cmd("ice-contracts book", "Book contract ice.", book),
    commands.cmd("ice-contracts bookings", "List bookings (manager).", list_bookings),
    commands.cmd("ice-contracts cancel-booking", "Cancel with refund (manager).", cancel_booking),
    commands.cmd("ice-contracts outcome", "Mark used or no-show.", mark_outcome),
    commands.cmd("ice-contracts pay", "Take a contract payment.", pay),
    commands.cmd("ice-contracts balance", "Contract balance (manager).", balance),
    commands.cmd("ice-contracts summary", "Contract ice summary (manager).", summary),
)
