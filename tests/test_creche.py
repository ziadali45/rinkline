"""Creche: age bands, capacity, ratios, fees, incidents."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import creche
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _room(store: Store, label: str = "Toddler room", capacity: int = 2) -> Record:
    return store.create(
        "creche_rooms",
        {
            "label": label,
            "capacity": capacity,
            "min_age_months": 12,
            "max_age_months": 48,
            "hourly_cents": 800,
        },
    )


def _child(
    store: Store,
    room_id: int,
    name: str = "Kid One",
    dob: str = "2024-06-15T00:00:00Z",
    registered: str = "2027-01-05T09:00:00Z",
) -> Record:
    return creche.register_child(
        store,
        room_id,
        name,
        "Guardian Gail",
        "gail@example.org",
        dob,
        registered,
        "",
    )


def _book(
    store: Store,
    child_id: int,
    starts: str = "2027-02-10T10:00:00Z",
    ends: str = "2027-02-10T11:30:00Z",
) -> Record:
    return creche.book_place(store, child_id, starts, ends, "2027-02-01T09:00:00Z")


def test_age_months_whole_calendar_months() -> None:
    assert creche.age_months("2024-06-15T00:00:00Z", "2027-01-05T09:00:00Z") == 30
    assert creche.age_months("2024-06-15T00:00:00Z", "2027-01-15T09:00:00Z") == 31
    assert creche.age_months("2024-06-15T00:00:00Z", "2024-06-15T00:00:00Z") == 0
    with pytest.raises(ValidationError, match="after the date"):
        creche.age_months("2027-06-15T00:00:00Z", "2027-01-05T09:00:00Z")


def test_staff_needed_tighter_ratio_wins() -> None:
    assert creche.staff_needed(0, 0) == 0
    assert creche.staff_needed(4, 0) == 1
    assert creche.staff_needed(5, 0) == 2
    assert creche.staff_needed(4, 4) == 2
    assert creche.staff_needed(3, 3) == 1
    assert creche.staff_needed(8, 3) == 2
    with pytest.raises(ValidationError, match="cannot exceed"):
        creche.staff_needed(2, 3)
    with pytest.raises(ValidationError, match="must not be negative"):
        creche.staff_needed(-1, 0)


def test_fee_half_hour_blocks_exact() -> None:
    assert creche.fee_cents(800, 30) == 400
    assert creche.fee_cents(800, 90) == 1_200
    assert creche.fee_cents(800, 100) == 1_600
    assert creche.fee_cents(800, 240) == 3_200
    with pytest.raises(ValidationError, match="positive even"):
        creche.fee_cents(801, 60)
    with pytest.raises(ValidationError, match="30-240"):
        creche.fee_cents(800, 20)
    with pytest.raises(ValidationError, match="30-240"):
        creche.fee_cents(800, 270)


def test_refund_ladder() -> None:
    starts = "2027-02-10T10:00:00Z"
    assert creche.refund_cents(1_200, starts, "2027-02-08T10:00:00Z") == 1_200
    assert creche.refund_cents(1_200, starts, "2027-02-09T10:00:00Z") == 600
    assert creche.refund_cents(1_200, starts, "2027-02-09T11:00:00Z") == 0
    with pytest.raises(ValidationError, match="must not be negative"):
        creche.refund_cents(-1, starts, "2027-02-01T10:00:00Z")


def test_quote_place_viewer_shape() -> None:
    quote = creche.quote_place(800, 90, 5)
    assert quote["fee_cents"] == 1_200
    assert quote["staff_needed"] == 2
    assert quote["minutes"] == 90


def test_room_age_band_must_be_ordered(store: Store) -> None:
    with pytest.raises(ValidationError, match="under max_age_months"):
        store.create(
            "creche_rooms",
            {
                "label": "Backwards",
                "capacity": 4,
                "min_age_months": 48,
                "max_age_months": 12,
                "hourly_cents": 800,
            },
        )


def test_child_age_band_checked_at_registration(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]))
    assert child["age_months"] == 30
    assert child["status"] == "registered"
    with pytest.raises(ValidationError, match="takes 12-48 months"):
        _child(store, int(room["id"]), name="Baby", dob="2026-06-15T00:00:00Z")
    with pytest.raises(ValidationError, match="takes 12-48 months"):
        _child(store, int(room["id"]), name="Older", dob="2022-06-15T00:00:00Z")


def test_closed_room_refuses_registration(store: Store) -> None:
    room = _room(store)
    store.transition("creche_rooms", int(room["id"]), "closed")
    with pytest.raises(ConflictError, match="is closed"):
        _child(store, int(room["id"]))


def test_booking_fee_and_places_left(store: Store) -> None:
    room = _room(store)
    first = _child(store, int(room["id"]))
    booking = _book(store, int(first["id"]))
    assert booking["fee_cents"] == 1_200
    assert booking["minutes"] == 90
    assert booking["places_left"] == 1
    assert booking["room_label"] == "Toddler room"


def test_booking_capacity_counts_overlaps(store: Store) -> None:
    room = _room(store, capacity=2)
    kids = [_child(store, int(room["id"]), name=f"Kid {n}") for n in range(3)]
    _book(store, int(kids[0]["id"]))
    _book(store, int(kids[1]["id"]), starts="2027-02-10T11:00:00Z", ends="2027-02-10T12:00:00Z")
    with pytest.raises(ConflictError, match="capacity is 2"):
        _book(store, int(kids[2]["id"]), starts="2027-02-10T11:15:00Z", ends="2027-02-10T12:15:00Z")
    later = _book(
        store, int(kids[2]["id"]), starts="2027-02-10T13:00:00Z", ends="2027-02-10T14:00:00Z"
    )
    assert later["places_left"] == 1


def test_booking_age_rechecked_at_start(store: Store) -> None:
    room = _room(store)
    child = _child(store, int(room["id"]), dob="2023-02-01T00:00:00Z")
    with pytest.raises(ValidationError, match="stops at 48 months"):
        creche.book_place(
            store,
            int(child["id"]),
            "2027-03-10T10:00:00Z",
            "2027-03-10T11:00:00Z",
            "2027-02-01T09:00:00Z",
        )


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
