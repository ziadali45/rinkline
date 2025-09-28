"""Service layer for hearing tests: transactional domain logic.

Constants, pure rules, validators, and specs live in
``hearing_tests_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.hearing_tests_domain import APPOINTMENT_KINDS as APPOINTMENT_KINDS
from rinkline.hearing_tests_domain import APPOINTMENT_SPEC as APPOINTMENT_SPEC
from rinkline.hearing_tests_domain import APPOINTMENT_STATUSES as APPOINTMENT_STATUSES
from rinkline.hearing_tests_domain import ASYMMETRY_LIMIT_DB_TENTHS as ASYMMETRY_LIMIT_DB_TENTHS
from rinkline.hearing_tests_domain import AUDIOMETER_SPEC as AUDIOMETER_SPEC
from rinkline.hearing_tests_domain import BOOTH_SPEC as BOOTH_SPEC
from rinkline.hearing_tests_domain import CALIBRATION_SPEC as CALIBRATION_SPEC
from rinkline.hearing_tests_domain import CALIBRATION_VALID_DAYS as CALIBRATION_VALID_DAYS
from rinkline.hearing_tests_domain import DEVIATION_LIMIT_DB_TENTHS as DEVIATION_LIMIT_DB_TENTHS
from rinkline.hearing_tests_domain import EARS as EARS
from rinkline.hearing_tests_domain import FREQUENCIES_HZ as FREQUENCIES_HZ
from rinkline.hearing_tests_domain import KIND_FEE_CENTS as KIND_FEE_CENTS
from rinkline.hearing_tests_domain import KIND_MINUTES as KIND_MINUTES
from rinkline.hearing_tests_domain import PTA_FREQUENCIES_HZ as PTA_FREQUENCIES_HZ
from rinkline.hearing_tests_domain import REFERRAL_REASONS as REFERRAL_REASONS
from rinkline.hearing_tests_domain import REFERRAL_SPEC as REFERRAL_SPEC
from rinkline.hearing_tests_domain import REFERRAL_STATUSES as REFERRAL_STATUSES
from rinkline.hearing_tests_domain import REFERRAL_URGENCIES as REFERRAL_URGENCIES
from rinkline.hearing_tests_domain import SEVERE_PTA_DB_TENTHS as SEVERE_PTA_DB_TENTHS
from rinkline.hearing_tests_domain import SPECS as SPECS
from rinkline.hearing_tests_domain import THRESHOLD_SPEC as THRESHOLD_SPEC
from rinkline.hearing_tests_domain import _audiometer as _audiometer
from rinkline.hearing_tests_domain import _booth as _booth
from rinkline.hearing_tests_domain import appointment_minutes as appointment_minutes
from rinkline.hearing_tests_domain import calibration_due_at as calibration_due_at
from rinkline.hearing_tests_domain import hearing_fee_cents as hearing_fee_cents
from rinkline.hearing_tests_domain import hearing_grade as hearing_grade
from rinkline.hearing_tests_domain import hearing_refund_cents as hearing_refund_cents
from rinkline.hearing_tests_domain import pta_tenths as pta_tenths
from rinkline.hearing_tests_domain import referral_reason as referral_reason
from rinkline.store import Record, Store


def book_hearing(
    store: Store,
    booth_id: int,
    audiometer_id: int,
    patient_name: str,
    patient_email: str,
    kind: str,
    starts_at: str,
    concession: bool,
) -> Record:
    """Book a hearing test; end and fee derive from the kind."""
    ends_at = format_ts(
        parse_ts(starts_at, "starts_at") + timedelta(minutes=appointment_minutes(kind))
    )
    row = store.add(
        "hearing_appointments",
        booth_id=booth_id,
        audiometer_id=audiometer_id,
        patient_name=patient_name,
        patient_email=patient_email,
        kind=kind,
        starts_at=starts_at,
        ends_at=ends_at,
        concession=1 if concession else 0,
        fee_cents=hearing_fee_cents(kind, concession),
    )
    row["booth_code"] = _booth(store, booth_id)["code"]
    return row


def cancel_hearing(store: Store, appointment_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    appointment = store.get_in(
        "hearing_appointments", appointment_id, ("booked",), "hearing appointment"
    )
    refund = hearing_refund_cents(
        int(appointment["paid_cents"]), str(appointment["starts_at"]), cancelled_at
    )
    row = store.transition(
        "hearing_appointments", appointment_id, "cancelled", {"refunded_cents": refund}
    )
    row["kept_cents"] = int(appointment["paid_cents"]) - refund
    return row


def check_in_hearing(store: Store, appointment_id: int, at: str, ambient_db_tenths: int) -> Record:
    """Check a patient in; the booth must be quiet enough to test."""
    appointment = store.get_in(
        "hearing_appointments", appointment_id, ("booked",), "hearing appointment"
    )
    booth = _booth(store, int(appointment["booth_id"]))
    if ambient_db_tenths > int(booth["max_ambient_db_tenths"]):
        raise ConflictError(
            f"booth ambient {ambient_db_tenths} tenths passes its limit "
            f"{booth['max_ambient_db_tenths']}"
        )
    if parse_ts(at, "at") > parse_ts(str(appointment["ends_at"])):
        raise ValidationError("check-in lands before the appointment ends")
    row = store.transition("hearing_appointments", appointment_id, "checked_in")
    row["ambient_db_tenths"] = ambient_db_tenths
    return row


def record_threshold(
    store: Store,
    appointment_id: int,
    ear: str,
    frequency_hz: int,
    threshold_db: int,
    masked: bool,
    tested_at: str,
) -> Record:
    """Record one threshold; ear and frequency stand once per test."""
    row = store.add(
        "hearing_thresholds",
        appointment_id=appointment_id,
        ear=ear,
        frequency_hz=frequency_hz,
        threshold_db=threshold_db,
        masked=1 if masked else 0,
        tested_at=tested_at,
    )
    row["grade_at_frequency"] = hearing_grade(threshold_db * 10)
    return row


def _ear_pta(store: Store, appointment_id: int, ear: str) -> int:
    rows = store.list(
        "hearing_thresholds",
        where={"appointment_id": appointment_id, "ear": ear, "status": "recorded"},
    )
    by_frequency = {int(row["frequency_hz"]): int(row["threshold_db"]) for row in rows}
    missing = [item for item in PTA_FREQUENCIES_HZ if item not in by_frequency]
    if missing:
        raise ConflictError(f"{ear} ear lacks thresholds at {missing} Hz")
    return pta_tenths([by_frequency[item] for item in PTA_FREQUENCIES_HZ])


def complete_hearing(store: Store, appointment_id: int, completed_at: str) -> Record:
    """Complete a test; averages, grades, and any referral together."""
    store.get_in("hearing_appointments", appointment_id, ("checked_in",), "hearing appointment")
    left = _ear_pta(store, appointment_id, "left")
    right = _ear_pta(store, appointment_id, "right")
    reason = referral_reason(left, right)
    with store.transaction():
        row = store.transition("hearing_appointments", appointment_id, "completed")
        row["referral_id"] = None
        if reason is not None:
            referral = store.add(
                "hearing_referrals",
                appointment_id=appointment_id,
                referred_at=completed_at,
                reason=reason,
                urgency="urgent" if reason == "severe_loss" else "routine",
            )
            row["referral_id"] = referral["id"]
    row["left_pta_db_tenths"] = left
    row["right_pta_db_tenths"] = right
    row["left_grade"] = hearing_grade(left)
    row["right_grade"] = hearing_grade(right)
    row["referral_reason"] = reason
    return row


def record_calibration(
    store: Store,
    audiometer_id: int,
    calibrated_at: str,
    technician_name: str,
    deviation_db_tenths: int,
) -> Record:
    """Calibrate an audiometer; drift sidelines it, a pass restores."""
    audiometer = _audiometer(store, audiometer_id)
    passed = abs(deviation_db_tenths) <= DEVIATION_LIMIT_DB_TENTHS
    with store.transaction():
        row = store.add(
            "hearing_calibrations",
            audiometer_id=audiometer_id,
            calibrated_at=calibrated_at,
            technician_name=technician_name,
            deviation_db_tenths=deviation_db_tenths,
            passed=1 if passed else 0,
        )
        if passed:
            store.patch("hearing_audiometers", audiometer_id, calibrated_at=calibrated_at)
            if audiometer["status"] == "maintenance":
                store.transition("hearing_audiometers", audiometer_id, "available")
        elif audiometer["status"] == "available":
            store.transition("hearing_audiometers", audiometer_id, "maintenance")
    row["due_at"] = calibration_due_at(calibrated_at) if passed else None
    return row


def calibrations_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Audiometers whose calibration lapses inside a stated horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for audiometer in store.list("hearing_audiometers", where={"status": "available"}):
        due = parse_ts(calibration_due_at(str(audiometer["calibrated_at"])))
        if at <= due <= horizon:
            audiometer["due_at"] = format_ts(due)
            audiometer["days_left"] = (due - at).days
            rows.append(audiometer)
    return sorted(rows, key=lambda row: str(row["due_at"]))


def audiometer_position(store: Store, audiometer_id: int) -> Record:
    """Appointments, calibrations, and referrals for one audiometer."""
    audiometer = _audiometer(store, audiometer_id)
    appointments = store.list("hearing_appointments", where={"audiometer_id": audiometer_id})
    appointment_ids = {int(row["id"]) for row in appointments}
    referrals = [
        row
        for row in store.list("hearing_referrals")
        if int(row["appointment_id"]) in appointment_ids
    ]
    return {
        "audiometer_id": audiometer_id,
        "code": audiometer["code"],
        "status": audiometer["status"],
        "calibrated_at": audiometer["calibrated_at"],
        "calibration_due_at": calibration_due_at(str(audiometer["calibrated_at"])),
        "appointments_by_status": store.group_counts(
            "hearing_appointments",
            "status",
            where={"audiometer_id": audiometer_id},
            choices=APPOINTMENT_STATUSES,
        ),
        "paid_cents": sum(int(row["paid_cents"]) for row in appointments),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in appointments),
        "calibration_failures": store.count(
            "hearing_calibrations",
            {"audiometer_id": audiometer_id, "status": "recorded", "passed": 0},
        ),
        "referrals_open": len([row for row in referrals if row["status"] == "open"]),
    }


def hearing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Appointments, thresholds, referrals, and money over a window."""
    window = store.window(start, end)
    appointments = window.rows("hearing_appointments", "starts_at")
    return {
        "appointments": len(appointments),
        "appointments_by_status": store.group_counts(
            "hearing_appointments", "status", choices=APPOINTMENT_STATUSES
        ),
        "paid_cents": sum(int(row["paid_cents"]) for row in appointments),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in appointments),
        "thresholds": window.count("hearing_thresholds", "tested_at", status="recorded"),
        "referrals": window.count("hearing_referrals", "referred_at"),
        "referrals_open": store.count("hearing_referrals", {"status": "open"}),
        "calibration_failures": window.count(
            "hearing_calibrations", "calibrated_at", status="recorded", passed=0
        ),
        "booths_in_service": store.count("hearing_booths", {"status": "in_service"}),
    }


def quote_hearing(kind: str, concession: bool) -> Record:
    """Minutes and fee for an appointment kind (viewer-safe)."""
    return {
        "kind": kind,
        "minutes": appointment_minutes(kind),
        "fee_cents": hearing_fee_cents(kind, concession),
        "frequencies_hz": list(FREQUENCIES_HZ),
        "pta_frequencies_hz": list(PTA_FREQUENCIES_HZ),
    }
