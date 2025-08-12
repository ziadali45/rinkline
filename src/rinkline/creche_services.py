"""Service layer for creche: specs, pure rules, and domain logic.

Split from ``creche`` so the declarative and transactional half
reads separately from the CLI wiring; ``creche`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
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


def register_child(
    store: Store,
    room_id: int,
    child_name: str,
    guardian_name: str,
    guardian_email: str,
    date_of_birth: str,
    registered_at: str,
    allergy_note: str,
) -> Record:
    """Register a child; the age band is checked in the transaction."""
    row = store.add(
        "creche_children",
        room_id=room_id,
        child_name=child_name,
        guardian_name=guardian_name,
        guardian_email=guardian_email,
        date_of_birth=date_of_birth,
        registered_at=registered_at,
        allergy_note=allergy_note,
    )
    row["age_months"] = age_months(date_of_birth, registered_at)
    return row


def book_place(store: Store, child_id: int, starts_at: str, ends_at: str, booked_at: str) -> Record:
    """Book a place; capacity, age, and fee are computed, not trusted."""
    child = store.get("creche_children", child_id)
    room = _room(store, int(child["room_id"]))
    minutes = int(minutes_between(parse_ts(starts_at), parse_ts(ends_at)))
    row = store.add(
        "creche_bookings",
        child_id=child_id,
        starts_at=starts_at,
        ends_at=ends_at,
        minutes=minutes,
        fee_cents=fee_cents(int(room["hourly_cents"]), minutes),
        booked_at=booked_at,
    )
    row["room_label"] = room["label"]
    row["places_left"] = int(room["capacity"]) - _overlapping_bookings(
        store, int(room["id"]), parse_ts(starts_at), parse_ts(ends_at)
    )
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("creche_bookings", booking_id, ("booked",), "booking")
    refund = refund_cents(int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("creche_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["fee_cents"]) - refund
    return row


def record_ratio_check(
    store: Store,
    room_id: int,
    checked_at: str,
    checker_name: str,
    children_present: int,
    under_two_present: int,
    staff_present: int,
) -> Record:
    """Record a ratio check; pass or fail derives from the ratio rule."""
    needed = staff_needed(children_present, under_two_present)
    row = store.add(
        "creche_ratio_checks",
        room_id=room_id,
        checked_at=checked_at,
        checker_name=checker_name,
        children_present=children_present,
        under_two_present=under_two_present,
        staff_present=staff_present,
        passed=1 if staff_present >= needed else 0,
    )
    row["staff_needed"] = needed
    return row


def close_incident(store: Store, incident_id: int, guardian_notified_at: str) -> Record:
    """Close an incident only with the guardian notification stamped."""
    parse_ts(guardian_notified_at, "guardian_notified_at")
    return store.transition(
        "creche_incidents",
        incident_id,
        "closed",
        {"guardian_notified_at": guardian_notified_at},
    )


def overdue_pickups(store: Store, at: datetime) -> list[Record]:
    """Checked-in children still here past the grace minutes."""
    rows: list[Record] = []
    children = {int(row["id"]): row for row in store.list("creche_children")}
    for booking in store.list("creche_bookings", where={"status": "checked_in"}, order="ends_at"):
        due = parse_ts(str(booking["ends_at"])) + timedelta(minutes=LATE_PICKUP_GRACE_MINUTES)
        if at <= due:
            continue
        child = children[int(booking["child_id"])]
        rows.append(
            {
                "booking_id": booking["id"],
                "child_name": child["child_name"],
                "guardian_name": child["guardian_name"],
                "ends_at": booking["ends_at"],
                "minutes_late": int((at - parse_ts(str(booking["ends_at"]))).total_seconds() // 60),
            }
        )
    return rows


def room_position(store: Store, room_id: int) -> Record:
    """Children, bookings, ratio failures, and money for one room."""
    room = _room(store, room_id)
    children = store.list("creche_children", where={"room_id": room_id})
    child_ids = {int(row["id"]) for row in children}
    bookings = [row for row in store.list("creche_bookings") if int(row["child_id"]) in child_ids]
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    checks = store.list("creche_ratio_checks", where={"room_id": room_id, "status": "recorded"})
    incidents = [row for row in store.list("creche_incidents") if int(row["child_id"]) in child_ids]
    return {
        "room_id": room_id,
        "label": room["label"],
        "capacity": room["capacity"],
        "children_registered": commands.count_where(children, "status", "registered"),
        "bookings": len(bookings),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "ratio_checks": len(checks),
        "ratio_failures": sum(1 for row in checks if not int(row["passed"])),
        "incidents_open": commands.count_where(incidents, "status", "open"),
    }


def creche_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, fees, refunds, and incidents over a window."""
    bookings = store.between("creche_bookings", "starts_at", start, end)
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    incidents = store.between("creche_incidents", "occurred_at", start, end)
    checks = store.between("creche_ratio_checks", "checked_at", start, end)
    return {
        "bookings": len(bookings),
        "bookings_by_status": commands.counts_by(bookings, "status", BOOKING_STATUSES),
        "child_minutes": commands.total_cents(live, "minutes"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "incidents": len(incidents),
        "incidents_by_kind": commands.counts_by(incidents, "kind", INCIDENT_KINDS),
        "ratio_failures": sum(1 for row in checks if not int(row["passed"])),
    }


def quote_place(hourly_cents: int, minutes: int, children_present: int) -> Record:
    """Fee and staffing for a hypothetical place (viewer-safe)."""
    return {
        "minutes": minutes,
        "fee_cents": fee_cents(hourly_cents, minutes),
        "children_present": children_present,
        "staff_needed": staff_needed(children_present, 0),
    }


def guardian_history(store: Store, guardian_email: str) -> list[Record]:
    """One guardian's children and bookings, oldest booking first."""
    children = [
        row
        for row in store.list("creche_children")
        if str(row["guardian_email"]).lower() == guardian_email.lower()
    ]
    names = {int(row["id"]): row["child_name"] for row in children}
    rows: list[Record] = []
    for booking in store.list("creche_bookings", order="starts_at"):
        if int(booking["child_id"]) not in names:
            continue
        rows.append(
            {
                "booking_id": booking["id"],
                "child_name": names[int(booking["child_id"])],
                "starts_at": booking["starts_at"],
                "status": booking["status"],
                "fee_cents": booking["fee_cents"],
                "refunded_cents": booking["refunded_cents"],
            }
        )
    return rows
