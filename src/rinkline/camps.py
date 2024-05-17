"""Skate camps: week-long schools with age bands and sibling pricing.

Rules unique to this slice:
- Age is computed at the camp's explicit start date from the
  skater's birth date, and must sit inside the camp's band. A
  child who turns thirteen the week after camp is twelve at camp,
  and the record says so.
- Siblings price by ordinal within one guardian's enrolments in
  the same camp: first child full price, second 10% off, third
  and later 20% off, rounded to the cent. The ordinal is derived
  from live enrolments, never typed by the operator.
- Capacity is a hard wall with a waitlist behind it: enrolment
  past capacity lands ``waitlisted`` at the same computed price,
  and cancelling an enrolled skater promotes the earliest
  waitlisted skater in the same transaction.
- Payments accumulate against the computed price and may never
  pass it. Cancelling refunds by notice before camp starts
  (full at 14+ days, half at 7-13, nothing inside a week).
- Guardian emails are sensitive: enrolment reads need a manager,
  while camp listings and the price quote are viewer-safe.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.refunds import notice_refund_cents
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

MIN_CAPACITY = 4
MAX_CAPACITY = 60
MIN_CAMP_DAYS = 2.0
MAX_CAMP_DAYS = 14.0
SIBLING_DISCOUNT_PCT = {1: 0, 2: 10}
SIBLING_DISCOUNT_LATER_PCT = 20
LIVE_STATUSES = ("enrolled", "waitlisted")


def age_years(birth_date: str, at: datetime) -> int:
    """Whole years old at ``at``; birthdays on the day count."""
    born = parse_ts(birth_date, "birth_date")
    if born > at:
        raise ValidationError("birth_date is after the camp starts")
    years = at.year - born.year
    if (at.month, at.day) < (born.month, born.day):
        years -= 1
    return years


def sibling_price_cents(price_cents: int, ordinal: int) -> int:
    """Camp price for the nth child of one guardian, exact cents."""
    if ordinal < 1:
        raise ValidationError(f"sibling ordinal must be >= 1: {ordinal}")
    discount = SIBLING_DISCOUNT_PCT.get(ordinal, SIBLING_DISCOUNT_LATER_PCT)
    return round(price_cents * (100 - discount) / 100)


def _validate_camp(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "camp")
    days = (ends - starts).total_seconds() / 86_400
    if not MIN_CAMP_DAYS <= days <= MAX_CAMP_DAYS:
        raise ValidationError(f"camp must run {MIN_CAMP_DAYS:g}-{MAX_CAMP_DAYS:g} days: {days:g}")
    if int(values["min_age"]) > int(values["max_age"]):
        raise ValidationError("min_age may not pass max_age")


def _validate_enrolment(store: Store, values: Record) -> None:
    camp = store.get("camp_weeks", int(values["camp_id"]))
    if camp["status"] not in ("open", "full"):
        raise ConflictError(f"camp #{camp['id']} is {camp['status']}; enrolment is closed")
    starts = parse_ts(str(camp["starts_at"]))
    age = age_years(str(values["birth_date"]), starts)
    if not int(camp["min_age"]) <= age <= int(camp["max_age"]):
        raise ValidationError(
            f"skater is {age} at camp start; band is {camp['min_age']}-{camp['max_age']}"
        )
    if parse_ts(str(values["enrolled_at"])) > starts:
        raise ValidationError("enrolled_at is after the camp starts")
    siblings = [
        row
        for row in store.list("camp_enrolments", where={"camp_id": camp["id"]})
        if row["status"] in LIVE_STATUSES
        and str(row["guardian_email"]).lower() == str(values["guardian_email"]).lower()
        and row["id"] != values.get("id")
    ]
    ordinal = len(siblings) + 1
    values["sibling_ordinal"] = ordinal
    values["price_cents"] = sibling_price_cents(int(camp["price_cents"]), ordinal)
    if int(values["paid_cents"]) > int(values["price_cents"]):
        raise ValidationError("paid_cents may not pass the enrolment price")


CAMP_SPEC = Spec(
    table="camp_weeks",
    fields=(
        ref("sheet_id"),
        text("title"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("capacity", minimum=MIN_CAPACITY, maximum=MAX_CAPACITY),
        money("price_cents"),
        count("min_age", minimum=3, maximum=18, default=5),
        count("max_age", minimum=3, maximum=18, default=16),
        status("open", ("open", "full", "cancelled", "completed")),
    ),
    transitions={
        "open": ("full", "cancelled", "completed"),
        "full": ("open", "cancelled", "completed"),
    },
    before_create=_validate_camp,
)

ENROLMENT_SPEC = Spec(
    table="camp_enrolments",
    fields=(
        ref("camp_id"),
        text("skater_name"),
        email("guardian_email"),
        stamp("birth_date"),
        count("sibling_ordinal", minimum=1, maximum=12, default=1),
        money("price_cents", default=0),
        money("paid_cents", default=0),
        stamp("enrolled_at"),
        status("enrolled", ("enrolled", "waitlisted", "cancelled", "completed")),
    ),
    transitions={
        "enrolled": ("cancelled", "completed"),
        "waitlisted": ("enrolled", "cancelled"),
    },
    before_create=_validate_enrolment,
)

SPECS = {spec.table: spec for spec in (CAMP_SPEC, ENROLMENT_SPEC)}

add_camp = commands.creator(
    "camp_weeks",
    ("sheet_id", "title", "starts_at", "ends_at", "capacity", "price_cents", "min_age", "max_age"),
)
list_camps = commands.lister("camp_weeks", order="starts_at", filters=("status",))
list_enrolments = commands.lister(
    "camp_enrolments", order="enrolled_at", filters=("status",), int_filters=("camp_id",)
)


def _enrolled_count(store: Store, camp_id: int) -> int:
    return store.count("camp_enrolments", {"camp_id": camp_id, "status": "enrolled"})


@commands.options("id")
def show_camp(ctx: commands.Context, args: commands.Args) -> Record:
    camp = ctx.store.get("camp_weeks", commands.require_int(args, "id"))
    enrolled = _enrolled_count(ctx.store, int(camp["id"]))
    camp["enrolled"] = enrolled
    camp["places_left"] = max(0, int(camp["capacity"]) - enrolled)
    camp["waitlisted"] = ctx.store.count(
        "camp_enrolments", {"camp_id": camp["id"], "status": "waitlisted"}
    )
    return camp


@commands.options("price_cents", "ordinal")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    price = commands.require_int(args, "price_cents")
    if price < 0:
        raise ValidationError("price_cents must be >= 0")
    ordinal = commands.optional_int(args, "ordinal", 1)
    quoted = sibling_price_cents(price, ordinal)
    return {
        "price_cents": price,
        "ordinal": ordinal,
        "quoted_cents": quoted,
        "discount_cents": price - quoted,
    }


@commands.options("camp_id", "skater_name", "guardian_email", "birth_date", "enrolled_at")
def enrol(ctx: commands.Context, args: commands.Args) -> Record:
    """Enrol a skater, or waitlist them when the camp is full."""
    camp = ctx.store.get("camp_weeks", commands.require_int(args, "camp_id"))
    with ctx.store.transaction():
        full = _enrolled_count(ctx.store, int(camp["id"])) >= int(camp["capacity"])
        entry = ctx.store.create(
            "camp_enrolments",
            {
                "camp_id": camp["id"],
                "skater_name": commands.require(args, "skater_name"),
                "guardian_email": commands.require(args, "guardian_email"),
                "birth_date": commands.require(args, "birth_date"),
                "enrolled_at": commands.require(args, "enrolled_at"),
                "status": "waitlisted" if full else "enrolled",
            },
        )
        if full and camp["status"] == "open":
            ctx.store.transition("camp_weeks", int(camp["id"]), "full")
    entry["age_at_start"] = age_years(str(entry["birth_date"]), parse_ts(str(camp["starts_at"])))
    return entry


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "camp_enrolments", args, LIVE_STATUSES, "enrolment #{id} is {status}"
    )
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "at")
    paid = int(entry["paid_cents"]) + amount
    if paid > int(entry["price_cents"]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {entry['price_cents']} price"
        )
    updated = ctx.store.update("camp_enrolments", int(entry["id"]), {"paid_cents": paid})
    updated["balance_cents"] = int(entry["price_cents"]) - paid
    return updated


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    """Cancel an enrolment; promote the waitlist head atomically."""
    entry = commands.get_guarded(
        ctx, "camp_enrolments", args, LIVE_STATUSES, "enrolment #{id} is {status}"
    )
    camp = ctx.store.get("camp_weeks", int(entry["camp_id"]))
    cancelled_at = commands.require(args, "cancelled_at")
    refund = notice_refund_cents(
        int(entry["paid_cents"]),
        str(camp["starts_at"]),
        cancelled_at,
        full_notice_days=14,
        half_notice_days=7,
    )
    promoted: Record | None = None
    with ctx.store.transaction():
        done = ctx.store.transition("camp_enrolments", int(entry["id"]), "cancelled")
        if entry["status"] == "enrolled":
            waiting = [
                row
                for row in ctx.store.list(
                    "camp_enrolments", where={"camp_id": camp["id"]}, order="enrolled_at"
                )
                if row["status"] == "waitlisted"
            ]
            if waiting:
                promoted = ctx.store.transition(
                    "camp_enrolments", int(waiting[0]["id"]), "enrolled"
                )
            elif camp["status"] == "full":
                ctx.store.transition("camp_weeks", int(camp["id"]), "open")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(entry["paid_cents"]) - refund
    done["promoted_enrolment_id"] = promoted["id"] if promoted else None
    return done


@commands.options("id", "at")
def complete_camp(ctx: commands.Context, args: commands.Args) -> Record:
    camp = commands.get_guarded(ctx, "camp_weeks", args, ("open", "full"), "camp #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(camp["ends_at"])):
        raise ConflictError(f"camp ends at {camp['ends_at']}; not finished yet")
    with ctx.store.transaction():
        done = ctx.store.transition("camp_weeks", int(camp["id"]), "completed")
        finished = 0
        for row in ctx.store.list("camp_enrolments", where={"camp_id": camp["id"]}):
            if row["status"] == "enrolled":
                ctx.store.transition("camp_enrolments", int(row["id"]), "completed")
                finished += 1
    done["completed_enrolments"] = finished
    return done


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Camp revenue and occupancy over a start window (manager)."""
    start, end = commands.date_window(args)
    camps = [
        row
        for row in ctx.store.list("camp_weeks", order="starts_at")
        if start <= parse_ts(str(row["starts_at"])) < end
    ]
    revenue = 0
    collected = 0
    enrolled = 0
    for camp in camps:
        for row in ctx.store.list("camp_enrolments", where={"camp_id": camp["id"]}):
            if row["status"] in ("enrolled", "completed"):
                revenue += int(row["price_cents"])
                collected += int(row["paid_cents"])
                enrolled += 1
    capacity = sum(int(row["capacity"]) for row in camps)
    return {
        "camps": len(camps),
        "capacity": capacity,
        "enrolled": enrolled,
        "occupancy_rate": round(enrolled / capacity, 4) if capacity else None,
        "booked_cents": revenue,
        "collected_cents": collected,
        "outstanding_cents": revenue - collected,
    }


COMMANDS = (
    commands.cmd("camps add", "Add a camp week (manager).", add_camp),
    commands.cmd("camps list", "List camp weeks.", list_camps),
    commands.cmd("camps show", "Show a camp with places left.", show_camp),
    commands.cmd("camps quote", "Sibling price for a camp fee.", quote),
    commands.cmd("camps enrol", "Enrol a skater or waitlist them.", enrol),
    commands.cmd("camps enrolments", "List enrolments (emails, manager).", list_enrolments),
    commands.cmd("camps pay", "Pay toward an enrolment.", pay),
    commands.cmd("camps cancel", "Cancel; refund and promote waitlist.", cancel),
    commands.cmd("camps complete", "Complete a finished camp.", complete_camp),
    commands.cmd("camps summary", "Camp revenue and occupancy (manager).", summary),
)
