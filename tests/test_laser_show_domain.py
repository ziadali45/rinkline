"""Laser shows: exclusion bands, calibration, tickets, effects (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import laser_show as laser
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _projector(
    store: Store,
    label: str = "Beam-1",
    laser_class: str = "class_3b",
    power: int = 300,
    calibrated: str = "2027-01-20T09:00:00Z",
) -> Record:
    return store.create(
        "laser_projectors",
        {
            "label": label,
            "laser_class": laser_class,
            "power_milliwatts": power,
            "last_calibrated_at": calibrated,
        },
    )


def _show(store: Store, projector_id: int, capacity: int = 100) -> Record:
    return store.create(
        "laser_shows",
        {
            "projector_id": projector_id,
            "title": "Aurora over ice",
            "venue_label": "Main rink",
            "starts_at": "2027-02-20T19:00:00Z",
            "ends_at": "2027-02-20T19:45:00Z",
            "ticket_cents": 1_200,
            "capacity": capacity,
        },
    )


def _book(store: Store, show_id: int, seats: int = 4) -> Record:
    return laser.book_tickets(
        store, show_id, "Buyer Bea", "bea@example.org", seats, "2027-02-01T09:00:00Z"
    )


def test_exclusion_bands_step_with_power() -> None:
    assert laser.exclusion_metres(1) == 3
    assert laser.exclusion_metres(5) == 3
    assert laser.exclusion_metres(6) == 6
    assert laser.exclusion_metres(50) == 6
    assert laser.exclusion_metres(51) == 10
    assert laser.exclusion_metres(500) == 10
    assert laser.exclusion_metres(501) == 15
    assert laser.exclusion_metres(2_000) == 15
    assert laser.exclusion_metres(2_001) == 25
    with pytest.raises(ValidationError, match="must be positive"):
        laser.exclusion_metres(0)


def test_ticket_total_group_discount_basis_points() -> None:
    assert laser.ticket_total_cents(1_200, 4) == 4_800
    assert laser.ticket_total_cents(1_200, 9) == 10_800
    assert laser.ticket_total_cents(1_200, 10) == 10_200
    assert laser.ticket_total_cents(1_200, 20) == 20_400
    with pytest.raises(ValidationError, match="seats must be positive"):
        laser.ticket_total_cents(1_200, 0)


def test_refund_ladder_and_venue_cancellation() -> None:
    starts = "2027-02-20T19:00:00Z"
    assert laser.refund_cents(4_800, starts, "2027-02-13T19:00:00Z", False) == 4_800
    assert laser.refund_cents(4_800, starts, "2027-02-18T19:00:00Z", False) == 2_400
    assert laser.refund_cents(4_800, starts, "2027-02-19T19:00:00Z", False) == 0
    assert laser.refund_cents(4_800, starts, "2027-02-19T19:00:00Z", True) == 4_800


def test_calibration_valid_until_exact_days() -> None:
    assert laser.calibration_valid_until("2027-01-20T09:00:00Z") == "2027-04-20T09:00:00Z"


def test_quote_tickets_shape() -> None:
    quote = laser.quote_tickets(1_200, 10, 300)
    assert quote["total_cents"] == 10_200
    assert quote["group_discount_applies"] is True
    assert quote["exclusion_metres"] == 10


def test_projector_class_power_definitions(store: Store) -> None:
    with pytest.raises(ValidationError, match="class 4 projector is over 500"):
        _projector(store, laser_class="class_4", power=300)
    with pytest.raises(ValidationError, match="class 2 projector is at most 5"):
        _projector(store, laser_class="class_2", power=50)
    projector = _projector(store, laser_class="class_4", power=1_000)
    assert projector["status"] == "in_service"


def test_show_duration_bounds(store: Store) -> None:
    projector = _projector(store)
    with pytest.raises(ValidationError, match="10-180 minutes"):
        store.create(
            "laser_shows",
            {
                "projector_id": projector["id"],
                "title": "Blink",
                "venue_label": "Main rink",
                "starts_at": "2027-02-20T19:00:00Z",
                "ends_at": "2027-02-20T19:05:00Z",
                "ticket_cents": 1_200,
                "capacity": 100,
            },
        )


def test_projector_one_show_at_a_time(store: Store) -> None:
    projector = _projector(store)
    _show(store, int(projector["id"]))
    with pytest.raises(ConflictError, match="already plays show"):
        store.create(
            "laser_shows",
            {
                "projector_id": projector["id"],
                "title": "Second feature",
                "venue_label": "Main rink",
                "starts_at": "2027-02-20T19:30:00Z",
                "ends_at": "2027-02-20T20:15:00Z",
                "ticket_cents": 1_200,
                "capacity": 100,
            },
        )
    later = store.create(
        "laser_shows",
        {
            "projector_id": projector["id"],
            "title": "Late feature",
            "venue_label": "Main rink",
            "starts_at": "2027-02-20T20:00:00Z",
            "ends_at": "2027-02-20T20:45:00Z",
            "ticket_cents": 1_200,
            "capacity": 100,
        },
    )
    assert later["status"] == "scheduled"


def test_ticket_capacity_counted_live(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]), capacity=10)
    booking = _book(store, int(show["id"]), seats=8)
    assert booking["total_cents"] == 9_600
    assert booking["seats_left"] == 2
    with pytest.raises(ConflictError, match="capacity is 10"):
        _book(store, int(show["id"]), seats=3)
    last = _book(store, int(show["id"]), seats=2)
    assert last["seats_left"] == 0


def test_tickets_after_start_refused(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    with pytest.raises(ValidationError, match="after the show starts"):
        laser.book_tickets(
            store, int(show["id"]), "Buyer Bea", "bea@example.org", 2, "2027-02-20T19:05:00Z"
        )
