"""Service layer for vaccination: specs, pure rules, domain logic.

Split from ``vaccination`` so the declarative and transactional
half reads separately from the CLI wiring; ``vaccination``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import tenths_from_celsius as tenths_from_celsius

VACCINE_KINDS = ("influenza", "covid", "rsv", "mmr", "tetanus")
SESSION_STATUSES = ("scheduled", "open", "closed", "cancelled")
APPOINTMENT_STATUSES = ("booked", "arrived", "vaccinated", "deferred", "no_show", "cancelled")
COLD_CHAIN_MIN_TENTHS_C = 20
COLD_CHAIN_MAX_TENTHS_C = 80
SLOT_MINUTES = 10
OBSERVATION_MINUTES = 15
WASTAGE_CAP_BASIS_POINTS = 1_000


def cold_chain_passes(tenths_c: int) -> bool:
    """Fridge discipline: two to eight degrees, stated in tenths."""
    return COLD_CHAIN_MIN_TENTHS_C <= tenths_c <= COLD_CHAIN_MAX_TENTHS_C


def slots_in_session(starts_at: str, ends_at: str, stations: int) -> int:
    """Exact appointment slots a session can hold."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "vaccination session")
    if stations < 1:
        raise ValidationError("stations must be positive")
    minutes = int((ends - starts).total_seconds()) // 60
    return minutes // SLOT_MINUTES * stations


def wastage_basis_points(wasted: int, doses: int) -> int:
    """Wasted share of opened doses, exact basis points."""
    if doses < 1:
        raise ValidationError("doses must be positive")
    if wasted < 0 or wasted > doses:
        raise ValidationError("wasted must sit inside the opened doses")
    return wasted * 10_000 // doses


def observation_until(vaccinated_at: str) -> str:
    """End of the post-vaccination wait, exact minutes after."""
    moment = parse_ts(vaccinated_at, "vaccinated_at") + timedelta(minutes=OBSERVATION_MINUTES)
    return format_ts(moment)


def _batch(store: Store, batch_id: int) -> Record:
    return store.get("vaccine_batches", batch_id)


def _check_batch(_store: Store, values: Record) -> None:
    received = parse_ts(str(values["received_at"]), "received_at")
    expires = parse_ts(str(values["expires_at"]), "expires_at")
    if expires <= received:
        raise ValidationError("a batch expires after it is received, not before")


def _check_session(store: Store, values: Record) -> None:
    batch = _batch(store, int(values["batch_id"]))
    slots_in_session(str(values["starts_at"]), str(values["ends_at"]), int(values["stations"]))
    if parse_ts(str(values["ends_at"])) > parse_ts(str(batch["expires_at"])):
        raise ValidationError(
            f"batch {batch['lot_code']!r} expires {batch['expires_at']}, before this session ends"
        )
    if creating(values) and batch["status"] != "in_stock":
        raise ConflictError(f"batch {batch['lot_code']!r} is {batch['status']}")


def _check_appointment(store: Store, values: Record) -> None:
    session = store.get("vaccination_sessions", int(values["session_id"]))
    if not creating(values):
        return
    if session["status"] not in ("scheduled", "open"):
        raise ConflictError(f"session is {session['status']}")
    slot = parse_ts(str(values["slot_at"]), "slot_at")
    if not parse_ts(str(session["starts_at"])) <= slot < parse_ts(str(session["ends_at"])):
        raise ValidationError("slot_at sits inside the session window")
    booked = store.count(
        "vaccination_appointments",
        {"session_id": session["id"], "status": ("booked", "arrived", "vaccinated")},
    )
    capacity = slots_in_session(
        str(session["starts_at"]), str(session["ends_at"]), int(session["stations"])
    )
    if booked >= capacity:
        raise ConflictError(f"session is full at {capacity} appointments")
    same_slot = store.count(
        "vaccination_appointments",
        {
            "session_id": session["id"],
            "slot_at": values["slot_at"],
            "status": ("booked", "arrived", "vaccinated"),
        },
    )
    if same_slot >= int(session["stations"]):
        raise ConflictError("every station is booked at that slot")
    matches = store.list_lower(
        "vaccination_appointments",
        "patient_email",
        str(values["patient_email"]),
        where={"session_id": session["id"], "status": ("booked", "arrived")},
    )
    if matches:
        raise ConflictError(f"{values['patient_email']!r} already holds an appointment")


def _check_dose(store: Store, values: Record) -> None:
    appointment = store.get("vaccination_appointments", int(values["appointment_id"]))
    batch = _batch(store, int(values["batch_id"]))
    if parse_ts(str(values["vaccinated_at"])) > parse_ts(str(batch["expires_at"])):
        raise ValidationError(f"batch {batch['lot_code']!r} had expired before this dose")
    if not creating(values):
        return
    if appointment["status"] not in ("arrived", "booked"):
        raise ConflictError(f"appointment is {appointment['status']}")
    session = store.get("vaccination_sessions", int(appointment["session_id"]))
    if int(session["batch_id"]) != int(batch["id"]):
        raise ValidationError("the dose batch is the session's batch, not another fridge's")
    given = store.sum_field(
        "vaccination_doses", "doses", {"batch_id": batch["id"], "status": "recorded"}
    )
    wasted = store.sum_field(
        "vaccination_wastage", "doses", {"batch_id": batch["id"], "status": "recorded"}
    )
    if given + wasted + int(values["doses"]) > int(batch["doses"]):
        raise ConflictError(
            f"batch {batch['lot_code']!r} holds {batch['doses']} doses; "
            f"{given + wasted} are already accounted for"
        )


def _check_fridge(_store: Store, values: Record) -> None:
    expected = 1 if cold_chain_passes(int(values["tenths_c"])) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; the fridge band is "
            f"{COLD_CHAIN_MIN_TENTHS_C}-{COLD_CHAIN_MAX_TENTHS_C} tenths"
        )


def _check_wastage(store: Store, values: Record) -> None:
    batch = _batch(store, int(values["batch_id"]))
    if not creating(values):
        return
    given = store.sum_field(
        "vaccination_doses", "doses", {"batch_id": batch["id"], "status": "recorded"}
    )
    wasted = store.sum_field(
        "vaccination_wastage", "doses", {"batch_id": batch["id"], "status": "recorded"}
    )
    if given + wasted + int(values["doses"]) > int(batch["doses"]):
        raise ConflictError(f"batch {batch['lot_code']!r} cannot waste doses it never held")


BATCH_SPEC = spec(
    "vaccine_batches",
    lot_code=text(max_length=40),
    kind=text(choices=VACCINE_KINDS),
    doses=count(minimum=1, maximum=100_000),
    received_at=stamp(),
    expires_at=stamp(),
    cost_cents=money(),
    status=status("in_stock", ("in_stock", "exhausted", "quarantined", "expired")),
    unique=("lot_code",),
    transitions={
        "in_stock": ("exhausted", "quarantined", "expired"),
        "quarantined": ("in_stock", "expired"),
    },
    validate=_check_batch,
)

SESSION_SPEC = spec(
    "vaccination_sessions",
    batch_id=ref(),
    venue_label=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    stations=count(minimum=1, maximum=40),
    status=status("scheduled", SESSION_STATUSES),
    transitions={
        "scheduled": ("open", "cancelled"),
        "open": ("closed", "cancelled"),
    },
    validate=_check_session,
)

APPOINTMENT_SPEC = spec(
    "vaccination_appointments",
    session_id=ref(),
    patient_name=text(),
    patient_email=email("patient_email"),
    slot_at=stamp(),
    consent=flag(),
    status=status("booked", APPOINTMENT_STATUSES),
    transitions={
        "booked": ("arrived", "vaccinated", "deferred", "no_show", "cancelled"),
        "arrived": ("vaccinated", "deferred", "no_show"),
    },
    validate=_check_appointment,
)

DOSE_SPEC = recorded_spec(
    "vaccination_doses",
    appointment_id=ref(),
    batch_id=ref(),
    vaccinated_at=stamp(),
    vaccinator_name=text(),
    doses=count(minimum=1, maximum=10),
    validate=_check_dose,
)

FRIDGE_SPEC = recorded_spec(
    "vaccination_fridge_checks",
    batch_id=ref(),
    checked_at=stamp(),
    tenths_c=count(minimum=-500, maximum=500),
    passed=flag(),
    checker_name=text(),
    validate=_check_fridge,
)

WASTAGE_SPEC = recorded_spec(
    "vaccination_wastage",
    batch_id=ref(),
    wasted_at=stamp(),
    doses=count(minimum=1, maximum=10_000),
    reason=text(choices=("dropped", "expired_vial", "temperature", "other")),
    validate=_check_wastage,
)

SPECS = specs_of(BATCH_SPEC, SESSION_SPEC, APPOINTMENT_SPEC, DOSE_SPEC, FRIDGE_SPEC, WASTAGE_SPEC)


def book_appointment(
    store: Store,
    session_id: int,
    patient_name: str,
    patient_email: str,
    slot_at: str,
    consent: bool,
) -> Record:
    """Book a slot; consent is stated, capacity counted live."""
    if not consent:
        raise ValidationError("vaccination needs recorded consent before booking")
    return store.add(
        "vaccination_appointments",
        session_id=session_id,
        patient_name=patient_name,
        patient_email=patient_email,
        slot_at=slot_at,
        consent=1,
    )


def record_dose(
    store: Store, appointment_id: int, vaccinated_at: str, vaccinator_name: str
) -> Record:
    """Give the dose; appointment and batch move together.

    The batch comes from the session, stock is counted in the
    creating transaction, and the observation wait is stated.
    """
    appointment = store.get_in(
        "vaccination_appointments", appointment_id, ("booked", "arrived"), "appointment"
    )
    if not int(appointment["consent"]):
        raise ConflictError("no recorded consent for this appointment")
    session = store.get("vaccination_sessions", int(appointment["session_id"]))
    with store.transaction():
        row = store.add(
            "vaccination_doses",
            appointment_id=appointment_id,
            batch_id=int(session["batch_id"]),
            vaccinated_at=vaccinated_at,
            vaccinator_name=vaccinator_name,
            doses=1,
        )
        store.transition("vaccination_appointments", appointment_id, "vaccinated")
    row["observation_until"] = observation_until(vaccinated_at)
    return row


def record_fridge_check(
    store: Store, batch_id: int, checked_at: str, tenths_c: int, checker_name: str
) -> Record:
    """Check the fridge; a failed band quarantines the batch."""
    batch = _batch(store, batch_id)
    passed = 1 if cold_chain_passes(tenths_c) else 0
    with store.transaction():
        row = store.add(
            "vaccination_fridge_checks",
            batch_id=batch_id,
            checked_at=checked_at,
            tenths_c=tenths_c,
            passed=passed,
            checker_name=checker_name,
        )
        if not passed and batch["status"] == "in_stock":
            store.transition("vaccine_batches", batch_id, "quarantined")
    return row


def batch_position(store: Store, batch_id: int) -> Record:
    """Doses given, wasted, and left for one batch, with wastage."""
    batch = _batch(store, batch_id)
    given = store.sum_field(
        "vaccination_doses", "doses", {"batch_id": batch_id, "status": "recorded"}
    )
    wasted = store.sum_field(
        "vaccination_wastage", "doses", {"batch_id": batch_id, "status": "recorded"}
    )
    opened = given + wasted
    return {
        "batch_id": batch_id,
        "lot_code": batch["lot_code"],
        "kind": batch["kind"],
        "status": batch["status"],
        "doses": batch["doses"],
        "given": given,
        "wasted": wasted,
        "left": int(batch["doses"]) - opened,
        "wastage_basis_points": wastage_basis_points(wasted, opened) if opened else 0,
        "wastage_over_cap": bool(
            opened and wastage_basis_points(wasted, opened) > WASTAGE_CAP_BASIS_POINTS
        ),
        "fridge_failures": store.count(
            "vaccination_fridge_checks",
            {"batch_id": batch_id, "status": "recorded", "passed": 0},
        ),
    }


def expiring_batches(store: Store, at: datetime, within_days: int) -> list[Record]:
    """In-stock batches expiring inside a stated horizon, in SQL."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    rows = store.list_between(
        "vaccine_batches",
        "expires_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "in_stock"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["expires_at"])) - at).days
    return rows


def vaccination_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, doses, wastage, and fridge failures over a window."""
    window = store.window(start, end)
    return {
        "sessions": window.count("vaccination_sessions", "starts_at"),
        "appointments_by_status": store.group_counts(
            "vaccination_appointments", "status", choices=APPOINTMENT_STATUSES
        ),
        "doses_given": window.total(
            "vaccination_doses", "doses", "vaccinated_at", status="recorded"
        ),
        "doses_wasted": window.total(
            "vaccination_wastage", "doses", "wasted_at", status="recorded"
        ),
        "fridge_failures": window.count(
            "vaccination_fridge_checks", "checked_at", status="recorded", passed=0
        ),
        "batches_in_stock": store.count("vaccine_batches", {"status": "in_stock"}),
        "batch_cost_cents": store.sum_field(
            "vaccine_batches", "cost_cents", {"status": ("in_stock", "exhausted")}
        ),
    }


def quote_session(starts_at: str, ends_at: str, stations: int) -> Record:
    """Slots and observation wait for a session (viewer-safe)."""
    return {
        "slots": slots_in_session(starts_at, ends_at, stations),
        "slot_minutes": SLOT_MINUTES,
        "observation_minutes": OBSERVATION_MINUTES,
        "cold_chain_tenths_c": [COLD_CHAIN_MIN_TENTHS_C, COLD_CHAIN_MAX_TENTHS_C],
    }
