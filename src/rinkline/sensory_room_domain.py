"""Domain layer for sensory_room: constants, pure rules, validators, specs.

Split from ``sensory_room_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``sensory_room_services`` re-exports
these names for existing callers, and ``sensory_room`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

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
