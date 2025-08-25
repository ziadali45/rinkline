"""Domain layer for creche: constants, pure rules, validators, specs.

Split from ``creche_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``creche_services`` re-exports
these names for existing callers, and ``creche`` wires the CLI.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

INCIDENT_KINDS = ("bump", "bite", "allergy", "illness", "other")
MIN_BOOKING_MINUTES = 30
MAX_BOOKING_MINUTES = 240
CHILDREN_PER_STAFF = 4
UNDER_TWO_PER_STAFF = 3
LATE_PICKUP_GRACE_MINUTES = 10
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")


def age_months(date_of_birth: str, at: str) -> int:
    """Whole calendar months old at an explicit date, never rounded up."""
    born = parse_ts(date_of_birth, "date_of_birth")
    moment = parse_ts(at, "at")
    if moment < born:
        raise ValidationError("date_of_birth is after the date it is read at")
    months = (moment.year - born.year) * 12 + (moment.month - born.month)
    if moment.day < born.day:
        months -= 1
    return months


def staff_needed(children_present: int, under_two_present: int) -> int:
    """Staff for the ratio: one per four children, one per three under two.

    The under-two group is counted inside the whole group, so the
    requirement is the larger of the two ceilings, not their sum;
    a room of three babies and one toddler still needs two staff
    only when the whole-group ceiling says so.
    """
    if children_present < 0 or under_two_present < 0:
        raise ValidationError("children present must not be negative")
    if under_two_present > children_present:
        raise ValidationError("under-two children cannot exceed children present")
    if children_present == 0:
        return 0
    whole = (children_present + CHILDREN_PER_STAFF - 1) // CHILDREN_PER_STAFF
    babies = (under_two_present + UNDER_TWO_PER_STAFF - 1) // UNDER_TWO_PER_STAFF
    return max(whole, babies)


def fee_cents(hourly_cents: int, minutes: int) -> int:
    """Exact fee in half-hour blocks; the hourly rate must split evenly."""
    if hourly_cents < 1 or hourly_cents % 2:
        raise ValidationError("hourly_cents must be a positive even number of cents")
    if not MIN_BOOKING_MINUTES <= minutes <= MAX_BOOKING_MINUTES:
        raise ValidationError(
            f"a creche booking runs {MIN_BOOKING_MINUTES}-{MAX_BOOKING_MINUTES} minutes"
        )
    blocks = (minutes + 29) // 30
    return blocks * (hourly_cents // 2)


def refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at two days' notice, half at one, then nothing."""
    if fee < 0:
        raise ValidationError("fee must not be negative")
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=2):
        return fee
    if notice >= timedelta(days=1):
        return fee // 2
    return 0


def _room(store: Store, room_id: int) -> Record:
    return store.get("creche_rooms", room_id)


def _check_room(_store: Store, values: Record) -> None:
    if int(values["min_age_months"]) >= int(values["max_age_months"]):
        raise ValidationError("min_age_months must sit under max_age_months")
    fee_cents(int(values["hourly_cents"]), MIN_BOOKING_MINUTES)


def _check_child(store: Store, values: Record) -> None:
    if not creating(values):
        return
    room = _room(store, int(values["room_id"]))
    if room["status"] != "open":
        raise ConflictError(f"creche room {room['label']!r} is {room['status']}")
    months = age_months(str(values["date_of_birth"]), str(values["registered_at"]))
    if not int(room["min_age_months"]) <= months <= int(room["max_age_months"]):
        raise ValidationError(
            f"child is {months} months old; room {room['label']!r} takes "
            f"{room['min_age_months']}-{room['max_age_months']} months"
        )


def _overlapping_bookings(store: Store, room_id: int, starts: datetime, ends: datetime) -> int:
    """Live bookings in one room overlapping a window, counted by child."""
    child_room = {int(row["id"]): int(row["room_id"]) for row in store.list("creche_children")}
    total = 0
    for booking in store.list("creche_bookings"):
        if booking["status"] not in ("booked", "checked_in"):
            continue
        if child_room.get(int(booking["child_id"])) != room_id:
            continue
        clash = parse_ts(str(booking["starts_at"])) < ends and starts < parse_ts(
            str(booking["ends_at"])
        )
        if clash:
            total += 1
    return total


def _check_booking(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "creche booking")
    minutes = int(minutes_between(starts, ends))
    if int(values["minutes"]) != minutes:
        raise ValidationError(f"minutes must be the computed {minutes}")
    child = store.get("creche_children", int(values["child_id"]))
    room = _room(store, int(child["room_id"]))
    expected = fee_cents(int(room["hourly_cents"]), minutes)
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    if not creating(values):
        return
    if child["status"] != "registered":
        raise ConflictError(f"child {child['child_name']!r} is {child['status']}")
    months = age_months(str(child["date_of_birth"]), str(values["starts_at"]))
    if months > int(room["max_age_months"]):
        raise ValidationError(
            f"child will be {months} months old; room {room['label']!r} "
            f"stops at {room['max_age_months']} months"
        )
    already = _overlapping_bookings(store, int(room["id"]), starts, ends)
    if already + 1 > int(room["capacity"]):
        raise ConflictError(
            f"room {room['label']!r} already has {already} children booked then; "
            f"capacity is {room['capacity']}"
        )
    if parse_ts(str(values["booked_at"])) >= starts:
        raise ValidationError("a booking cannot be made after it starts")


def _check_ratio(_store: Store, values: Record) -> None:
    needed = staff_needed(int(values["children_present"]), int(values["under_two_present"]))
    expected = 1 if int(values["staff_present"]) >= needed else 0
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected} for {needed} staff needed")


def _check_incident(store: Store, values: Record) -> None:
    if values["status"] == "closed" and not values.get("guardian_notified_at"):
        raise ValidationError("an incident closes only after the guardian is notified")
    if creating(values):
        child = store.get("creche_children", int(values["child_id"]))
        if parse_ts(str(values["occurred_at"])) < parse_ts(str(child["registered_at"])):
            raise ValidationError("an incident cannot predate the child's registration")


ROOM_SPEC = spec(
    "creche_rooms",
    label=text(max_length=60),
    capacity=count(minimum=1, maximum=60),
    min_age_months=count(maximum=120),
    max_age_months=count(minimum=1, maximum=144),
    hourly_cents=money(),
    status=status("open", ("open", "closed")),
    unique=("label",),
    transitions={"open": ("closed",), "closed": ("open",)},
    validate=_check_room,
)

CHILD_SPEC = spec(
    "creche_children",
    room_id=ref(),
    child_name=text(max_length=80),
    guardian_name=text(max_length=80),
    guardian_email=email("guardian_email"),
    date_of_birth=stamp(),
    registered_at=stamp(),
    allergy_note=text(max_length=200, required=False, default=""),
    status=status("registered", ("registered", "withdrawn")),
    transitions={"registered": ("withdrawn",)},
    validate=_check_child,
)

BOOKING_SPEC = spec(
    "creche_bookings",
    child_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    minutes=count(minimum=1, maximum=600),
    fee_cents=money(),
    refunded_cents=money(default=0),
    booked_at=stamp(),
    status=status("booked", BOOKING_STATUSES),
    transitions={
        "booked": ("checked_in", "cancelled", "no_show"),
        "checked_in": ("completed",),
    },
    validate=_check_booking,
)

RATIO_SPEC = recorded_spec(
    "creche_ratio_checks",
    room_id=ref(),
    checked_at=stamp(),
    checker_name=text(max_length=80),
    children_present=count(maximum=60),
    under_two_present=count(maximum=60),
    staff_present=count(maximum=30),
    passed=flag(),
    validate=_check_ratio,
)

INCIDENT_SPEC = spec(
    "creche_incidents",
    child_id=ref(),
    occurred_at=stamp(),
    kind=text(choices=INCIDENT_KINDS),
    description=text(max_length=300),
    guardian_notified_at=stamp(required=False),
    status=status("open", ("open", "closed")),
    transitions={"open": ("closed",)},
    validate=_check_incident,
)

SPECS = specs_of(ROOM_SPEC, CHILD_SPEC, BOOKING_SPEC, RATIO_SPEC, INCIDENT_SPEC)
