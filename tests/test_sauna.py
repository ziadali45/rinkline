"""Sauna: heat bands, exposure, private hire, faults, incidents."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import sauna as sn
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _cabin(store: Store, kind: str = "finnish", capacity: int = 6) -> Record:
    return store.create(
        "sauna_cabins",
        {
            "code": "SAU-1",
            "name": "Cedar cabin",
            "kind": kind,
            "capacity": capacity,
            "block_cents": 250,
        },
    )


def _book(
    store: Store,
    cabin_id: int,
    email: str = "guest@example.org",
    guests: int = 2,
    private: bool = False,
    starts: str = "2027-01-10T10:00:00Z",
    ends: str = "2027-01-10T11:00:00Z",
) -> Record:
    return sn.book_sauna(store, cabin_id, "Guest Gail", email, starts, ends, guests, private)


def test_heat_bands_per_kind() -> None:
    assert sn.reading_passes("finnish", 850, 1_000) is True
    assert sn.reading_passes("finnish", 850, 5_000) is False
    assert sn.reading_passes("steam", 450, 9_500) is True
    assert sn.reading_passes("infrared", 700, 3_000) is False
    assert sn.tenths_from_celsius(Decimal("85.5")) == 855
    with pytest.raises(ValidationError, match="whole number"):
        sn.tenths_from_celsius(Decimal("85.55"))


def test_exposure_fee_and_cooldown_exact() -> None:
    assert sn.max_exposure_minutes(980) == 10
    assert sn.max_exposure_minutes(800) == 20
    assert sn.max_exposure_minutes(500) == 45
    starts, ends = "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z"
    assert sn.sauna_blocks(starts, ends) == 4
    assert sn.sauna_fee_cents(250, starts, ends, 2, False) == 2_000
    assert sn.sauna_fee_cents(250, starts, ends, 2, True) == 3_000
    assert sn.cooldown_until(ends, 900) == "2027-01-10T11:18:00Z"
    assert sn.cleaning_ml(6, "finnish") == 150
    assert sn.cleaning_ml(6, "steam") == 300
    quote = sn.quote_sauna(250, starts, ends, 2, False, "finnish")
    assert quote["tenths_c_band"] == [700, 1_000]


def test_refund_ladder_steps() -> None:
    starts = "2027-01-10T10:00:00Z"
    assert sn.sauna_refund_cents(2_000, starts, "2027-01-07T10:00:00Z") == 2_000
    assert sn.sauna_refund_cents(2_000, starts, "2027-01-09T20:00:00Z") == 1_000
    assert sn.sauna_refund_cents(2_000, starts, "2027-01-10T08:00:00Z") == 0


def test_capacity_and_private_hire_exclusion(store: Store) -> None:
    cabin = _cabin(store, capacity=4)
    _book(store, int(cabin["id"]), guests=3)
    with pytest.raises(ConflictError, match="holds 4 guests"):
        _book(store, int(cabin["id"]), email="other@example.org", guests=2)
    with pytest.raises(ConflictError, match="to itself"):
        _book(store, int(cabin["id"]), email="solo@example.org", guests=1, private=True)


def test_check_in_demands_reading_and_cleaning(store: Store) -> None:
    cabin = _cabin(store)
    booking = _book(store, int(cabin["id"]))
    with pytest.raises(ConflictError, match="heat reading"):
        sn.check_in_sauna(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    sn.record_reading(store, int(cabin["id"]), "2027-01-10T09:40:00Z", 850, 1_000, "op-one")
    with pytest.raises(ConflictError, match="cleaning"):
        sn.check_in_sauna(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    clean = sn.record_cleaning(store, int(cabin["id"]), "2027-01-10T09:30:00Z", "op-one")
    assert clean["chemical_ml"] == 150
    row = sn.check_in_sauna(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    assert row["status"] == "checked_in"


def test_dangerous_heat_sidelines_cabin(store: Store) -> None:
    cabin = _cabin(store)
    row = sn.record_reading(store, int(cabin["id"]), "2027-01-10T09:00:00Z", 1_150, 900, "op")
    assert row["passed"] == 0
    assert row["cabin_sidelined"] is True
    assert store.get("sauna_cabins", int(cabin["id"]))["status"] == "out_of_service"
    with pytest.raises(ConflictError, match="out_of_service"):
        _book(store, int(cabin["id"]))


def test_severe_fault_sidelines_and_resolve_returns(store: Store) -> None:
    cabin = _cabin(store)
    fault = sn.report_fault(store, int(cabin["id"]), "2027-01-09T09:00:00Z", "heater", 5)
    assert fault["cabin_sidelined"] is True
    done = sn.resolve_fault(store, int(fault["id"]), 12_500)
    assert done["cabin_returned"] is True
    assert store.get("sauna_cabins", int(cabin["id"]))["status"] == "in_service"
    minor = sn.report_fault(store, int(cabin["id"]), "2027-01-09T10:00:00Z", "bench", 2)
    assert minor["cabin_sidelined"] is False
    overdue = sn.faults_overdue(store, datetime(2027, 1, 20, tzinfo=UTC), 7)
    assert [row["fault"] for row in overdue] == ["bench"]


def test_incident_ambulance_ends_session(store: Store) -> None:
    cabin = _cabin(store)
    booking = _book(store, int(cabin["id"]))
    sn.record_reading(store, int(cabin["id"]), "2027-01-10T09:40:00Z", 850, 1_000, "op")
    sn.record_cleaning(store, int(cabin["id"]), "2027-01-10T09:30:00Z", "op")
    sn.check_in_sauna(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    row = sn.record_incident(
        store, int(booking["id"]), "2027-01-10T10:25:00Z", "faint", 20, True, "op-one"
    )
    assert row["session_ended"] is True
    assert store.get("sauna_bookings", int(booking["id"]))["status"] == "completed"
    with pytest.raises(ValidationError, match="inside the booking"):
        sn.record_incident(
            store, int(booking["id"]), "2027-01-10T12:00:00Z", "slip", 5, False, "op"
        )


def test_cancel_position_and_summary(store: Store) -> None:
    cabin = _cabin(store)
    booking = _book(store, int(cabin["id"]))
    store.patch("sauna_bookings", int(booking["id"]), paid_cents=int(booking["fee_cents"]))
    row = sn.cancel_sauna_booking(store, int(booking["id"]), "2027-01-09T20:00:00Z")
    assert row["refunded_cents"] == 1_000
    assert row["kept_cents"] == 1_000
    position = sn.cabin_position(store, int(cabin["id"]))
    assert position["capacity"] == 6
    assert position["bookings_by_status"]["cancelled"] == 1
    summary = sn.sauna_summary(store, JAN, FEB)
    assert summary["bookings"] == 1
    assert summary["guests"] == 0
    assert summary["cabins_in_service"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "sauna quote")
    require_permission(ctx_factory("operator").actor, "sauna reading")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "sauna bookings")
    require_permission(ctx_factory("manager").actor, "sauna incidents")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = sn.sauna_catalogue(ctx_factory("viewer"), {})
    assert catalogue["block_minutes"] == 15
    cabin = sn.sauna_cabin_add(
        manager,
        {
            "code": "SAU-9",
            "name": "Infrared pod",
            "kind": "infrared",
            "capacity": "2",
            "block_cents": "300",
        },
    )
    booking = sn.sauna_book(
        manager,
        {
            "cabin_id": str(cabin["id"]),
            "guest_name": "Guest Gail",
            "guest_email": "gail@example.org",
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T10:45:00Z",
            "guests": "1",
            "private": "false",
        },
    )
    assert booking["fee_cents"] == 900
    reading = sn.sauna_reading(
        ctx_factory("operator"),
        {
            "cabin_id": str(cabin["id"]),
            "read_at": "2027-01-10T09:45:00Z",
            "tenths_c": "550",
            "humidity_basis_points": "3000",
        },
    )
    assert reading["passed"] == 1
    assert reading["reader_name"] == "operator-one"
