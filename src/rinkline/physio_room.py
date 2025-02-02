"""Physio room: practitioners, treatment bookings, room checks.

Rules unique to this slice:
- A practitioner books treatments only while their registration
  is in date at the appointment time; an expired registration is
  refused by name and date, not discovered at audit. Registration
  numbers are sensitive and never leave the manager register.
- One room, one treatment at a time: bookings may not overlap
  (back-to-back is fine), run 15 to 90 minutes, and need a
  recorded consent flag. Clinical notes are deliberately not
  stored — the register holds who, when, and how long, never
  what was wrong with them.
- The room is checked daily for couch paper, sharps bin, and
  handwash stock; a failed check closes the room for bookings
  that day until a passing check is recorded. Equipment (TENS,
  ultrasound, exercise bike) is serviced on its own clock.
- Patient names make bookings and the summary manager-only, and
  the practitioner register carries registration numbers, so it
  is manager-only too. Room checks and equipment need an
  operator; the catalogue is viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text

TREATMENT_KINDS = ("assessment", "manual_therapy", "rehab_exercise", "taping", "return_to_play")
EQUIPMENT_KINDS = ("tens", "ultrasound", "exercise_bike", "treatment_couch", "ice_machine")
MIN_BOOKING_MINUTES = 15
MAX_BOOKING_MINUTES = 90
EQUIPMENT_SERVICE_DAYS = 180


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes between explicit start and end, bounded."""
    minutes = int(
        (parse_ts(ends_at, "ends_at") - parse_ts(starts_at, "starts_at")).total_seconds() // 60
    )
    if not MIN_BOOKING_MINUTES <= minutes <= MAX_BOOKING_MINUTES:
        raise ValidationError(
            f"booking must run {MIN_BOOKING_MINUTES}-{MAX_BOOKING_MINUTES} minutes: {minutes}"
        )
    return minutes


def equipment_due(last_serviced_at: str) -> str:
    """Next service due date, exact days from the last service."""
    return format_ts(
        parse_ts(last_serviced_at, "last_serviced_at") + timedelta(days=EQUIPMENT_SERVICE_DAYS)
    )


def _validate_booking(store: Store, values: Record) -> None:
    practitioner = store.get("physio_practitioners", int(values["practitioner_id"]))
    if practitioner["status"] != "active" and "id" not in values:
        raise ConflictError(f"practitioner {practitioner['name']} is {practitioner['status']}")
    if parse_ts(str(practitioner["registration_expires_at"])) <= parse_ts(str(values["starts_at"])):
        raise ConflictError(
            f"registration for {practitioner['name']} expired "
            f"{practitioner['registration_expires_at']}"
        )
    if not int(values["consent_recorded"]):
        raise ValidationError("consent must be recorded before treatment")
    expected = booking_minutes(str(values["starts_at"]), str(values["ends_at"]))
    if int(values["minutes"]) != expected:
        raise ValidationError(f"minutes must be the computed {expected}")


PRACTITIONER_SPEC = spec(
    "physio_practitioners",
    name=text(max_length=80),
    registration_number=text(max_length=40),
    registration_expires_at=stamp(),
    status=status("active", ("active", "suspended", "left")),
    unique=("registration_number",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

BOOKING_SPEC = spec(
    "physio_bookings",
    practitioner_id=ref(),
    patient_name=text(max_length=80),
    kind=text(choices=TREATMENT_KINDS),
    starts_at=stamp(),
    ends_at=stamp(),
    minutes=count(minimum=1, maximum=240),
    consent_recorded=flag(),
    fee_cents=money(default=0),
    status=status("booked", ("booked", "completed", "cancelled", "no_show")),
    transitions={"booked": ("completed", "cancelled", "no_show")},
    validate=_validate_booking,
)

ROOM_CHECK_SPEC = spec(
    "physio_room_checks",
    checked_at=stamp(),
    couch_paper_ok=flag(),
    sharps_bin_ok=flag(),
    handwash_ok=flag(),
    passed=flag(),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

EQUIPMENT_SPEC = spec(
    "physio_equipment",
    code=text(max_length=20),
    kind=text(choices=EQUIPMENT_KINDS),
    last_serviced_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

SPECS = {s.table: s for s in (PRACTITIONER_SPEC, BOOKING_SPEC, ROOM_CHECK_SPEC, EQUIPMENT_SPEC)}


# -- service layer ---------------------------------------------------
def book_treatment(
    store: Store,
    practitioner_id: int,
    patient_name: str,
    kind: str,
    starts_at: str,
    ends_at: str,
    consent_recorded: bool,
    fee_cents: int,
) -> Record:
    """Book the room; overlap and a closed room are refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    minutes = booking_minutes(starts_at, ends_at)
    with store.transaction():
        for row in store.list("physio_bookings", where={"status": "booked"}):
            if parse_ts(str(row["starts_at"])) < ends and starts < parse_ts(str(row["ends_at"])):
                raise ConflictError("the physio room is already booked then")
        checks = [
            row
            for row in store.list(
                "physio_room_checks", where={"status": "recorded"}, order="checked_at"
            )
            if parse_ts(str(row["checked_at"])).date() == starts.date()
        ]
        if checks and not int(checks[-1]["passed"]):
            raise ConflictError("the room failed its check today and is closed")
        entry = store.create(
            "physio_bookings",
            {
                "practitioner_id": practitioner_id,
                "patient_name": patient_name,
                "kind": kind,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "minutes": minutes,
                "consent_recorded": 1 if consent_recorded else 0,
                "fee_cents": fee_cents,
            },
        )
    entry["clinical_notes_stored"] = False
    return entry


def record_room_check(
    store: Store,
    checked_at: str,
    couch_paper_ok: bool,
    sharps_bin_ok: bool,
    handwash_ok: bool,
    checker_name: str,
) -> Record:
    """Daily room check; the verdict is all three, never two."""
    parse_ts(checked_at, "checked_at")
    passed = couch_paper_ok and sharps_bin_ok and handwash_ok
    entry = store.create(
        "physio_room_checks",
        {
            "checked_at": checked_at,
            "couch_paper_ok": 1 if couch_paper_ok else 0,
            "sharps_bin_ok": 1 if sharps_bin_ok else 0,
            "handwash_ok": 1 if handwash_ok else 0,
            "passed": 1 if passed else 0,
            "checker_name": checker_name,
        },
    )
    entry["room_open"] = passed
    return entry


def equipment_due_list(store: Store, at: datetime) -> list[Record]:
    """Equipment past its service clock at an explicit date."""
    rows: list[Record] = []
    for item in store.list("physio_equipment", where={"status": "in_service"}, order="code"):
        due = equipment_due(str(item["last_serviced_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": item["code"],
                    "kind": item["kind"],
                    "last_serviced_at": item["last_serviced_at"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def service_equipment(store: Store, equipment_id: int, serviced_at: str) -> Record:
    """Record a service; the next due date derives from it."""
    parse_ts(serviced_at, "serviced_at")
    entry = store.update("physio_equipment", equipment_id, {"last_serviced_at": serviced_at})
    entry["next_due_at"] = equipment_due(serviced_at)
    return entry


def physio_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, minutes, fees, room checks, and equipment."""
    return {
        "bookings": store.count_between("physio_bookings", "starts_at", start, end),
        "completed": store.count_between(
            "physio_bookings", "starts_at", start, end, {"status": "completed"}
        ),
        "no_shows": store.count_between(
            "physio_bookings", "starts_at", start, end, {"status": "no_show"}
        ),
        "treatment_minutes": store.sum_between(
            "physio_bookings", "minutes", "starts_at", start, end
        ),
        "fees_cents": store.sum_between("physio_bookings", "fee_cents", "starts_at", start, end),
        "by_kind": store.group_counts(
            "physio_bookings", "kind", window=("starts_at", start, end), choices=TREATMENT_KINDS
        ),
        "room_checks": store.count_between("physio_room_checks", "checked_at", start, end),
        "room_checks_failed": store.count_between(
            "physio_room_checks", "checked_at", start, end, {"passed": 0}
        ),
        "practitioners_active": store.count("physio_practitioners", {"status": "active"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    treatment_kinds=TREATMENT_KINDS,
    equipment_kinds=EQUIPMENT_KINDS,
    min_booking_minutes=MIN_BOOKING_MINUTES,
    max_booking_minutes=MAX_BOOKING_MINUTES,
)
add_practitioner = commands.creator(
    "physio_practitioners", ("name", "registration_number", "registration_expires_at")
)
list_practitioners = commands.lister("physio_practitioners", order="name", filters=("status",))
list_bookings = commands.lister("physio_bookings", order="starts_at", filters=("status", "kind"))
add_equipment = commands.creator("physio_equipment", ("code", "kind", "last_serviced_at"))
complete_booking = commands.dated_transitioner("physio_bookings", "completed")
cancel_booking = commands.dated_transitioner("physio_bookings", "cancelled")
no_show = commands.dated_transitioner("physio_bookings", "no_show")
book = commands.delegate(
    book_treatment,
    "practitioner_id:int",
    "patient_name",
    "kind",
    "starts_at",
    "ends_at",
    "consent_recorded:flag",
    "fee_cents:int=0",
)
room_check = commands.delegate(
    record_room_check,
    "checked_at",
    "couch_paper_ok:flag",
    "sharps_bin_ok:flag",
    "handwash_ok:flag",
    "checker_name",
)
due = commands.delegate(equipment_due_list, "at:date")
service = commands.delegate(service_equipment, "id:int", "serviced_at")
summary = commands.delegate(physio_summary, "window")

COMMANDS = commands.registry(
    "physio",
    ("catalogue", "Treatment and equipment kinds.", catalogue),
    ("practitioner-add", "Add a practitioner (manager).", add_practitioner),
    ("practitioners", "Practitioner register (manager).", list_practitioners),
    ("book", "Book a treatment (manager).", book),
    ("bookings", "Booking register (manager).", list_bookings),
    ("complete", "Complete a booking (manager).", complete_booking),
    ("cancel", "Cancel a booking (manager).", cancel_booking),
    ("no-show", "Mark a no-show (manager).", no_show),
    ("room-check", "Daily room check.", room_check),
    ("equipment-add", "Add equipment (manager).", add_equipment),
    ("equipment-due", "Equipment past service.", due),
    ("equipment-service", "Record a service.", service),
    ("summary", "Physio summary (manager).", summary),
)
