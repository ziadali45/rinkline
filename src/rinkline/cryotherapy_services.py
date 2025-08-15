"""Service layer for cryotherapy: specs, pure rules, domain logic.

Split from ``cryotherapy`` so the declarative and transactional
half reads separately from the CLI wiring; ``cryotherapy``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of

SCREENING_VALID_DAYS = 180
MAX_SYSTOLIC = 160
MAX_DIASTOLIC = 100
MIN_OXYGEN_BASIS_POINTS = 1_950
SESSION_GAP_MINUTES = 10
NITROGEN_ML_PER_MINUTE = 900
BOOKING_STATUSES = ("booked", "completed", "cancelled", "no_show")


def ml_from_litres(litres: Decimal) -> int:
    """Whole millilitres from a Decimal litre volume, fractions refused."""
    millilitres = litres * 1_000
    if millilitres != millilitres.to_integral_value():
        raise ValidationError(f"volume {litres} litres is not a whole number of millilitres")
    if millilitres <= 0:
        raise ValidationError("volume must be positive")
    return int(millilitres)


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


def record_screening(
    store: Store,
    client_email: str,
    screened_at: str,
    systolic: int,
    diastolic: int,
    screener_name: str,
) -> Record:
    """Record a screening; clearance derives from the pressure ceilings."""
    cleared = screening_clears(systolic, diastolic)
    row = store.add(
        "cryo_screenings",
        client_email=client_email,
        screened_at=screened_at,
        systolic=systolic,
        diastolic=diastolic,
        cleared=1 if cleared else 0,
        screener_name=screener_name,
    )
    row["valid_until"] = (parse_ts(screened_at) + timedelta(days=SCREENING_VALID_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return row


def book_session(
    store: Store,
    chamber_id: int,
    client_name: str,
    client_email: str,
    starts_at: str,
    duration_seconds: int,
    temp_c: int,
    booked_at: str,
) -> Record:
    """Book a session; screening, caps, capacity, and fee are computed."""
    chamber = _chamber(store, chamber_id)
    row = store.add(
        "cryo_sessions",
        chamber_id=chamber_id,
        client_name=client_name,
        client_email=client_email,
        starts_at=starts_at,
        duration_seconds=duration_seconds,
        temp_c=temp_c,
        fee_cents=fee_cents(int(chamber["minute_cents"]), duration_seconds),
        booked_at=booked_at,
    )
    row["chamber_label"] = chamber["label"]
    row["nitrogen_ml"] = nitrogen_ml(duration_seconds, 1)
    return row


def cancel_session(store: Store, session_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    session = store.get_in("cryo_sessions", session_id, ("booked",), "session")
    refund = refund_cents(int(session["fee_cents"]), str(session["starts_at"]), cancelled_at)
    row = store.transition("cryo_sessions", session_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(session["fee_cents"]) - refund
    return row


def record_oxygen_check(
    store: Store, chamber_id: int, checked_at: str, oxygen_basis_points: int, checker_name: str
) -> Record:
    """Record room oxygen; the verdict derives from the floor."""
    passed = oxygen_basis_points >= MIN_OXYGEN_BASIS_POINTS
    row = store.add(
        "cryo_oxygen_checks",
        chamber_id=chamber_id,
        checked_at=checked_at,
        oxygen_basis_points=oxygen_basis_points,
        passed=1 if passed else 0,
        checker_name=checker_name,
    )
    row["room_open"] = passed
    return row


def screening_expiring(store: Store, at: datetime, days: int) -> list[Record]:
    """Cleared screenings lapsing inside a horizon at an explicit date."""
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    latest: dict[str, Record] = {}
    for row in store.list("cryo_screenings", where={"status": "recorded"}):
        key = str(row["client_email"]).lower()
        if key not in latest or parse_ts(str(row["screened_at"])) > parse_ts(
            str(latest[key]["screened_at"])
        ):
            latest[key] = row
    rows: list[Record] = []
    for row in latest.values():
        if not int(row["cleared"]):
            continue
        lapses = parse_ts(str(row["screened_at"])) + timedelta(days=SCREENING_VALID_DAYS)
        if at <= lapses <= at + timedelta(days=days):
            rows.append(
                {
                    "client_email": row["client_email"],
                    "screened_at": row["screened_at"],
                    "lapses_at": lapses.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "days_left": (lapses - at).days,
                }
            )
    return sorted(rows, key=lambda item: str(item["lapses_at"]))


def chamber_position(store: Store, chamber_id: int) -> Record:
    """Sessions, money, nitrogen, and oxygen failures for one chamber."""
    chamber = _chamber(store, chamber_id)
    sessions = store.list("cryo_sessions", where={"chamber_id": chamber_id})
    live = [row for row in sessions if row["status"] in ("booked", "completed")]
    nitrogen = store.list("cryo_nitrogen", where={"chamber_id": chamber_id, "status": "recorded"})
    checks = store.list(
        "cryo_oxygen_checks", where={"chamber_id": chamber_id, "status": "recorded"}
    )
    return {
        "chamber_id": chamber_id,
        "label": chamber["label"],
        "status": chamber["status"],
        "sessions": len(sessions),
        "exposure_seconds": commands.total_cents(live, "duration_seconds"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(sessions, "refunded_cents"),
        "nitrogen_delivered_ml": commands.total_cents(nitrogen, "volume_ml"),
        "nitrogen_cost_cents": commands.total_cents(nitrogen, "cost_cents"),
        "oxygen_failures": sum(1 for row in checks if not int(row["passed"])),
    }


def cryo_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, screenings, nitrogen, and oxygen checks in a window."""
    sessions = store.between("cryo_sessions", "starts_at", start, end)
    live = [row for row in sessions if row["status"] in ("booked", "completed")]
    screenings = store.between("cryo_screenings", "screened_at", start, end)
    nitrogen = store.between("cryo_nitrogen", "delivered_at", start, end)
    checks = store.between("cryo_oxygen_checks", "checked_at", start, end)
    return {
        "sessions": len(sessions),
        "sessions_by_status": commands.counts_by(sessions, "status", BOOKING_STATUSES),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(sessions, "refunded_cents"),
        "screenings": len(screenings),
        "screenings_cleared": sum(1 for row in screenings if int(row["cleared"])),
        "nitrogen_cost_cents": commands.total_cents(nitrogen, "cost_cents"),
        "oxygen_failures": sum(
            1 for row in checks if row["status"] == "recorded" and not int(row["passed"])
        ),
    }


def quote_session(minute_cents: int, duration_seconds: int, temp_c: int) -> Record:
    """Fee, cap, and nitrogen for a planned session (viewer-safe)."""
    cap = max_duration_seconds(temp_c)
    if duration_seconds > cap:
        raise ValidationError(f"{duration_seconds} seconds exceeds the {cap}-second cap")
    return {
        "duration_seconds": duration_seconds,
        "temp_c": temp_c,
        "max_duration_seconds": cap,
        "fee_cents": fee_cents(minute_cents, duration_seconds),
        "nitrogen_ml": nitrogen_ml(duration_seconds, 1),
    }


def client_history(store: Store, client_email: str) -> list[Record]:
    """One client's screenings and sessions, oldest first."""
    rows: list[Record] = []
    for screening in store.list("cryo_screenings", order="screened_at"):
        if str(screening["client_email"]).lower() != client_email.lower():
            continue
        rows.append(
            {
                "kind": "screening",
                "at": screening["screened_at"],
                "status": "cleared" if int(screening["cleared"]) else "refused",
                "fee_cents": 0,
            }
        )
    for session in store.list("cryo_sessions", order="starts_at"):
        if str(session["client_email"]).lower() != client_email.lower():
            continue
        rows.append(
            {
                "kind": "session",
                "at": session["starts_at"],
                "status": session["status"],
                "fee_cents": session["fee_cents"],
            }
        )
    return sorted(rows, key=lambda row: str(row["at"]))
