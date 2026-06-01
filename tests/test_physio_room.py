"""Physio room: booking minutes, consent, and registration.
Physio tests, split verbatim from the grouped ringette file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import physio_room
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def practitioner(ctx: Ctx, expires: str = "2027-12-31T00:00:00Z") -> Record:
    return physio_room.add_practitioner(
        ctx("manager"),
        {
            "name": "Pat Physio",
            "registration_number": "REG-77",
            "registration_expires_at": expires,
        },
    )


def book(store: Store, practitioner_id: int, starts: str, ends: str) -> Record:
    return physio_room.book_treatment(
        store, practitioner_id, "Sam Skater", "assessment", starts, ends, True, 4500
    )


def test_booking_minutes_and_equipment_due_are_exact() -> None:
    assert physio_room.booking_minutes("2027-01-10T10:00:00Z", "2027-01-10T10:45:00Z") == 45
    with pytest.raises(ValidationError, match="booking must run 15-90 minutes: 10"):
        physio_room.booking_minutes("2027-01-10T10:00:00Z", "2027-01-10T10:10:00Z")
    with pytest.raises(ValidationError, match="booking must run 15-90 minutes: 120"):
        physio_room.booking_minutes("2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z")
    assert physio_room.equipment_due("2027-01-01T09:00:00Z") == "2027-06-30T09:00:00Z"


def test_booking_overlap_consent_and_registration(ctx_factory: Ctx, store: Store) -> None:
    row = practitioner(ctx_factory)
    first = book(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T10:45:00Z")
    assert first["minutes"] == 45
    assert first["fee_cents"] == 4500
    assert first["clinical_notes_stored"] is False
    with pytest.raises(ConflictError, match="already booked then"):
        book(store, int(row["id"]), "2027-01-10T10:30:00Z", "2027-01-10T11:00:00Z")
    back_to_back = book(store, int(row["id"]), "2027-01-10T10:45:00Z", "2027-01-10T11:15:00Z")
    assert back_to_back["minutes"] == 30
    with pytest.raises(ValidationError, match="consent must be recorded"):
        physio_room.book_treatment(
            store,
            int(row["id"]),
            "Jo",
            "taping",
            "2027-01-11T10:00:00Z",
            "2027-01-11T10:30:00Z",
            False,
            2000,
        )


def test_expired_registration_and_failed_room_check_close_bookings(
    ctx_factory: Ctx, store: Store
) -> None:
    lapsed = practitioner(ctx_factory, expires="2027-01-01T00:00:00Z")
    with pytest.raises(ConflictError, match="registration for Pat Physio expired"):
        book(store, int(lapsed["id"]), "2027-01-10T10:00:00Z", "2027-01-10T10:30:00Z")
    store.update(
        "physio_practitioners",
        int(lapsed["id"]),
        {"registration_expires_at": "2028-01-01T00:00:00Z"},
    )
    failed = physio_room.room_check(
        ctx_factory("operator"),
        {
            "checked_at": "2027-01-12T08:00:00Z",
            "couch_paper_ok": "true",
            "sharps_bin_ok": "false",
            "handwash_ok": "true",
            "checker_name": "operator-one",
        },
    )
    assert failed["passed"] == 0
    assert failed["room_open"] is False
    with pytest.raises(ConflictError, match="failed its check today"):
        book(store, int(lapsed["id"]), "2027-01-12T10:00:00Z", "2027-01-12T10:30:00Z")
    passed = physio_room.record_room_check(
        store, "2027-01-12T09:00:00Z", True, True, True, "operator-one"
    )
    assert passed["passed"] == 1
    assert (
        book(store, int(lapsed["id"]), "2027-01-12T10:00:00Z", "2027-01-12T10:30:00Z")["status"]
        == "booked"
    )


def test_physio_equipment_service_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = practitioner(ctx_factory)
    booking = book(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T10:45:00Z")
    physio_room.complete_booking(
        ctx_factory("manager"), {"id": str(booking["id"]), "at": "2027-01-10T10:45:00Z"}
    )
    kit = physio_room.add_equipment(
        ctx_factory("manager"),
        {"code": "TENS-1", "kind": "tens", "last_serviced_at": "2026-06-01T09:00:00Z"},
    )
    due = physio_room.equipment_due_list(store, datetime(2027, 1, 10, tzinfo=UTC))
    assert due[0]["code"] == "TENS-1"
    assert due[0]["due_at"] == "2026-11-28T09:00:00Z"
    # Due 2026-11-28T09:00Z, read at 2027-01-10T00:00Z: 42 whole days.
    assert due[0]["days_overdue"] == 42
    serviced = physio_room.service(
        ctx_factory("operator"), {"id": str(kit["id"]), "serviced_at": "2027-01-11T09:00:00Z"}
    )
    assert serviced["next_due_at"] == "2027-07-10T09:00:00Z"
    report = physio_room.physio_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["bookings"] == 1
    assert report["completed"] == 1
    assert report["treatment_minutes"] == 45
    assert report["fees_cents"] == 4500
    assert report["by_kind"]["assessment"] == 1
    assert report["practitioners_active"] == 1
    for command in ("physio practitioners", "physio bookings", "physio summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "physio catalogue")
    require_permission(ctx_factory("operator").actor, "physio room-check")
