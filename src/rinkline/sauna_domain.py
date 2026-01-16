"""Domain layer for the sauna: heat bands, exposure, validators, specs.

Split from ``sauna_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``sauna`` wires the CLI.
Scoring constants and arithmetic live in ``sauna_scoring``.
"""

from __future__ import annotations

from rinkline.dates import format_ts, overlaps, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sauna_scoring import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.sauna_scoring import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.sauna_scoring import CABIN_KINDS as CABIN_KINDS
from rinkline.sauna_scoring import CLEANING_FRESH_MINUTES as CLEANING_FRESH_MINUTES
from rinkline.sauna_scoring import FAULT_KINDS as FAULT_KINDS
from rinkline.sauna_scoring import FAULT_SIDELINE_SEVERITY as FAULT_SIDELINE_SEVERITY
from rinkline.sauna_scoring import FAULT_STATUSES as FAULT_STATUSES
from rinkline.sauna_scoring import HEAT_BANDS as HEAT_BANDS
from rinkline.sauna_scoring import INCIDENT_KINDS as INCIDENT_KINDS
from rinkline.sauna_scoring import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.sauna_scoring import PRIVATE_UPLIFT_BASIS_POINTS as PRIVATE_UPLIFT_BASIS_POINTS
from rinkline.sauna_scoring import READING_FRESH_MINUTES as READING_FRESH_MINUTES
from rinkline.sauna_scoring import cleaning_ml as cleaning_ml
from rinkline.sauna_scoring import cooldown_until as cooldown_until
from rinkline.sauna_scoring import heat_band as heat_band
from rinkline.sauna_scoring import max_exposure_minutes as max_exposure_minutes
from rinkline.sauna_scoring import reading_passes as reading_passes
from rinkline.sauna_scoring import sauna_blocks as sauna_blocks
from rinkline.sauna_scoring import sauna_fee_cents as sauna_fee_cents
from rinkline.sauna_scoring import sauna_refund_cents as sauna_refund_cents
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import tenths_from_celsius as tenths_from_celsius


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
