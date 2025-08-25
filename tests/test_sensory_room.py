"""Sensory room: changeover, flat fee, calm readings, cleaning."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import sensory_room as sensory
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _room(store: Store, label: str = "Calm room", capacity: int = 6) -> Record:
    return store.create(
        "sensory_rooms",
        {
            "label": label,
            "capacity": capacity,
            "max_decibels": 45,
            "max_lux": 150,
            "session_minutes": 45,
            "price_cents": 1_500,
        },
    )


def _book(
    store: Store,
    room_id: int,
    starts: str = "2027-02-10T10:00:00Z",
    party: int = 3,
) -> Record:
    return sensory.book_session(
        store,
        room_id,
        "Booker Beth",
        "beth@example.org",
        starts,
        party,
        "2027-02-01T09:00:00Z",
    )


def test_session_fee_flat_not_per_head() -> None:
    assert sensory.session_fee_cents(1_500, 1, 6) == 1_500
    assert sensory.session_fee_cents(1_500, 6, 6) == 1_500
    with pytest.raises(ValidationError, match="exceeds the room capacity"):
        sensory.session_fee_cents(1_500, 7, 6)
    with pytest.raises(ValidationError, match="party_size must be positive"):
        sensory.session_fee_cents(1_500, 0, 6)
    with pytest.raises(ValidationError, match="price_cents must be positive"):
        sensory.session_fee_cents(0, 2, 6)


def test_refund_ladder() -> None:
    starts = "2027-02-10T10:00:00Z"
    assert sensory.refund_cents(1_500, starts, "2027-02-09T10:00:00Z") == 1_500
    assert sensory.refund_cents(1_500, starts, "2027-02-10T06:00:00Z") == 750
    assert sensory.refund_cents(1_500, starts, "2027-02-10T07:00:00Z") == 0


def test_reading_passes_both_ceilings() -> None:
    assert sensory.reading_passes(45, 150, 45, 150) is True
    assert sensory.reading_passes(46, 100, 45, 150) is False
    assert sensory.reading_passes(40, 151, 45, 150) is False
    with pytest.raises(ValidationError, match="must not be negative"):
        sensory.reading_passes(-1, 100, 45, 150)


def test_cleaning_due_exact_week() -> None:
    assert sensory.cleaning_due_at("2027-02-01T09:00:00Z") == "2027-02-08T09:00:00Z"


def test_quote_session_headroom() -> None:
    quote = sensory.quote_session(1_500, 4, 6)
    assert quote["fee_cents"] == 1_500
    assert quote["places_left"] == 2
    assert quote["changeover_minutes"] == 15


def test_room_session_quarter_hours_only(store: Store) -> None:
    with pytest.raises(ValidationError, match="whole quarter hours"):
        store.create(
            "sensory_rooms",
            {
                "label": "Odd room",
                "capacity": 4,
                "max_decibels": 45,
                "max_lux": 150,
                "session_minutes": 40,
                "price_cents": 1_500,
            },
        )


def test_booking_end_derives_from_room(store: Store) -> None:
    room = _room(store)
    booking = _book(store, int(room["id"]))
    assert booking["ends_at"] == "2027-02-10T10:45:00Z"
    assert booking["fee_cents"] == 1_500
    assert booking["room_label"] == "Calm room"


def test_changeover_blocks_touching_sessions(store: Store) -> None:
    room = _room(store)
    _book(store, int(room["id"]))
    with pytest.raises(ConflictError, match="changeover"):
        _book(store, int(room["id"]), starts="2027-02-10T10:45:00Z")
    with pytest.raises(ConflictError, match="changeover"):
        _book(store, int(room["id"]), starts="2027-02-10T10:55:00Z")
    settled = _book(store, int(room["id"]), starts="2027-02-10T11:00:00Z")
    assert settled["status"] == "booked"


def test_party_over_capacity_refused(store: Store) -> None:
    room = _room(store, capacity=4)
    with pytest.raises(ValidationError, match="exceeds the room capacity 4"):
        _book(store, int(room["id"]), party=5)


def test_closed_room_refuses_bookings(store: Store) -> None:
    room = _room(store)
    store.transition("sensory_rooms", int(room["id"]), "closed")
    with pytest.raises(ConflictError, match="is closed"):
        _book(store, int(room["id"]))


def test_booking_after_start_refused(store: Store) -> None:
    room = _room(store)
    with pytest.raises(ValidationError, match="after the session starts"):
        sensory.book_session(
            store,
            int(room["id"]),
            "Booker Beth",
            "beth@example.org",
            "2027-02-10T10:00:00Z",
            2,
            "2027-02-10T10:05:00Z",
        )


def test_cancel_booking_refund_recorded(store: Store) -> None:
    room = _room(store)
    booking = _book(store, int(room["id"]))
    cancelled = sensory.cancel_booking(store, int(booking["id"]), "2027-02-10T05:00:00Z")
    assert cancelled["refunded_cents"] == 750
    assert cancelled["kept_cents"] == 750
    assert cancelled["status"] == "cancelled"


def test_cancelled_session_frees_the_changeover(store: Store) -> None:
    room = _room(store)
    booking = _book(store, int(room["id"]))
    sensory.cancel_booking(store, int(booking["id"]), "2027-02-01T10:00:00Z")
    rebooked = _book(store, int(room["id"]))
    assert rebooked["status"] == "booked"


def _equipment(store: Store, room_id: int, kind: str = "weighted_blanket") -> Record:
    return store.create(
        "sensory_equipment",
        {
            "room_id": room_id,
            "code": "BLANKET-1",
            "kind": kind,
            "last_cleaned_at": "2027-02-01T09:00:00Z",
        },
    )


def test_blanket_cleaning_method_enforced(store: Store) -> None:
    room = _room(store)
    blanket = _equipment(store, int(room["id"]))
    with pytest.raises(ValidationError, match="laundered or steamed"):
        sensory.record_cleaning(
            store, int(blanket["id"]), "2027-02-05T09:00:00Z", "wipe", "Cleaner Cleo"
        )
    cleaned = sensory.record_cleaning(
        store, int(blanket["id"]), "2027-02-05T09:00:00Z", "launder", "Cleaner Cleo"
    )
    assert cleaned["next_due_at"] == "2027-02-12T09:00:00Z"
    row = store.get("sensory_equipment", int(blanket["id"]))
    assert row["last_cleaned_at"] == "2027-02-05T09:00:00Z"


def test_cleaning_cannot_predate_last_clean(store: Store) -> None:
    room = _room(store)
    blanket = _equipment(store, int(room["id"]))
    with pytest.raises(ValidationError, match="predate the last recorded clean"):
        sensory.record_cleaning(
            store, int(blanket["id"]), "2027-01-20T09:00:00Z", "launder", "Cleaner Cleo"
        )


def test_cleaning_due_list_days_overdue(store: Store) -> None:
    room = _room(store)
    _equipment(store, int(room["id"]))
    assert sensory.cleaning_due_list(store, datetime(2027, 2, 8, 9, tzinfo=UTC)) == []
    rows = sensory.cleaning_due_list(store, datetime(2027, 2, 11, 9, tzinfo=UTC))
    assert len(rows) == 1
    assert rows[0]["code"] == "BLANKET-1"
    assert rows[0]["due_at"] == "2027-02-08T09:00:00Z"
    assert rows[0]["days_overdue"] == 3


def test_reading_verdict_computed_from_ceilings(store: Store) -> None:
    room = _room(store)
    calm = sensory.record_reading(store, int(room["id"]), "2027-02-10T10:10:00Z", 40, 120, "Rae")
    assert calm["passed"] == 1
    loud = sensory.record_reading(store, int(room["id"]), "2027-02-10T10:20:00Z", 60, 120, "Rae")
    assert loud["passed"] == 0
    with pytest.raises(ValidationError, match="passed must be the computed 0"):
        store.create(
            "sensory_readings",
            {
                "room_id": room["id"],
                "read_at": "2027-02-10T10:30:00Z",
                "decibels": 60,
                "lux": 120,
                "passed": 1,
                "reader_name": "Rae",
            },
        )


def test_room_position_and_summary(store: Store) -> None:
    room = _room(store)
    first = _book(store, int(room["id"]), party=3)
    second = _book(store, int(room["id"]), starts="2027-02-10T12:00:00Z", party=2)
    sensory.cancel_booking(store, int(second["id"]), "2027-02-01T10:00:00Z")
    blanket = _equipment(store, int(room["id"]))
    sensory.record_cleaning(store, int(blanket["id"]), "2027-02-05T09:00:00Z", "steam", "Cleo")
    sensory.record_reading(store, int(room["id"]), "2027-02-10T10:10:00Z", 60, 120, "Rae")
    assert first["status"] == "booked"
    position = sensory.room_position(store, int(room["id"]))
    assert position["bookings"] == 2
    assert position["visitors"] == 3
    assert position["fees_cents"] == 1_500
    assert position["refunded_cents"] == 1_500
    assert position["equipment_in_service"] == 1
    assert position["readings_failed"] == 1
    summary = sensory.sensory_summary(store, JAN, MAR)
    assert summary["bookings"] == 2
    assert summary["visitors"] == 3
    assert summary["readings_failed"] == 1
    assert summary["cleanings"] == 1


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    room = _room(store)
    booked = sensory.book(
        ctx_factory("manager"),
        {
            "room_id": str(room["id"]),
            "booker_name": "Booker Beth",
            "booker_email": "beth@example.org",
            "starts_at": "2027-02-10T10:00:00Z",
            "party_size": "3",
            "booked_at": "2027-02-01T09:00:00Z",
        },
    )
    checked = sensory.check_in(ctx_factory("operator"), {"id": str(booked["id"])})
    assert checked["status"] == "checked_in"
    catalogue = sensory.catalogue(ctx_factory("viewer"), {})
    assert catalogue["changeover_minutes"] == 15
    for command in ("sensory bookings", "sensory summary", "sensory cleaning-due"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("sensory catalogue", "sensory quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("sensory check-in", "sensory clean", "sensory reading"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_equipment_history_cleaning_record(store: Store) -> None:
    room = _room(store)
    blanket = _equipment(store, int(room["id"]))
    sensory.record_cleaning(store, int(blanket["id"]), "2027-02-05T09:00:00Z", "launder", "Cleo")
    sensory.record_cleaning(store, int(blanket["id"]), "2027-02-12T09:00:00Z", "steam", "Cleo")
    rows = sensory.equipment_history(store, int(blanket["id"]))
    assert [row["method"] for row in rows] == ["launder", "steam"]
    assert rows[1]["next_due_at"] == "2027-02-19T09:00:00Z"
    assert rows[0]["code"] == "BLANKET-1"
