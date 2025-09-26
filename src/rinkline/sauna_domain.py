"""Domain layer for the sauna: heat bands, exposure, validators, specs.

Split from ``sauna_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``sauna`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, overlaps, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import notice_refund_cents
from rinkline.units import tenths_from_celsius as tenths_from_celsius

CABIN_KINDS = ("finnish", "infrared", "steam")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
FAULT_KINDS = ("heater", "door_seal", "bench", "sensor", "drain")
FAULT_STATUSES = ("open", "in_progress", "done", "cancelled")
INCIDENT_KINDS = ("faint", "burn", "slip", "panic", "chest_pain")
BLOCK_MINUTES = 15
MAX_SESSION_MINUTES = 120
PRIVATE_UPLIFT_BASIS_POINTS = 15_000
READING_FRESH_MINUTES = 60
CLEANING_FRESH_MINUTES = 120
FAULT_SIDELINE_SEVERITY = 4
# Heat and humidity bands per cabin kind: tenths of a degree and
# basis points of relative humidity, both ends inclusive.
HEAT_BANDS = {
    "finnish": (700, 1_000, 500, 2_000),
    "infrared": (450, 650, 2_000, 4_000),
    "steam": (400, 500, 9_000, 10_000),
}


def heat_band(kind: str) -> tuple[int, int, int, int]:
    """Temperature and humidity band for a cabin kind."""
    if kind not in HEAT_BANDS:
        raise ValidationError(f"kind must be one of {', '.join(CABIN_KINDS)}: {kind!r}")
    return HEAT_BANDS[kind]


def reading_passes(kind: str, tenths_c: int, humidity_basis_points: int) -> bool:
    """Whether a reading sits inside both bands for the cabin kind."""
    low_c, high_c, low_h, high_h = heat_band(kind)
    return low_c <= tenths_c <= high_c and low_h <= humidity_basis_points <= high_h


def max_exposure_minutes(tenths_c: int) -> int:
    """Longest safe stretch at a temperature, hotter means shorter."""
    if tenths_c < 300 or tenths_c > 1_100:
        raise ValidationError(f"tenths_c must sit 300-1100 for a sauna: {tenths_c}")
    if tenths_c >= 950:
        return 10
    if tenths_c >= 850:
        return 15
    if tenths_c >= 750:
        return 20
    if tenths_c >= 600:
        return 30
    if tenths_c >= 450:
        return 45
    return 60


def sauna_blocks(starts_at: str, ends_at: str) -> int:
    """Started quarter-hour blocks in a sauna window, exact."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "sauna booking")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_SESSION_MINUTES:
        raise ValidationError(f"a session runs at most {MAX_SESSION_MINUTES} minutes: {minutes}")
    return (minutes + BLOCK_MINUTES - 1) // BLOCK_MINUTES


def sauna_fee_cents(
    block_cents: int, starts_at: str, ends_at: str, guests: int, private: bool
) -> int:
    """Fee per guest per started block; private hire lifts by half."""
    if block_cents < 1:
        raise ValidationError("block_cents must be positive")
    if guests < 1:
        raise ValidationError("guests must be positive")
    fee = sauna_blocks(starts_at, ends_at) * guests * block_cents
    if private:
        fee = fee * PRIVATE_UPLIFT_BASIS_POINTS // 10_000
    return fee


def sauna_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at two days, half at twelve hours."""
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, ((48, 10_000), (12, 5_000)))


def cooldown_until(ends_at: str, tenths_c: int) -> str:
    """When the cabin is cool enough to clean, exact minutes after."""
    minutes = tenths_c // 50
    return format_ts(parse_ts(ends_at, "ends_at") + timedelta(minutes=minutes))


def cleaning_ml(capacity: int, kind: str) -> int:
    """Sanitiser millilitres for one clean; steam rooms take double."""
    heat_band(kind)
    if capacity < 1:
        raise ValidationError("capacity must be positive")
    return capacity * 50 if kind == "steam" else capacity * 25


def _cabin(store: Store, cabin_id: int) -> Record:
    return store.get("sauna_cabins", cabin_id)


def _check_booking(store: Store, values: Record) -> None:
    cabin = _cabin(store, int(values["cabin_id"]))
    fee = sauna_fee_cents(
        int(cabin["block_cents"]),
        str(values["starts_at"]),
        str(values["ends_at"]),
        int(values["guests"]),
        bool(int(values["private"])),
    )
    if int(values["fee_cents"]) != fee:
        raise ValidationError(f"fee_cents must be the computed {fee}")
    if int(values["paid_cents"]) > fee:
        raise ValidationError("paid_cents must not pass the fee")
    if int(values["refunded_cents"]) > int(values["paid_cents"]):
        raise ValidationError("refunded_cents must not pass what was paid")
    if int(values["guests"]) > int(cabin["capacity"]):
        raise ValidationError(f"cabin holds {cabin['capacity']} guests")
    if not creating(values):
        return
    if cabin["status"] != "in_service":
        raise ConflictError(f"cabin {cabin['code']!r} is {cabin['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    rows = store.list_compared(
        "sauna_bookings",
        "ends_at",
        ">",
        format_ts(starts),
        where={"cabin_id": cabin["id"], "status": ("booked", "checked_in")},
        order="starts_at",
    )
    live = [
        row
        for row in rows
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"])))
    ]
    if int(values["private"]) and live:
        raise ConflictError("a private hire needs the cabin to itself")
    if any(int(row["private"]) for row in live):
        raise ConflictError("the cabin is privately hired then")
    held = sum(int(row["guests"]) for row in live)
    if held + int(values["guests"]) > int(cabin["capacity"]):
        raise ConflictError(f"cabin holds {cabin['capacity']} guests then; {held} are booked")
    for row in live:
        if str(row["guest_email"]).lower() == str(values["guest_email"]).lower():
            raise ConflictError(f"{values['guest_email']!r} already sweats then")


def _check_reading(store: Store, values: Record) -> None:
    cabin = _cabin(store, int(values["cabin_id"]))
    expected = (
        1
        if reading_passes(
            str(cabin["kind"]), int(values["tenths_c"]), int(values["humidity_basis_points"])
        )
        else 0
    )
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected} for a {cabin['kind']} cabin")


def _check_cleaning(store: Store, values: Record) -> None:
    cabin = _cabin(store, int(values["cabin_id"]))
    expected = cleaning_ml(int(cabin["capacity"]), str(cabin["kind"]))
    if int(values["chemical_ml"]) != expected:
        raise ValidationError(f"chemical_ml must be the computed {expected}")


def _check_incident(store: Store, values: Record) -> None:
    booking = store.get("sauna_bookings", int(values["booking_id"]))
    occurred = parse_ts(str(values["occurred_at"]))
    starts = parse_ts(str(booking["starts_at"]))
    ends = parse_ts(str(booking["ends_at"]))
    if not starts <= occurred <= ends:
        raise ValidationError("occurred_at sits inside the booking window")
    window_minutes = int((ends - starts).total_seconds()) // 60
    if int(values["minutes_in"]) > window_minutes:
        raise ValidationError("minutes_in must not pass the booking length")


CABIN_SPEC = spec(
    "sauna_cabins",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=CABIN_KINDS),
    capacity=count(minimum=1, maximum=30),
    block_cents=money(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

BOOKING_SPEC = spec(
    "sauna_bookings",
    cabin_id=ref(),
    guest_name=text(),
    guest_email=email("guest_email"),
    starts_at=stamp(),
    ends_at=stamp(),
    guests=count(minimum=1, maximum=30),
    private=flag(),
    status=status("booked", BOOKING_STATUSES),
    fee_cents=money(),
    paid_cents=money(default=0),
    refunded_cents=money(default=0),
    transitions={"booked": ("checked_in", "cancelled", "no_show"), "checked_in": ("completed",)},
    validate=_check_booking,
)

READING_SPEC = recorded_spec(
    "sauna_readings",
    cabin_id=ref(),
    read_at=stamp(),
    tenths_c=count(minimum=0, maximum=1_200),
    humidity_basis_points=count(minimum=0, maximum=10_000),
    passed=flag(),
    reader_name=text(),
    validate=_check_reading,
)

CLEANING_SPEC = recorded_spec(
    "sauna_cleanings",
    cabin_id=ref(),
    cleaned_at=stamp(),
    cleaner_name=text(),
    chemical_ml=count(minimum=0, maximum=5_000),
    validate=_check_cleaning,
)

FAULT_SPEC = spec(
    "sauna_faults",
    cabin_id=ref(),
    reported_at=stamp(),
    fault=text(choices=FAULT_KINDS),
    severity=count(minimum=1, maximum=5),
    cost_cents=money(default=0),
    status=status("open", FAULT_STATUSES),
    transitions={
        "open": ("in_progress", "done", "cancelled"),
        "in_progress": ("done", "cancelled"),
    },
)

INCIDENT_SPEC = recorded_spec(
    "sauna_incidents",
    booking_id=ref(),
    occurred_at=stamp(),
    kind=text(choices=INCIDENT_KINDS),
    minutes_in=count(minimum=0, maximum=240),
    ambulance=flag(),
    handled_by=text(),
    validate=_check_incident,
)

SPECS = specs_of(CABIN_SPEC, BOOKING_SPEC, READING_SPEC, CLEANING_SPEC, FAULT_SPEC, INCIDENT_SPEC)

__all__ = (
    "BLOCK_MINUTES",
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CABIN_KINDS",
    "CABIN_SPEC",
    "CLEANING_FRESH_MINUTES",
    "CLEANING_SPEC",
    "FAULT_KINDS",
    "FAULT_SIDELINE_SEVERITY",
    "FAULT_SPEC",
    "FAULT_STATUSES",
    "HEAT_BANDS",
    "INCIDENT_KINDS",
    "INCIDENT_SPEC",
    "MAX_SESSION_MINUTES",
    "PRIVATE_UPLIFT_BASIS_POINTS",
    "READING_FRESH_MINUTES",
    "READING_SPEC",
    "SPECS",
    "cleaning_ml",
    "cooldown_until",
    "heat_band",
    "max_exposure_minutes",
    "reading_passes",
    "sauna_blocks",
    "sauna_fee_cents",
    "sauna_refund_cents",
    "tenths_from_celsius",
)
