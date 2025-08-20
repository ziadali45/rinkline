"""Blood donation drives: slots, interval, deferrals, units."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import blood_donation as blood
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _drive(store: Store, beds: int = 2, target: int = 10) -> Record:
    return store.create(
        "blood_drives",
        {
            "venue_label": "Rink hall",
            "organiser_email": "organiser@example.org",
            "starts_at": "2027-02-10T09:00:00Z",
            "ends_at": "2027-02-10T12:00:00Z",
            "beds": beds,
            "target_units": target,
            "hire_cents": 30_000,
        },
    )


def _book(
    store: Store,
    drive_id: int,
    email: str = "donor@example.org",
    slot: str = "2027-02-10T09:00:00Z",
    group: str = "O+",
) -> Record:
    return blood.book_appointment(store, drive_id, "Donor Dee", email, slot, group)


def _donate(store: Store, appointment_id: int, at: str = "2027-02-10T09:20:00Z") -> Record:
    store.transition("donor_appointments", appointment_id, "arrived")
    return blood.record_donation(store, appointment_id, at, 450, 140)


def test_ml_from_litres_refuses_fractions() -> None:
    assert blood.ml_from_litres(Decimal("0.450")) == 450
    assert blood.ml_from_litres(Decimal("2")) == 2_000
    with pytest.raises(ValidationError, match="whole number of millilitres"):
        blood.ml_from_litres(Decimal("0.4505"))
    with pytest.raises(ValidationError, match="must be positive"):
        blood.ml_from_litres(Decimal("0"))


def test_slots_in_drive_arithmetic() -> None:
    assert blood.slots_in_drive("2027-02-10T09:00:00Z", "2027-02-10T12:00:00Z", 2) == 12
    assert blood.slots_in_drive("2027-02-10T09:00:00Z", "2027-02-10T10:00:00Z", 3) == 6
    with pytest.raises(ValidationError, match="whole 30-minute slots"):
        blood.slots_in_drive("2027-02-10T09:00:00Z", "2027-02-10T09:45:00Z", 2)
    with pytest.raises(ValidationError, match="beds must be positive"):
        blood.slots_in_drive("2027-02-10T09:00:00Z", "2027-02-10T10:00:00Z", 0)


def test_earliest_next_donation_exact_interval() -> None:
    assert blood.earliest_next_donation("2027-02-10T09:20:00Z") == "2027-05-05T09:20:00Z"


def test_target_basis_points_capped() -> None:
    assert blood.target_basis_points(0, 10) == 0
    assert blood.target_basis_points(3, 10) == 3_000
    assert blood.target_basis_points(12, 10) == 10_000
    with pytest.raises(ValidationError, match="target must be positive"):
        blood.target_basis_points(1, 0)


def test_quote_drive_places_and_hire() -> None:
    quote = blood.quote_drive("2027-02-10T09:00:00Z", "2027-02-10T12:00:00Z", 2, 30_000)
    assert quote["places"] == 12
    assert quote["hire_per_place_cents"] == 2_500


def test_drive_target_cannot_exceed_places(store: Store) -> None:
    with pytest.raises(ValidationError, match="exceeds the 12 donor places"):
        _drive(store, target=13)
    drive = _drive(store, target=12)
    assert drive["status"] == "scheduled"


def test_slot_beds_cap_counted_live(store: Store) -> None:
    drive = _drive(store, beds=2)
    first = _book(store, int(drive["id"]), email="one@example.org")
    assert first["beds_left_in_slot"] == 1
    _book(store, int(drive["id"]), email="two@example.org")
    with pytest.raises(ConflictError, match="fills all 2 beds"):
        _book(store, int(drive["id"]), email="three@example.org")
    later = _book(store, int(drive["id"]), email="three@example.org", slot="2027-02-10T09:30:00Z")
    assert later["beds_left_in_slot"] == 1


def test_slot_must_align_and_sit_inside_drive(store: Store) -> None:
    drive = _drive(store)
    with pytest.raises(ValidationError, match="every 30 minutes"):
        _book(store, int(drive["id"]), slot="2027-02-10T09:15:00Z")
    with pytest.raises(ValidationError, match="inside the drive window"):
        _book(store, int(drive["id"]), slot="2027-02-10T12:00:00Z")
    with pytest.raises(ValidationError, match="inside the drive window"):
        _book(store, int(drive["id"]), slot="2027-02-10T08:30:00Z")


def test_one_appointment_per_donor_per_drive(store: Store) -> None:
    drive = _drive(store)
    _book(store, int(drive["id"]))
    with pytest.raises(ConflictError, match="already has an appointment"):
        _book(store, int(drive["id"]), slot="2027-02-10T10:00:00Z")


def test_donation_records_unit_and_moves_appointment(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    unit = _donate(store, int(appointment["id"]))
    assert unit["volume_ml"] == 450
    assert unit["next_eligible_at"] == "2027-05-05T09:20:00Z"
    row = store.get("donor_appointments", int(appointment["id"]))
    assert row["status"] == "donated"
    with pytest.raises(ConflictError, match="already recorded a donation"):
        blood.record_donation(store, int(appointment["id"]), "2027-02-10T09:40:00Z", 450, 140)


def test_donation_needs_arrival_first(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    with pytest.raises(ConflictError, match="must arrive first"):
        blood.record_donation(store, int(appointment["id"]), "2027-02-10T09:20:00Z", 450, 140)


def test_haemoglobin_floor_and_volume_band(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    store.transition("donor_appointments", int(appointment["id"]), "arrived")
    with pytest.raises(ValidationError, match="under the 125 g/l floor"):
        blood.record_donation(store, int(appointment["id"]), "2027-02-10T09:20:00Z", 450, 120)
    with pytest.raises(ValidationError, match="405-495"):
        blood.record_donation(store, int(appointment["id"]), "2027-02-10T09:20:00Z", 300, 140)
    with pytest.raises(ValidationError, match="405-495"):
        blood.record_donation(store, int(appointment["id"]), "2027-02-10T09:20:00Z", 520, 140)


def test_interval_blocks_rebooking_too_soon(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    _donate(store, int(appointment["id"]))
    second = store.create(
        "blood_drives",
        {
            "venue_label": "Rink hall",
            "organiser_email": "organiser@example.org",
            "starts_at": "2027-04-10T09:00:00Z",
            "ends_at": "2027-04-10T12:00:00Z",
            "beds": 2,
            "target_units": 10,
            "hire_cents": 30_000,
        },
    )
    with pytest.raises(ConflictError, match="84 days must pass"):
        _book(store, int(second["id"]), slot="2027-04-10T09:00:00Z")
    other = _book(store, int(second["id"]), email="fresh@example.org", slot="2027-04-10T09:00:00Z")
    assert other["status"] == "booked"


def test_deferral_blocks_booking_until_it_lapses(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    store.transition("donor_appointments", int(appointment["id"]), "arrived")
    deferral = blood.defer_donor(
        store,
        int(appointment["id"]),
        "travel",
        "2027-06-01T09:00:00Z",
        "2027-02-10T09:30:00Z",
    )
    assert deferral["donor_email"] == "donor@example.org"
    assert store.get("donor_appointments", int(appointment["id"]))["status"] == "deferred"
    second = store.create(
        "blood_drives",
        {
            "venue_label": "Rink hall",
            "organiser_email": "organiser@example.org",
            "starts_at": "2027-05-10T09:00:00Z",
            "ends_at": "2027-05-10T12:00:00Z",
            "beds": 2,
            "target_units": 10,
            "hire_cents": 30_000,
        },
    )
    with pytest.raises(ConflictError, match="deferred for travel until"):
        _book(store, int(second["id"]), slot="2027-05-10T09:00:00Z")


def test_deferral_window_must_run_forward(store: Store) -> None:
    drive = _drive(store)
    appointment = _book(store, int(drive["id"]))
    store.transition("donor_appointments", int(appointment["id"]), "arrived")
    with pytest.raises(ValidationError, match="after the deferral is recorded"):
        blood.defer_donor(
            store,
            int(appointment["id"]),
            "illness",
            "2027-02-01T09:00:00Z",
            "2027-02-10T09:30:00Z",
        )


def test_closed_drive_refuses_bookings(store: Store) -> None:
    drive = _drive(store)
    store.transition("blood_drives", int(drive["id"]), "open")
    store.transition("blood_drives", int(drive["id"]), "closed")
    with pytest.raises(ConflictError, match="is closed"):
        _book(store, int(drive["id"]))


def test_drive_position_and_group_position(store: Store) -> None:
    drive = _drive(store, beds=4, target=10)
    first = _book(store, int(drive["id"]), email="one@example.org", group="O-")
    second = _book(store, int(drive["id"]), email="two@example.org", group="O-")
    third = _book(store, int(drive["id"]), email="three@example.org", group="A+")
    _donate(store, int(first["id"]))
    _donate(store, int(second["id"]), at="2027-02-10T09:25:00Z")
    store.transition("donor_appointments", int(third["id"]), "no_show")
    store.create(
        "blood_drive_costs",
        {
            "drive_id": drive["id"],
            "kind": "consumables",
            "amount_cents": 6_000,
            "incurred_at": "2027-02-10T13:00:00Z",
        },
    )
    position = blood.drive_position(store, int(drive["id"]))
    assert position["places"] == 24
    assert position["units"] == 2
    assert position["target_basis_points"] == 2_000
    assert position["volume_ml"] == 900
    assert position["total_cost_cents"] == 36_000
    assert position["cost_per_unit_cents"] == 18_000
    assert position["appointments_by_status"]["no_show"] == 1
    group = blood.group_position(store, "O-", JAN, MAR)
    assert group["appointments"] == 2
    assert group["donated"] == 2
    assert group["units"] == 2
    with pytest.raises(ValidationError, match="unknown blood group"):
        blood.group_position(store, "X+", JAN, MAR)


def test_blood_summary_window(store: Store) -> None:
    drive = _drive(store, beds=4)
    appointment = _book(store, int(drive["id"]))
    _donate(store, int(appointment["id"]))
    summary = blood.blood_summary(store, JAN, MAR)
    assert summary["drives"] == 1
    assert summary["units"] == 1
    assert summary["volume_ml"] == 450
    assert summary["hire_cents"] == 30_000
    assert summary["deferrals"] == 0


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    drive = _drive(store)
    opened = blood.open_drive(ctx_factory("operator"), {"id": str(drive["id"])})
    assert opened["status"] == "open"
    booked = blood.book(
        ctx_factory("manager"),
        {
            "drive_id": str(drive["id"]),
            "donor_name": "Donor Dee",
            "donor_email": "donor@example.org",
            "slot_at": "2027-02-10T09:00:00Z",
            "blood_group": "O+",
        },
    )
    arrived = blood.arrive(ctx_factory("operator"), {"id": str(booked["id"])})
    assert arrived["status"] == "arrived"
    catalogue = blood.catalogue(ctx_factory("viewer"), {})
    assert catalogue["slot_minutes"] == 30
    for command in ("blooddrive appointments", "blooddrive summary", "blooddrive defer"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("blooddrive catalogue", "blooddrive quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("blooddrive arrive", "blooddrive donate", "blooddrive drive-open"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_donor_history_units_and_deferrals(store: Store) -> None:
    drive = _drive(store, beds=4)
    appointment = _book(store, int(drive["id"]))
    _donate(store, int(appointment["id"]))
    rows = blood.donor_history(store, "DONOR@example.org")
    assert len(rows) == 1
    assert rows[0]["status"] == "donated"
    assert rows[0]["volume_ml"] == 450
    assert rows[0]["deferred_until"] is None
    assert blood.donor_history(store, "nobody@example.org") == []
