"""Vaccination: cold chain, slots, consent, stock, wastage."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import vaccination as vx
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _batch(store: Store, doses: int = 100, expires: str = "2027-06-01T09:00:00Z") -> Record:
    return store.create(
        "vaccine_batches",
        {
            "lot_code": "FLU-27",
            "kind": "influenza",
            "doses": doses,
            "received_at": "2027-01-02T09:00:00Z",
            "expires_at": expires,
            "cost_cents": 45_000,
        },
    )


def _session(store: Store, batch_id: int, stations: int = 2) -> Record:
    return store.create(
        "vaccination_sessions",
        {
            "batch_id": batch_id,
            "venue_label": "Function room",
            "starts_at": "2027-01-10T09:00:00Z",
            "ends_at": "2027-01-10T11:00:00Z",
            "stations": stations,
        },
    )


def _book(store: Store, session_id: int, email: str, slot: str) -> Record:
    return vx.book_appointment(store, session_id, "Patient Pat", email, slot, True)


def test_cold_chain_band_in_tenths() -> None:
    assert vx.cold_chain_passes(20) is True
    assert vx.cold_chain_passes(80) is True
    assert vx.cold_chain_passes(19) is False
    assert vx.cold_chain_passes(81) is False
    assert vx.tenths_from_celsius(Decimal("4.5")) == 45
    with pytest.raises(ValidationError, match="whole number"):
        vx.tenths_from_celsius(Decimal("4.55"))


def test_slots_and_observation_exact() -> None:
    assert vx.slots_in_session("2027-01-10T09:00:00Z", "2027-01-10T11:00:00Z", 2) == 24
    assert vx.slots_in_session("2027-01-10T09:00:00Z", "2027-01-10T09:35:00Z", 1) == 3
    assert vx.observation_until("2027-01-10T09:30:00Z") == "2027-01-10T09:45:00Z"
    assert vx.wastage_basis_points(5, 100) == 500
    quote = vx.quote_session("2027-01-10T09:00:00Z", "2027-01-10T11:00:00Z", 2)
    assert quote["slots"] == 24


def test_session_past_batch_expiry_refused(store: Store) -> None:
    batch = _batch(store, expires="2027-01-10T10:00:00Z")
    with pytest.raises(ValidationError, match="expires"):
        _session(store, int(batch["id"]))


def test_booking_needs_consent_and_slot_inside(store: Store) -> None:
    batch = _batch(store)
    session = _session(store, int(batch["id"]))
    with pytest.raises(ValidationError, match="recorded consent"):
        vx.book_appointment(
            store,
            int(session["id"]),
            "Patient Pat",
            "pat@example.org",
            "2027-01-10T09:00:00Z",
            False,
        )
    with pytest.raises(ValidationError, match="inside the session"):
        _book(store, int(session["id"]), "pat@example.org", "2027-01-10T12:00:00Z")


def test_slot_station_cap_and_duplicate_patient(store: Store) -> None:
    batch = _batch(store)
    session = _session(store, int(batch["id"]), stations=1)
    _book(store, int(session["id"]), "pat@example.org", "2027-01-10T09:00:00Z")
    with pytest.raises(ConflictError, match="every station is booked"):
        _book(store, int(session["id"]), "ola@example.org", "2027-01-10T09:00:00Z")
    with pytest.raises(ConflictError, match="already holds"):
        _book(store, int(session["id"]), "PAT@example.org", "2027-01-10T09:10:00Z")


def test_dose_moves_appointment_and_counts_stock(store: Store) -> None:
    batch = _batch(store, doses=2)
    session = _session(store, int(batch["id"]))
    first = _book(store, int(session["id"]), "pat@example.org", "2027-01-10T09:00:00Z")
    dose = vx.record_dose(store, int(first["id"]), "2027-01-10T09:05:00Z", "Nurse Nina")
    assert dose["observation_until"] == "2027-01-10T09:20:00Z"
    assert store.get("vaccination_appointments", int(first["id"]))["status"] == "vaccinated"
    position = vx.batch_position(store, int(batch["id"]))
    assert position["given"] == 1
    assert position["left"] == 1


def test_stock_cannot_be_overdrawn(store: Store) -> None:
    batch = _batch(store, doses=1)
    session = _session(store, int(batch["id"]))
    first = _book(store, int(session["id"]), "pat@example.org", "2027-01-10T09:00:00Z")
    second = _book(store, int(session["id"]), "ola@example.org", "2027-01-10T09:10:00Z")
    vx.record_dose(store, int(first["id"]), "2027-01-10T09:05:00Z", "Nurse Nina")
    with pytest.raises(ConflictError, match="already accounted for"):
        vx.record_dose(store, int(second["id"]), "2027-01-10T09:15:00Z", "Nurse Nina")


def test_fridge_failure_quarantines_batch(store: Store) -> None:
    batch = _batch(store)
    good = vx.record_fridge_check(
        store, int(batch["id"]), "2027-01-10T08:00:00Z", 45, "operator-one"
    )
    assert good["passed"] == 1
    warm = vx.record_fridge_check(
        store, int(batch["id"]), "2027-01-10T08:30:00Z", 95, "operator-one"
    )
    assert warm["passed"] == 0
    assert store.get("vaccine_batches", int(batch["id"]))["status"] == "quarantined"


def test_wastage_counts_against_stock(store: Store) -> None:
    batch = _batch(store, doses=10)
    store.create(
        "vaccination_wastage",
        {
            "batch_id": batch["id"],
            "wasted_at": "2027-01-10T12:00:00Z",
            "doses": 2,
            "reason": "dropped",
        },
    )
    position = vx.batch_position(store, int(batch["id"]))
    assert position["wasted"] == 2
    assert position["left"] == 8
    assert position["wastage_basis_points"] == 10_000
    assert position["wastage_over_cap"] is True
    with pytest.raises(ConflictError, match="never held"):
        store.create(
            "vaccination_wastage",
            {
                "batch_id": batch["id"],
                "wasted_at": "2027-01-10T12:30:00Z",
                "doses": 9,
                "reason": "other",
            },
        )


def test_expiring_batches_bounded_query(store: Store) -> None:
    _batch(store, expires="2027-01-20T09:00:00Z")
    rows = vx.expiring_batches(store, datetime(2027, 1, 10, tzinfo=UTC), 30)
    assert [row["lot_code"] for row in rows] == ["FLU-27"]
    assert rows[0]["days_left"] == 10


def test_summary_exact(store: Store) -> None:
    batch = _batch(store)
    session = _session(store, int(batch["id"]))
    appointment = _book(store, int(session["id"]), "pat@example.org", "2027-01-10T09:00:00Z")
    vx.record_dose(store, int(appointment["id"]), "2027-01-10T09:05:00Z", "Nurse Nina")
    summary = vx.vaccination_summary(store, JAN, MAR)
    assert summary["sessions"] == 1
    assert summary["doses_given"] == 1
    assert summary["appointments_by_status"]["vaccinated"] == 1
    assert summary["batch_cost_cents"] == 45_000


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "vaccination quote")
    require_permission(ctx_factory("operator").actor, "vaccination fridge-check")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "vaccination appointments")
    require_permission(ctx_factory("manager").actor, "vaccination summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = vx.catalogue(ctx_factory("viewer"), {})
    assert catalogue["slot_minutes"] == 10
    batch = vx.batch_add(
        manager,
        {
            "lot_code": "FLU-27",
            "kind": "influenza",
            "doses": "100",
            "received_at": "2027-01-02T09:00:00Z",
            "expires_at": "2027-06-01T09:00:00Z",
            "cost_cents": "45000",
        },
    )
    session = vx.session_add(
        manager,
        {
            "batch_id": str(batch["id"]),
            "venue_label": "Function room",
            "starts_at": "2027-01-10T09:00:00Z",
            "ends_at": "2027-01-10T11:00:00Z",
            "stations": "2",
        },
    )
    opened = vx.session_open(ctx_factory("operator"), {"id": str(session["id"])})
    assert opened["status"] == "open"
    appointment = vx.book(
        manager,
        {
            "session_id": str(session["id"]),
            "patient_name": "Patient Pat",
            "patient_email": "pat@example.org",
            "slot_at": "2027-01-10T09:00:00Z",
            "consent": "true",
        },
    )
    arrived = vx.arrive(ctx_factory("operator"), {"id": str(appointment["id"])})
    assert arrived["status"] == "arrived"
    check = vx.fridge_check(
        ctx_factory("operator"),
        {
            "batch_id": str(batch["id"]),
            "checked_at": "2027-01-10T08:00:00Z",
            "tenths_c": "45",
        },
    )
    assert check["passed"] == 1
    assert check["checker_name"] == "operator-one"


def test_quarantined_batch_cannot_host_session(store: Store) -> None:
    batch = _batch(store)
    vx.record_fridge_check(store, int(batch["id"]), "2027-01-05T08:00:00Z", 95, "operator-one")
    with pytest.raises(ConflictError, match="is quarantined"):
        _session(store, int(batch["id"]))


def test_dose_after_batch_expiry_refused(store: Store) -> None:
    batch = _batch(store, expires="2027-01-10T10:00:00Z")
    session = store.create(
        "vaccination_sessions",
        {
            "batch_id": batch["id"],
            "venue_label": "Function room",
            "starts_at": "2027-01-10T09:00:00Z",
            "ends_at": "2027-01-10T09:50:00Z",
            "stations": 1,
        },
    )
    appointment = _book(store, int(session["id"]), "pat@example.org", "2027-01-10T09:00:00Z")
    with pytest.raises(ValidationError, match="had expired"):
        vx.record_dose(store, int(appointment["id"]), "2027-01-10T10:05:00Z", "Nurse Nina")
    assert store.count("vaccination_doses") == 0
