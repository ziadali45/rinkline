"""Service layer for sensory_room: specs, pure rules, domain logic.

Split from ``sensory_room`` so the declarative and transactional
half reads separately from the CLI wiring; ``sensory_room``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import (
    Record,
    Store,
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
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of

EQUIPMENT_KINDS = ("bubble_tube", "fibre_optics", "weighted_blanket", "swing", "projector", "other")
CLEANING_METHODS = ("wipe", "launder", "steam", "uv")
CLEANING_INTERVAL_DAYS = 7
CHANGEOVER_MINUTES = 15
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")


def session_fee_cents(price_cents: int, party_size: int, capacity: int) -> int:
    """Flat session price; a party over capacity is refused, not surcharged."""
    if price_cents < 1:
        raise ValidationError("price_cents must be positive")
    if party_size < 1:
        raise ValidationError("party_size must be positive")
    if party_size > capacity:
        raise ValidationError(f"party of {party_size} exceeds the room capacity {capacity}")
    return price_cents


def refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at a day's notice, half at four hours."""
    if fee < 0:
        raise ValidationError("fee must not be negative")
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=1):
        return fee
    if notice >= timedelta(hours=4):
        return fee // 2
    return 0


def reading_passes(decibels: int, lux: int, max_decibels: int, max_lux: int) -> bool:
    """A calm room: sound and light both at or under the room ceilings."""
    if decibels < 0 or lux < 0:
        raise ValidationError("decibels and lux must not be negative")
    return decibels <= max_decibels and lux <= max_lux


def cleaning_due_at(last_cleaned_at: str) -> str:
    """Next cleaning due date, exact interval days from the last clean."""
    moment = parse_ts(last_cleaned_at, "last_cleaned_at") + timedelta(days=CLEANING_INTERVAL_DAYS)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _room(store: Store, room_id: int) -> Record:
    return store.get("sensory_rooms", room_id)


def _check_room(_store: Store, values: Record) -> None:
    if int(values["session_minutes"]) % 15:
        raise ValidationError("session_minutes must run in whole quarter hours")
    session_fee_cents(int(values["price_cents"]), 1, int(values["capacity"]))


def _check_booking(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "sensory booking")
    room = _room(store, int(values["room_id"]))
    if int(minutes_between(starts, ends)) != int(room["session_minutes"]):
        raise ValidationError(
            f"a session in {room['label']!r} runs {room['session_minutes']} minutes"
        )
    expected = session_fee_cents(
        int(room["price_cents"]), int(values["party_size"]), int(room["capacity"])
    )
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    if not creating(values):
        return
    if room["status"] != "open":
        raise ConflictError(f"sensory room {room['label']!r} is {room['status']}")
    padded_start = starts - timedelta(minutes=CHANGEOVER_MINUTES)
    padded_end = ends + timedelta(minutes=CHANGEOVER_MINUTES)
    for other in store.list("sensory_bookings", where={"room_id": room["id"]}):
        if other["status"] not in ("booked", "checked_in"):
            continue
        clash = parse_ts(str(other["starts_at"])) < padded_end and padded_start < parse_ts(
            str(other["ends_at"])
        )
        if clash:
            raise ConflictError(
                f"booking #{other['id']} sits inside the {CHANGEOVER_MINUTES}-minute "
                "changeover this session needs"
            )
    if parse_ts(str(values["booked_at"])) >= starts:
        raise ValidationError("a booking cannot be made after the session starts")


def _check_cleaning(store: Store, values: Record) -> None:
    if not creating(values):
        return
    equipment = store.get("sensory_equipment", int(values["equipment_id"]))
    if equipment["kind"] == "weighted_blanket" and values["method"] not in ("launder", "steam"):
        raise ValidationError("a weighted blanket is laundered or steamed, never just wiped")
    if parse_ts(str(values["cleaned_at"])) < parse_ts(str(equipment["last_cleaned_at"])):
        raise ValidationError("cleaned_at cannot predate the last recorded clean")


def _check_reading(store: Store, values: Record) -> None:
    room = _room(store, int(values["room_id"]))
    expected = (
        1
        if reading_passes(
            int(values["decibels"]),
            int(values["lux"]),
            int(room["max_decibels"]),
            int(room["max_lux"]),
        )
        else 0
    )
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected} for this room")


ROOM_SPEC = spec(
    "sensory_rooms",
    label=text(max_length=60),
    capacity=count(minimum=1, maximum=30),
    max_decibels=count(minimum=20, maximum=90),
    max_lux=count(minimum=10, maximum=2_000),
    session_minutes=count(minimum=15, maximum=240),
    price_cents=money(),
    status=status("open", ("open", "closed")),
    unique=("label",),
    transitions={"open": ("closed",), "closed": ("open",)},
    validate=_check_room,
)

BOOKING_SPEC = spec(
    "sensory_bookings",
    room_id=ref(),
    booker_name=text(max_length=80),
    booker_email=email("booker_email"),
    starts_at=stamp(),
    ends_at=stamp(),
    party_size=count(minimum=1, maximum=30),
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

EQUIPMENT_SPEC = spec(
    "sensory_equipment",
    room_id=ref(),
    code=text(max_length=20),
    kind=text(choices=EQUIPMENT_KINDS),
    last_cleaned_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

CLEANING_SPEC = recorded_spec(
    "sensory_cleanings",
    equipment_id=ref(),
    cleaned_at=stamp(),
    method=text(choices=CLEANING_METHODS),
    cleaner_name=text(max_length=80),
    validate=_check_cleaning,
)

READING_SPEC = recorded_spec(
    "sensory_readings",
    room_id=ref(),
    read_at=stamp(),
    decibels=count(maximum=140),
    lux=count(maximum=100_000),
    passed=flag(),
    reader_name=text(max_length=80),
    validate=_check_reading,
)

SPECS = specs_of(ROOM_SPEC, BOOKING_SPEC, EQUIPMENT_SPEC, CLEANING_SPEC, READING_SPEC)


def book_session(
    store: Store,
    room_id: int,
    booker_name: str,
    booker_email: str,
    starts_at: str,
    party_size: int,
    booked_at: str,
) -> Record:
    """Book a session; the end derives from the room's session length."""
    room = _room(store, room_id)
    ends = parse_ts(starts_at, "starts_at") + timedelta(minutes=int(room["session_minutes"]))
    row = store.add(
        "sensory_bookings",
        room_id=room_id,
        booker_name=booker_name,
        booker_email=booker_email,
        starts_at=starts_at,
        ends_at=ends.strftime("%Y-%m-%dT%H:%M:%SZ"),
        party_size=party_size,
        fee_cents=session_fee_cents(int(room["price_cents"]), party_size, int(room["capacity"])),
        booked_at=booked_at,
    )
    row["room_label"] = room["label"]
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("sensory_bookings", booking_id, ("booked",), "booking")
    refund = refund_cents(int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("sensory_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["fee_cents"]) - refund
    return row


def record_cleaning(
    store: Store, equipment_id: int, cleaned_at: str, method: str, cleaner_name: str
) -> Record:
    """Record a clean and advance the equipment's cleaning clock."""
    with store.transaction():
        row = store.add(
            "sensory_cleanings",
            equipment_id=equipment_id,
            cleaned_at=cleaned_at,
            method=method,
            cleaner_name=cleaner_name,
        )
        store.patch("sensory_equipment", equipment_id, last_cleaned_at=cleaned_at)
    row["next_due_at"] = cleaning_due_at(cleaned_at)
    return row


def record_reading(
    store: Store, room_id: int, read_at: str, decibels: int, lux: int, reader_name: str
) -> Record:
    """Record sound and light; pass or fail derives from the ceilings."""
    room = _room(store, room_id)
    passed = reading_passes(decibels, lux, int(room["max_decibels"]), int(room["max_lux"]))
    row = store.add(
        "sensory_readings",
        room_id=room_id,
        read_at=read_at,
        decibels=decibels,
        lux=lux,
        passed=1 if passed else 0,
        reader_name=reader_name,
    )
    row["room_label"] = room["label"]
    return row


def cleaning_due_list(store: Store, at: datetime) -> list[Record]:
    """Equipment past its cleaning clock at an explicit date."""
    rows: list[Record] = []
    for item in store.list("sensory_equipment", where={"status": "in_service"}, order="code"):
        due = cleaning_due_at(str(item["last_cleaned_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": item["code"],
                    "kind": item["kind"],
                    "room_id": item["room_id"],
                    "last_cleaned_at": item["last_cleaned_at"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def room_position(store: Store, room_id: int) -> Record:
    """Bookings, money, equipment, and calm readings for one room."""
    room = _room(store, room_id)
    bookings = store.list("sensory_bookings", where={"room_id": room_id})
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    equipment = store.list("sensory_equipment", where={"room_id": room_id})
    readings = store.list("sensory_readings", where={"room_id": room_id, "status": "recorded"})
    return {
        "room_id": room_id,
        "label": room["label"],
        "capacity": room["capacity"],
        "bookings": len(bookings),
        "visitors": commands.total_cents(live, "party_size"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "equipment_in_service": commands.count_where(equipment, "status", "in_service"),
        "readings": len(readings),
        "readings_failed": sum(1 for row in readings if not int(row["passed"])),
    }


def sensory_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, visitors, refunds, and failed readings over a window."""
    bookings = store.between("sensory_bookings", "starts_at", start, end)
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    readings = store.between("sensory_readings", "read_at", start, end)
    cleanings = store.between("sensory_cleanings", "cleaned_at", start, end)
    return {
        "bookings": len(bookings),
        "bookings_by_status": commands.counts_by(bookings, "status", BOOKING_STATUSES),
        "visitors": commands.total_cents(live, "party_size"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "readings_failed": sum(
            1 for row in readings if row["status"] == "recorded" and not int(row["passed"])
        ),
        "cleanings": len([row for row in cleanings if row["status"] == "recorded"]),
    }


def quote_session(price_cents: int, party_size: int, capacity: int) -> Record:
    """Flat fee and headroom for a party (viewer-safe)."""
    return {
        "party_size": party_size,
        "capacity": capacity,
        "places_left": capacity - party_size,
        "fee_cents": session_fee_cents(price_cents, party_size, capacity),
        "changeover_minutes": CHANGEOVER_MINUTES,
    }


def equipment_history(store: Store, equipment_id: int) -> list[Record]:
    """One item's cleaning record, oldest clean first."""
    equipment = store.get("sensory_equipment", equipment_id)
    rows: list[Record] = []
    cleanings = store.list(
        "sensory_cleanings",
        where={"equipment_id": equipment_id, "status": "recorded"},
        order="cleaned_at",
    )
    for cleaning in cleanings:
        rows.append(
            {
                "code": equipment["code"],
                "kind": equipment["kind"],
                "cleaned_at": cleaning["cleaned_at"],
                "method": cleaning["method"],
                "cleaner_name": cleaning["cleaner_name"],
                "next_due_at": cleaning_due_at(str(cleaning["cleaned_at"])),
            }
        )
    return rows
