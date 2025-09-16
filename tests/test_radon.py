"""Radon: long measurements, action bands, remediation, retests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import radon as rn
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
DEC = datetime(2027, 12, 1, tzinfo=UTC)


def _detector(store: Store, code: str = "RD-1", calibrated: str = "2027-01-01T09:00:00Z") -> Record:
    return store.create(
        "radon_detectors",
        {"code": code, "kind": "track_etch", "calibrated_at": calibrated},
    )


def _placement(
    store: Store,
    detector_id: int,
    room: str = "Plant room",
    placed: str = "2027-01-10T09:00:00Z",
    collected: str = "2027-04-15T09:00:00Z",
) -> Record:
    return store.create(
        "radon_placements",
        {
            "detector_id": detector_id,
            "room_label": room,
            "room_kind": "plant",
            "placed_at": placed,
            "collected_at": collected,
            "placed_by": "operator-one",
        },
    )


def test_bands_and_dose_share() -> None:
    assert rn.band_for(50) == "target"
    assert rn.band_for(100) == "watch"
    assert rn.band_for(299) == "watch"
    assert rn.band_for(300) == "act"
    assert rn.dose_basis_points(300, 40) == 10_000
    assert rn.dose_basis_points(150, 40) == 5_000
    assert rn.dose_basis_points(300, 20) == 5_000
    quote = rn.quote_exposure(450, 40)
    assert quote["band"] == "act"
    assert quote["dose_basis_points"] == 15_000


def test_bq_decimal_refuses_fractions() -> None:
    assert rn.bq_from_decimal(Decimal("300")) == 300
    with pytest.raises(ValidationError, match="whole number"):
        rn.bq_from_decimal(Decimal("300.5"))


def test_measurement_window_exact() -> None:
    assert rn.measurement_valid("2027-01-10T09:00:00Z", "2027-04-10T09:00:00Z") is True
    assert rn.measurement_valid("2027-01-10T09:00:00Z", "2027-04-09T09:00:00Z") is False
    assert rn.retest_due_at("2027-05-01T09:00:00Z") == "2027-07-30T09:00:00Z"


def test_short_measurement_refused(store: Store) -> None:
    detector = _detector(store)
    with pytest.raises(ValidationError, match="at least 90 days"):
        _placement(store, int(detector["id"]), collected="2027-02-10T09:00:00Z")


def test_lapsed_calibration_refused(store: Store) -> None:
    detector = _detector(store, calibrated="2025-01-01T09:00:00Z")
    with pytest.raises(ValidationError, match="calibration lapsed"):
        _placement(store, int(detector["id"]))


def test_reading_band_computed_and_stored(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]))
    reading = rn.record_reading(store, int(placement["id"]), "2027-04-20T09:00:00Z", 450, "Lab Ltd")
    assert reading["band"] == "act"
    assert reading["action_required"] == 1
    assert reading["room_label"] == "Plant room"
    with pytest.raises(ValidationError, match="band must be the computed 'act'"):
        store.create(
            "radon_readings",
            {
                "placement_id": placement["id"],
                "read_at": "2027-04-21T09:00:00Z",
                "becquerels": 450,
                "band": "target",
                "action_required": 0,
                "lab_name": "Lab Ltd",
            },
        )


def test_remediation_only_after_action_reading(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]))
    calm = rn.record_reading(store, int(placement["id"]), "2027-04-20T09:00:00Z", 80, "Lab Ltd")
    with pytest.raises(ConflictError, match="action level"):
        rn.record_remediation(
            store, int(calm["id"]), "sump", "2027-05-01T09:00:00Z", "Builder Bob", 250_000
        )
    hot = rn.record_reading(store, int(placement["id"]), "2027-04-22T09:00:00Z", 500, "Lab Ltd")
    work = rn.record_remediation(
        store, int(hot["id"]), "sump", "2027-05-01T09:00:00Z", "Builder Bob", 250_000
    )
    assert work["retest_due_at"] == "2027-07-30T09:00:00Z"
    with pytest.raises(ConflictError, match="already has remediation"):
        rn.record_remediation(
            store, int(hot["id"]), "fan", "2027-05-02T09:00:00Z", "Builder Bob", 90_000
        )


def test_action_rooms_latest_reading_wins(store: Store) -> None:
    detector = _detector(store)
    plant = _placement(store, int(detector["id"]))
    office_detector = _detector(store, code="RD-2")
    office = _placement(store, int(office_detector["id"]), room="Office")
    rn.record_reading(store, int(plant["id"]), "2027-04-20T09:00:00Z", 600, "Lab Ltd")
    rn.record_reading(store, int(office["id"]), "2027-04-20T09:00:00Z", 120, "Lab Ltd")
    rooms = rn.action_rooms(store)
    assert [row["room_label"] for row in rooms] == ["Plant room"]
    assert rooms[0]["becquerels"] == 600


def test_retest_due_list(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]))
    hot = rn.record_reading(store, int(placement["id"]), "2027-04-20T09:00:00Z", 500, "Lab Ltd")
    rn.record_remediation(
        store, int(hot["id"]), "ventilation", "2027-05-01T09:00:00Z", "Builder Bob", 180_000
    )
    due = rn.retest_due_list(store, datetime(2027, 8, 15, tzinfo=UTC))
    assert len(due) == 1
    assert due[0]["days_overdue"] == 15


def test_room_position_and_summary(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]))
    rn.record_reading(store, int(placement["id"]), "2027-04-20T09:00:00Z", 450, "Lab Ltd")
    position = rn.room_position(store, "plant room")
    assert position["placements"] == 1
    assert position["worst_becquerels"] == 450
    assert position["action_required"] is True
    summary = rn.radon_summary(store, JAN, DEC)
    assert summary["readings_by_band"]["act"] == 1
    assert summary["action_required"] == 1
    assert summary["detectors_in_service"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "radon quote")
    require_permission(ctx_factory("operator").actor, "radon place")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "radon readings")
    require_permission(ctx_factory("manager").actor, "radon summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = rn.catalogue(ctx_factory("viewer"), {})
    assert catalogue["action_level_bq"] == 300
    detector = rn.detector_add(
        manager,
        {"code": "RD-1", "kind": "electronic", "calibrated_at": "2027-01-01T09:00:00Z"},
    )
    placement = rn.place(
        ctx_factory("operator"),
        {
            "detector_id": str(detector["id"]),
            "room_label": "Plant room",
            "room_kind": "plant",
            "placed_at": "2027-01-10T09:00:00Z",
            "collected_at": "2027-04-15T09:00:00Z",
            "placed_by": "operator-one",
        },
    )
    reading = rn.read(
        ctx_factory("operator"),
        {
            "placement_id": str(placement["id"]),
            "read_at": "2027-04-20T09:00:00Z",
            "becquerels": "450",
            "lab_name": "Lab Ltd",
        },
    )
    assert reading["band"] == "act"
    work = rn.remediate(
        manager,
        {
            "reading_id": str(reading["id"]),
            "kind": "sump",
            "remediated_at": "2027-05-01T09:00:00Z",
            "contractor_name": "Builder Bob",
            "cost_cents": "250000",
        },
    )
    assert work["retest_due_at"] == "2027-07-30T09:00:00Z"
    detectors = rn.detectors(manager, {"kind": "electronic"})
    assert [row["code"] for row in detectors] == ["RD-1"]


def test_retired_detector_cannot_be_placed(store: Store) -> None:
    detector = _detector(store)
    store.transition("radon_detectors", int(detector["id"]), "out_of_service")
    store.transition("radon_detectors", int(detector["id"]), "retired")
    with pytest.raises(ConflictError, match="is retired"):
        _placement(store, int(detector["id"]))


def test_watch_band_room_needs_no_remediation(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]), room="Office")
    reading = rn.record_reading(store, int(placement["id"]), "2027-04-20T09:00:00Z", 180, "Lab Ltd")
    assert reading["band"] == "watch"
    assert reading["action_required"] == 0
    assert rn.action_rooms(store) == []
    position = rn.room_position(store, "Office")
    assert position["latest_band"] == "watch"
    assert position["action_required"] is False


def test_reading_before_collection_refused(store: Store) -> None:
    detector = _detector(store)
    placement = _placement(store, int(detector["id"]))
    with pytest.raises(ValidationError, match="cannot precede collection"):
        rn.record_reading(store, int(placement["id"]), "2027-04-01T09:00:00Z", 450, "Lab Ltd")
    assert store.count("radon_readings") == 0
