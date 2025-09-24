"""Service layer for vaccination: transactional domain logic.

Constants, pure rules, validators, and specs live in
``vaccination_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.units import tenths_from_celsius as tenths_from_celsius
from rinkline.vaccination_domain import APPOINTMENT_SPEC as APPOINTMENT_SPEC
from rinkline.vaccination_domain import APPOINTMENT_STATUSES as APPOINTMENT_STATUSES
from rinkline.vaccination_domain import BATCH_SPEC as BATCH_SPEC
from rinkline.vaccination_domain import COLD_CHAIN_MAX_TENTHS_C as COLD_CHAIN_MAX_TENTHS_C
from rinkline.vaccination_domain import COLD_CHAIN_MIN_TENTHS_C as COLD_CHAIN_MIN_TENTHS_C
from rinkline.vaccination_domain import DOSE_SPEC as DOSE_SPEC
from rinkline.vaccination_domain import FRIDGE_SPEC as FRIDGE_SPEC
from rinkline.vaccination_domain import OBSERVATION_MINUTES as OBSERVATION_MINUTES
from rinkline.vaccination_domain import SESSION_SPEC as SESSION_SPEC
from rinkline.vaccination_domain import SESSION_STATUSES as SESSION_STATUSES
from rinkline.vaccination_domain import SLOT_MINUTES as SLOT_MINUTES
from rinkline.vaccination_domain import SPECS as SPECS
from rinkline.vaccination_domain import VACCINE_KINDS as VACCINE_KINDS
from rinkline.vaccination_domain import WASTAGE_CAP_BASIS_POINTS as WASTAGE_CAP_BASIS_POINTS
from rinkline.vaccination_domain import WASTAGE_SPEC as WASTAGE_SPEC
from rinkline.vaccination_domain import _batch
from rinkline.vaccination_domain import cold_chain_passes as cold_chain_passes
from rinkline.vaccination_domain import observation_until as observation_until
from rinkline.vaccination_domain import slots_in_session as slots_in_session
from rinkline.vaccination_domain import wastage_basis_points as wastage_basis_points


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
