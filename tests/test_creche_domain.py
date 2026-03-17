"""Creche: age bands, capacity, ratios, fees, incidents (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import creche
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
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
