"""Creche: age bands, capacity, ratios, fees, incidents (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import creche
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store
from test_creche_domain import _book, _child, _room

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_booking_after_start_refused(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    with pytest.raises(ValidationError, match="after it starts"):
        creche.book_place(
            store,
            int(child["id"]),
            "2027-02-10T10:00:00Z",
            "2027-02-10T11:00:00Z",
            "2027-02-10T10:30:00Z",
        )


def test_withdrawn_child_cannot_book(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    store.transition("creche_children", int(child["id"]), "withdrawn")
    with pytest.raises(ConflictError, match="is withdrawn"):
        _book(store, int(child["id"]))


def test_cancel_booking_refund_recorded(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    booking = _book(store, int(child["id"]))
    cancelled = creche.cancel_booking(store, int(booking["id"]), "2027-02-09T10:00:00Z")
    assert cancelled["status"] == "cancelled"
    assert cancelled["refunded_cents"] == 600
    assert cancelled["kept_cents"] == 600


def test_ratio_check_computed_verdict(store: Store) -> None:
    room = _room(store, capacity=12)
    passed = creche.record_ratio_check(
        store, int(room["id"]), "2027-02-10T10:15:00Z", "Checker Cleo", 8, 3, 2
    )
    assert passed["passed"] == 1
    assert passed["staff_needed"] == 2
    failed = creche.record_ratio_check(
        store, int(room["id"]), "2027-02-10T11:15:00Z", "Checker Cleo", 8, 3, 1
    )
    assert failed["passed"] == 0
    with pytest.raises(ValidationError, match="passed must be the computed"):
        store.create(
            "creche_ratio_checks",
            {
                "room_id": room["id"],
                "checked_at": "2027-02-10T12:15:00Z",
                "checker_name": "Checker Cleo",
                "children_present": 8,
                "under_two_present": 3,
                "staff_present": 1,
                "passed": 1,
            },
        )


def test_incident_closes_only_after_guardian_notified(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    incident = store.create(
        "creche_incidents",
        {
            "child_id": child["id"],
            "occurred_at": "2027-02-10T10:20:00Z",
            "kind": "bump",
            "description": "Tripped over a cushion.",
        },
    )
    with pytest.raises(ValidationError, match="guardian is notified"):
        store.transition("creche_incidents", int(incident["id"]), "closed")
    closed = creche.close_incident(store, int(incident["id"]), "2027-02-10T10:40:00Z")
    assert closed["status"] == "closed"
    assert closed["guardian_notified_at"] == "2027-02-10T10:40:00Z"


def test_incident_cannot_predate_registration(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    with pytest.raises(ValidationError, match="predate"):
        store.create(
            "creche_incidents",
            {
                "child_id": child["id"],
                "occurred_at": "2026-12-01T10:20:00Z",
                "kind": "illness",
                "description": "Sent home with a fever.",
            },
        )


def test_overdue_pickups_after_grace(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    booking = _book(store, int(child["id"]))
    store.transition("creche_bookings", int(booking["id"]), "checked_in")
    assert creche.overdue_pickups(store, datetime(2027, 2, 10, 11, 35, tzinfo=UTC)) == []
    rows = creche.overdue_pickups(store, datetime(2027, 2, 10, 12, 0, tzinfo=UTC))
    assert len(rows) == 1
    assert rows[0]["child_name"] == "Kid One"
    assert rows[0]["guardian_name"] == "Guardian Gail"
    assert rows[0]["minutes_late"] == 30
    store.transition("creche_bookings", int(booking["id"]), "completed")
    assert creche.overdue_pickups(store, datetime(2027, 2, 10, 12, 0, tzinfo=UTC)) == []


def test_room_position_and_summary(store: Store) -> None:
    room = _room(store, capacity=12)
    first = _child(store, int(room["id"]))
    second = _child(store, int(room["id"]), name="Kid Two")
    _book(store, int(first["id"]))
    cancelled = _book(store, int(second["id"]))
    creche.cancel_booking(store, int(cancelled["id"]), "2027-02-01T10:00:00Z")
    creche.record_ratio_check(store, int(room["id"]), "2027-02-10T10:15:00Z", "Cleo", 8, 3, 1)
    store.create(
        "creche_incidents",
        {
            "child_id": first["id"],
            "occurred_at": "2027-02-10T10:20:00Z",
            "kind": "allergy",
            "description": "Peanut dust on a shared toy.",
        },
    )
    position = creche.room_position(store, int(room["id"]))
    assert position["children_registered"] == 2
    assert position["bookings"] == 2
    assert position["fees_cents"] == 1_200
    assert position["refunded_cents"] == 1_200
    assert position["ratio_failures"] == 1
    assert position["incidents_open"] == 1
    summary = creche.creche_summary(store, JAN, MAR)
    assert summary["bookings"] == 2
    assert summary["bookings_by_status"]["booked"] == 1
    assert summary["bookings_by_status"]["cancelled"] == 1
    assert summary["child_minutes"] == 90
    assert summary["fees_cents"] == 1_200
    assert summary["incidents_by_kind"]["allergy"] == 1
    assert summary["ratio_failures"] == 1


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    booked = creche.book(
        ctx_factory("manager"),
        {
            "child_id": str(child["id"]),
            "starts_at": "2027-02-10T10:00:00Z",
            "ends_at": "2027-02-10T11:00:00Z",
            "booked_at": "2027-02-01T09:00:00Z",
        },
    )
    assert booked["fee_cents"] == 800
    checked = creche.check_in(ctx_factory("operator"), {"id": str(booked["id"])})
    assert checked["status"] == "checked_in"
    catalogue = creche.catalogue(ctx_factory("viewer"), {})
    assert catalogue["children_per_staff"] == 4
    for command in ("creche children", "creche bookings", "creche summary", "creche overdue"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("creche catalogue", "creche quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("creche check-in", "creche pickup", "creche ratio-check"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_guardian_history_lists_children_bookings(store: Store) -> None:
    room = _room(store, capacity=12)
    first = _child(store, int(room["id"]))
    second = _child(store, int(room["id"]), name="Kid Two")
    _book(store, int(first["id"]))
    _book(store, int(second["id"]), starts="2027-02-11T10:00:00Z", ends="2027-02-11T11:00:00Z")
    rows = creche.guardian_history(store, "GAIL@example.org")
    assert [row["child_name"] for row in rows] == ["Kid One", "Kid Two"]
    assert rows[0]["fee_cents"] == 1_200
    assert creche.guardian_history(store, "nobody@example.org") == []


def test_room_position_isolation_empty_room_and_guardian_miss(store: Store) -> None:
    empty = _room(store, label="Empty room", capacity=4)
    position = creche.room_position(store, int(empty["id"]))
    assert position == {
        "room_id": empty["id"],
        "label": "Empty room",
        "capacity": 4,
        "children_registered": 0,
        "bookings": 0,
        "fees_cents": 0,
        "refunded_cents": 0,
        "ratio_checks": 0,
        "ratio_failures": 0,
        "incidents_open": 0,
    }
    # Another room's child, booking, and incident must not leak
    # into the empty room's position or a stranger's history.
    busy = _room(store, label="Busy room", capacity=4)
    child = _child(store, int(busy["id"]))
    _book(store, int(child["id"]))
    store.create(
        "creche_incidents",
        {
            "child_id": child["id"],
            "occurred_at": "2027-02-10T10:20:00Z",
            "kind": "bump",
            "description": "Tripped over a cushion.",
        },
    )
    assert creche.room_position(store, int(empty["id"]))["bookings"] == 0
    assert creche.room_position(store, int(busy["id"]))["incidents_open"] == 1
    assert creche.guardian_history(store, "stranger@example.org") == []
    assert creche.overdue_pickups(store, datetime(2027, 2, 10, 12, 0, tzinfo=UTC)) == []
