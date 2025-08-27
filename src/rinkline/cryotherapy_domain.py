"""Domain layer for cryotherapy: constants, pure rules, validators, specs.

Split from ``cryotherapy_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``cryotherapy_services`` re-exports
these names for existing callers, and ``cryotherapy`` wires the CLI.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import ml_from_litres as ml_from_litres

SCREENING_VALID_DAYS = 180
MAX_SYSTOLIC = 160
MAX_DIASTOLIC = 100
MIN_OXYGEN_BASIS_POINTS = 1_950
SESSION_GAP_MINUTES = 10
NITROGEN_ML_PER_MINUTE = 900
BOOKING_STATUSES = ("booked", "completed", "cancelled", "no_show")


def max_duration_seconds(temp_c: int) -> int:
    """Longest safe exposure by temperature band, colder means shorter."""
    if temp_c > -60 or temp_c < -160:
        raise ValidationError(f"temp_c must sit -160..-60 for a cryo session: {temp_c}")
    if temp_c <= -130:
        return 180
    if temp_c <= -110:
        return 240
    if temp_c <= -85:
        return 300
    return 360


def fee_cents(minute_cents: int, duration_seconds: int) -> int:
    """Exact fee per started minute of exposure."""
    if minute_cents < 1:
        raise ValidationError("minute_cents must be positive")
    if duration_seconds < 30:
        raise ValidationError("a cryo session runs at least 30 seconds")
    minutes = (duration_seconds + 59) // 60
    return minutes * minute_cents


def refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at a day's notice, half at three hours."""
    if fee < 0:
        raise ValidationError("fee must not be negative")
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=1):
        return fee
    if notice >= timedelta(hours=3):
        return fee // 2
    return 0


def screening_clears(systolic: int, diastolic: int) -> bool:
    """Blood pressure inside the ceilings a screener may clear."""
    if systolic < 70 or diastolic < 40:
        raise ValidationError("blood pressure reading is implausibly low; remeasure")
    return systolic <= MAX_SYSTOLIC and diastolic <= MAX_DIASTOLIC


def nitrogen_ml(duration_seconds: int, clients: int) -> int:
    """Estimated nitrogen boil-off for a session, whole millilitres."""
    if duration_seconds < 1 or clients < 1:
        raise ValidationError("duration and clients must be positive")
    minutes = (duration_seconds + 59) // 60
    return minutes * NITROGEN_ML_PER_MINUTE * clients


def _chamber(store: Store, chamber_id: int) -> Record:
    return store.get("cryo_chambers", chamber_id)


def _check_chamber(_store: Store, values: Record) -> None:
    max_duration_seconds(int(values["min_temp_c"]))
    fee_cents(int(values["minute_cents"]), 60)


def _latest_screening(store: Store, client_email: str, at: datetime) -> Record | None:
    rows = [
        row
        for row in store.list("cryo_screenings", where={"status": "recorded"})
        if str(row["client_email"]).lower() == client_email.lower()
        and parse_ts(str(row["screened_at"])) <= at
    ]
    if not rows:
        return None
    return max(rows, key=lambda row: parse_ts(str(row["screened_at"])))


def _check_session(store: Store, values: Record) -> None:
    chamber = _chamber(store, int(values["chamber_id"]))
    if int(values["temp_c"]) < int(chamber["min_temp_c"]):
        raise ValidationError(
            f"chamber {chamber['label']!r} bottoms out at {chamber['min_temp_c']} C"
        )
    cap = max_duration_seconds(int(values["temp_c"]))
    if int(values["duration_seconds"]) > cap:
        raise ValidationError(
            f"{values['duration_seconds']} seconds at {values['temp_c']} C "
            f"exceeds the {cap}-second cap"
        )
    expected = fee_cents(int(chamber["minute_cents"]), int(values["duration_seconds"]))
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    if not creating(values):
        return
    if chamber["status"] != "in_service":
        raise ConflictError(f"chamber {chamber['label']!r} is {chamber['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    screening = _latest_screening(store, str(values["client_email"]), starts)
    if screening is None:
        raise ConflictError(f"no screening on file for {values['client_email']}")
    if not int(screening["cleared"]):
        raise ConflictError(f"the latest screening for {values['client_email']} did not clear")
    age = starts - parse_ts(str(screening["screened_at"]))
    if age > timedelta(days=SCREENING_VALID_DAYS):
        raise ConflictError(
            f"screening for {values['client_email']} is {age.days} days old; "
            f"it lapses after {SCREENING_VALID_DAYS}"
        )
    same_chamber = [
        row
        for row in store.list("cryo_sessions", where={"chamber_id": chamber["id"]})
        if row["status"] == "booked"
    ]
    overlapping = [
        row
        for row in same_chamber
        if abs((parse_ts(str(row["starts_at"])) - starts).total_seconds())
        < SESSION_GAP_MINUTES * 60
    ]
    if len(overlapping) + 1 > int(chamber["capacity"]):
        raise ConflictError(
            f"chamber {chamber['label']!r} already holds {len(overlapping)} clients then; "
            f"capacity is {chamber['capacity']}"
        )
    if parse_ts(str(values["booked_at"])) >= starts:
        raise ValidationError("a booking cannot be made after the session starts")


def _check_screening(_store: Store, values: Record) -> None:
    expected = 1 if screening_clears(int(values["systolic"]), int(values["diastolic"])) else 0
    if int(values["cleared"]) != expected:
        raise ValidationError(f"cleared must be the computed {expected} for this blood pressure")


def _check_oxygen(_store: Store, values: Record) -> None:
    expected = 1 if int(values["oxygen_basis_points"]) >= MIN_OXYGEN_BASIS_POINTS else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; oxygen under "
            f"{MIN_OXYGEN_BASIS_POINTS} basis points fails the room"
        )


CHAMBER_SPEC = spec(
    "cryo_chambers",
    label=text(max_length=40),
    min_temp_c=count(minimum=-160, maximum=-60),
    capacity=count(minimum=1, maximum=6),
    minute_cents=money(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("label",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_chamber,
)

SESSION_SPEC = spec(
    "cryo_sessions",
    chamber_id=ref(),
    client_name=text(max_length=80),
    client_email=email("client_email"),
    starts_at=stamp(),
    duration_seconds=count(minimum=30, maximum=600),
    temp_c=count(minimum=-160, maximum=-60),
    booked_at=stamp(),
    fee_cents=money(),
    refunded_cents=money(default=0),
    status=status("booked", BOOKING_STATUSES),
    transitions={"booked": ("completed", "cancelled", "no_show")},
    validate=_check_session,
)

SCREENING_SPEC = recorded_spec(
    "cryo_screenings",
    client_email=email("client_email"),
    screened_at=stamp(),
    systolic=count(minimum=50, maximum=300),
    diastolic=count(minimum=30, maximum=200),
    cleared=flag(),
    screener_name=text(max_length=80),
    validate=_check_screening,
)

NITROGEN_SPEC = recorded_spec(
    "cryo_nitrogen",
    chamber_id=ref(),
    delivered_at=stamp(),
    volume_ml=count(minimum=1, maximum=10_000_000),
    cost_cents=money(),
)

OXYGEN_SPEC = recorded_spec(
    "cryo_oxygen_checks",
    chamber_id=ref(),
    checked_at=stamp(),
    oxygen_basis_points=count(minimum=0, maximum=10_000),
    passed=flag(),
    checker_name=text(max_length=80),
    validate=_check_oxygen,
)

SPECS = specs_of(CHAMBER_SPEC, SESSION_SPEC, SCREENING_SPEC, NITROGEN_SPEC, OXYGEN_SPEC)
