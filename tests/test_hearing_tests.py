"""Hearing tests: pure-tone averages, grades, referrals, calibration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import hearing_tests as ht
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _booth(store: Store) -> Record:
    return store.create(
        "hearing_booths",
        {"code": "BTH-1", "room_label": "Quiet room", "max_ambient_db_tenths": 350},
    )


def _audiometer(store: Store, calibrated: str = "2027-01-01T09:00:00Z") -> Record:
    return store.create(
        "hearing_audiometers",
        {"code": "AUD-1", "model": "ToneBox 4", "calibrated_at": calibrated},
    )


def _book(
    store: Store, booth_id: int, audiometer_id: int, email: str = "pat@example.org"
) -> Record:
    return ht.book_hearing(
        store,
        booth_id,
        audiometer_id,
        "Patient Pat",
        email,
        "full",
        "2027-01-10T10:00:00Z",
        False,
    )


def _thresholds(store: Store, appointment_id: int, ear: str, values: list[int]) -> None:
    for frequency, threshold in zip(ht.PTA_FREQUENCIES_HZ, values, strict=True):
        ht.record_threshold(
            store, appointment_id, ear, frequency, threshold, False, "2027-01-10T10:20:00Z"
        )


def test_pta_grades_and_referral_rules() -> None:
    assert ht.pta_tenths([20, 25, 30, 35]) == 275
    assert ht.hearing_grade(150) == "normal"
    assert ht.hearing_grade(275) == "mild"
    assert ht.hearing_grade(450) == "moderate"
    assert ht.hearing_grade(750) == "profound"
    assert ht.referral_reason(200, 380) == "asymmetry"
    assert ht.referral_reason(520, 540) == "severe_loss"
    assert ht.referral_reason(200, 220) is None
    with pytest.raises(ValidationError, match="must not be empty"):
        ht.pta_tenths([])


def test_fee_minutes_and_refund_exact() -> None:
    assert ht.appointment_minutes("screening") == 30
    assert ht.hearing_fee_cents("full", False) == 6_000
    assert ht.hearing_fee_cents("full", True) == 3_000
    starts = "2027-01-10T10:00:00Z"
    assert ht.hearing_refund_cents(6_000, starts, "2027-01-06T10:00:00Z") == 6_000
    assert ht.hearing_refund_cents(6_000, starts, "2027-01-09T09:00:00Z") == 3_000
    quote = ht.quote_hearing("paediatric", True)
    assert quote["minutes"] == 45
    assert quote["fee_cents"] == 2_250


def test_booking_clashes_booth_and_audiometer(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store)
    booking = _book(store, int(booth["id"]), int(audiometer["id"]))
    assert booking["ends_at"] == "2027-01-10T11:00:00Z"
    assert booking["fee_cents"] == 6_000
    with pytest.raises(ConflictError, match="booth already hosts"):
        _book(store, int(booth["id"]), int(audiometer["id"]), email="ola@example.org")


def test_lapsed_calibration_refuses_booking(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store, calibrated="2025-06-01T09:00:00Z")
    with pytest.raises(ConflictError, match="calibration lapses"):
        _book(store, int(booth["id"]), int(audiometer["id"]))


def test_check_in_ambient_limit(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store)
    booking = _book(store, int(booth["id"]), int(audiometer["id"]))
    with pytest.raises(ConflictError, match="ambient"):
        ht.check_in_hearing(store, int(booking["id"]), "2027-01-10T10:00:00Z", 420)
    row = ht.check_in_hearing(store, int(booking["id"]), "2027-01-10T10:00:00Z", 300)
    assert row["status"] == "checked_in"


def test_complete_derives_grades_and_referral(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store)
    booking = _book(store, int(booth["id"]), int(audiometer["id"]))
    ht.check_in_hearing(store, int(booking["id"]), "2027-01-10T10:00:00Z", 300)
    _thresholds(store, int(booking["id"]), "left", [20, 25, 30, 35])
    with pytest.raises(ConflictError, match="right ear lacks"):
        ht.complete_hearing(store, int(booking["id"]), "2027-01-10T10:55:00Z")
    _thresholds(store, int(booking["id"]), "right", [45, 50, 55, 60])
    done = ht.complete_hearing(store, int(booking["id"]), "2027-01-10T10:55:00Z")
    assert done["left_pta_db_tenths"] == 275
    assert done["right_pta_db_tenths"] == 525
    assert done["left_grade"] == "mild"
    assert done["right_grade"] == "severe"
    assert done["referral_reason"] == "asymmetry"
    referral = store.get("hearing_referrals", int(done["referral_id"]))
    assert referral["status"] == "open"
    assert referral["urgency"] == "routine"


def test_threshold_stands_once_per_ear_frequency(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store)
    booking = _book(store, int(booth["id"]), int(audiometer["id"]))
    ht.check_in_hearing(store, int(booking["id"]), "2027-01-10T10:00:00Z", 300)
    ht.record_threshold(store, int(booking["id"]), "left", 500, 25, False, "2027-01-10T10:10:00Z")
    with pytest.raises(ConflictError, match="already has a threshold"):
        ht.record_threshold(
            store, int(booking["id"]), "left", 500, 30, False, "2027-01-10T10:12:00Z"
        )
    with pytest.raises(ValidationError, match="frequency_hz must be"):
        ht.record_threshold(
            store, int(booking["id"]), "left", 750, 30, False, "2027-01-10T10:12:00Z"
        )


def test_calibration_drift_sidelines_and_restores(store: Store) -> None:
    audiometer = _audiometer(store)
    failed = ht.record_calibration(
        store, int(audiometer["id"]), "2027-01-05T09:00:00Z", "operator-one", 90
    )
    assert failed["passed"] == 0
    assert store.get("hearing_audiometers", int(audiometer["id"]))["status"] == "maintenance"
    passed = ht.record_calibration(
        store, int(audiometer["id"]), "2027-01-06T09:00:00Z", "operator-one", 20
    )
    assert passed["due_at"] == "2028-01-06T09:00:00Z"
    assert store.get("hearing_audiometers", int(audiometer["id"]))["status"] == "available"
    due = ht.calibrations_due(store, datetime(2027, 12, 20, tzinfo=UTC), 30)
    assert [row["code"] for row in due] == ["AUD-1"]


def test_position_and_summary_exact(store: Store) -> None:
    booth = _booth(store)
    audiometer = _audiometer(store)
    _book(store, int(booth["id"]), int(audiometer["id"]))
    position = ht.audiometer_position(store, int(audiometer["id"]))
    assert position["calibration_due_at"] == "2028-01-01T09:00:00Z"
    assert position["appointments_by_status"]["booked"] == 1
    summary = ht.hearing_summary(store, JAN, FEB)
    assert summary["appointments"] == 1
    assert summary["booths_in_service"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "hearing quote")
    require_permission(ctx_factory("operator").actor, "hearing threshold-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "hearing thresholds")
    require_permission(ctx_factory("manager").actor, "hearing complete")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = ht.hearing_catalogue(ctx_factory("viewer"), {})
    assert catalogue["calibration_valid_days"] == 365
    booth = ht.hearing_booth_add(
        manager, {"code": "BTH-9", "room_label": "Annex", "max_ambient_db_tenths": "350"}
    )
    audiometer = ht.hearing_audiometer_add(
        manager, {"code": "AUD-9", "model": "ToneBox 4", "calibrated_at": "2027-01-01T09:00:00Z"}
    )
    booking = ht.hearing_book(
        manager,
        {
            "booth_id": str(booth["id"]),
            "audiometer_id": str(audiometer["id"]),
            "patient_name": "Patient Pat",
            "patient_email": "pat@example.org",
            "kind": "screening",
            "starts_at": "2027-01-10T10:00:00Z",
            "concession": "true",
        },
    )
    assert booking["fee_cents"] == 1_250
    assert booking["ends_at"] == "2027-01-10T10:30:00Z"
