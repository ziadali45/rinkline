"""Camps domain: constants, pure rules, validators, and specs.

Split from ``camps`` so the declarative half reads separately
from the service and CLI layer; ``camps`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import open_sheet_window
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text
from rinkline.store_spec import specs_of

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
    _sheet, _starts, _ends, minutes = open_sheet_window(store, values, "camp")
    days = minutes / 1_440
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

SPECS = specs_of(CAMP_SPEC, ENROLMENT_SPEC)
