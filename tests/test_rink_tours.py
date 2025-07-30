"""Rink tours: route caps, guide ratio, briefing, refund ladder.

The plant room takes twelve visitors aged twelve and over,
every one briefed; guides are computed at twelve visitors a
guide; refunds step down by notice and a rink cancellation
always refunds in full.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import rink_tours as tours
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _tour(
    store: Store,
    route: str = "plant_room",
    guide: str = "Guide Gail",
    guides: int = 1,
    starts: str = "2027-02-10T10:00:00Z",
    ends: str = "2027-02-10T11:15:00Z",
) -> Record:
    return store.create(
        "rink_tours",
        {
            "route": route,
            "guide_name": guide,
            "starts_at": starts,
            "ends_at": ends,
            "guides_assigned": guides,
        },
    )


def _book(store: Store, tour_id: int, adults: int = 4, children: int = 2, age: int = 14) -> Record:
    return tours.book_tour(
        store,
        tour_id,
        "Booker Beth",
        "beth@example.org",
        adults,
        children,
        age,
        "2027-02-01T09:00:00Z",
    )


def test_guide_ratio_and_route_terms() -> None:
    assert tours.guides_needed(12) == 1
    assert tours.guides_needed(13) == 2
    assert tours.route_terms("plant_room")[0] == 12
    assert tours.quote_tour("concourse", 10, 5)["guides_needed"] == 2
    with pytest.raises(ValidationError, match="unknown route"):
        tours.route_terms("roof")


def test_price_and_group_discount() -> None:
    assert tours.tour_price_cents("plant_room", 4, 2) == 9_200
    assert tours.tour_price_cents("concourse", 20, 0) == 16_200
    assert tours.tour_price_cents("concourse", 19, 0) == 17_100
    with pytest.raises(ValidationError, match="at least one visitor"):
        tours.tour_price_cents("concourse", 0, 0)


def test_refund_ladder_and_rink_cancellation() -> None:
    starts = "2027-02-10T10:00:00Z"
    assert tours.refund_cents(9_200, starts, "2027-02-03T10:00:00Z", False) == 9_200
    assert tours.refund_cents(9_200, starts, "2027-02-08T10:00:00Z", False) == 4_600
    assert tours.refund_cents(9_200, starts, "2027-02-09T10:00:00Z", False) == 0
    assert tours.refund_cents(9_200, starts, "2027-02-09T10:00:00Z", True) == 9_200


def test_tour_duration_must_match_route(store: Store) -> None:
    with pytest.raises(ValidationError, match="runs 75 minutes"):
        _tour(store, ends="2027-02-10T11:00:00Z")
    tour = _tour(store)
    assert tour["status"] == "scheduled"


def test_guide_cannot_lead_overlapping_tours(store: Store) -> None:
    _tour(store)
    with pytest.raises(ConflictError, match="already leads tour"):
        _tour(store, starts="2027-02-10T11:00:00Z", ends="2027-02-10T12:15:00Z")
    other = _tour(
        store, guide="Guide Glen", starts="2027-02-10T11:00:00Z", ends="2027-02-10T12:15:00Z"
    )
    assert other["guide_name"] == "Guide Glen"


def test_booking_cap_and_minimum_age(store: Store) -> None:
    tour = _tour(store)
    tid = int(tour["id"])
    booking = _book(store, tid, adults=8, children=4)
    assert booking["visitors_booked"] == 12
    assert booking["places_left"] == 0
    with pytest.raises(ConflictError, match="over the plant_room cap"):
        _book(store, tid, adults=1, children=0)
    second = _tour(
        store, guide="Guide Glen", starts="2027-02-11T10:00:00Z", ends="2027-02-11T11:15:00Z"
    )
    with pytest.raises(ValidationError, match="aged 12 and over"):
        _book(store, int(second["id"]), adults=2, children=1, age=9)


def test_plant_room_confirmation_needs_full_briefing(store: Store) -> None:
    tour = _tour(store)
    tid = int(tour["id"])
    _book(store, tid)
    with pytest.raises(ConflictError, match="every visitor briefed"):
        tours.confirm_tour(store, tid)
    store.create(
        "tour_briefings",
        {
            "tour_id": tid,
            "briefed_at": "2027-02-10T09:30:00Z",
            "briefer_name": "Guide Gail",
            "visitors_briefed": 6,
        },
    )
    confirmed = tours.confirm_tour(store, tid)
    assert confirmed["status"] == "confirmed"
    assert confirmed["visitors"] == 6
    assert confirmed["guides_needed"] == 1


def test_confirmation_needs_enough_guides(store: Store) -> None:
    tour = _tour(
        store,
        route="concourse",
        guides=1,
        starts="2027-02-10T10:00:00Z",
        ends="2027-02-10T10:45:00Z",
    )
    tid = int(tour["id"])
    _book(store, tid, adults=13, children=0, age=30)
    with pytest.raises(ConflictError, match="need 2 guides"):
        tours.confirm_tour(store, tid)


def test_booking_cancellation_refund_recorded(store: Store) -> None:
    tour = _tour(store)
    booking = _book(store, int(tour["id"]))
    cancelled = tours.cancel_booking(store, int(booking["id"]), "2027-02-08T10:00:00Z", False)
    assert cancelled["refunded_cents"] == 4_600
    assert cancelled["kept_cents"] == 4_600
    assert cancelled["status"] == "cancelled"


def test_rink_cancellation_refunds_every_booking(store: Store) -> None:
    tour = _tour(store)
    tid = int(tour["id"])
    first = _book(store, tid, adults=2, children=0)
    second = _book(store, tid, adults=1, children=1)
    with pytest.raises(ValidationError, match="recorded reason"):
        tours.cancel_tour(store, tid, "2027-02-09T09:00:00Z", "alarm")
    cancelled = tours.cancel_tour(
        store, tid, "2027-02-09T09:00:00Z", "ammonia alarm in the plant room"
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["refunded_cents"] == int(first["price_cents"]) + int(second["price_cents"])
    assert store.get("tour_bookings", int(first["id"]))["status"] == "cancelled"


def test_guide_hours_position_and_summary(store: Store) -> None:
    tour = _tour(store)
    tid = int(tour["id"])
    _book(store, tid)
    store.create(
        "tour_briefings",
        {
            "tour_id": tid,
            "briefed_at": "2027-02-10T09:30:00Z",
            "briefer_name": "Guide Gail",
            "visitors_briefed": 6,
        },
    )
    tours.confirm_tour(store, tid)
    hours = tours.record_guide_hours(store, tid, "Guide Gail", 75, 2_400)
    assert hours["pay_cents"] == 3_000
    position = tours.tour_position(store, tid)
    assert position["visitors"] == 6
    assert position["places_left"] == 6
    assert position["takings_cents"] == 9_200
    assert position["guide_pay_cents"] == 3_000
    summary = tours.tour_summary(store, JAN, MAR)
    assert summary["tours"] == 1
    assert summary["visitors"] == 6
    assert summary["takings_cents"] == 9_200


def test_tour_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "tours quote")
    require_permission(ctx_factory("operator").actor, "tours check-in")
    for command in ("tours tours", "tours book", "tours tour-cancel"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_guide_schedule_lists_only_that_guide(store: Store) -> None:
    tour = _tour(store)
    _book(store, int(tour["id"]))
    _tour(store, guide="Guide Glen", starts="2027-02-12T10:00:00Z", ends="2027-02-12T11:15:00Z")
    schedule = tours.guide_schedule(store, "guide gail", JAN, MAR)
    assert len(schedule) == 1
    assert schedule[0]["route"] == "plant_room"
    assert schedule[0]["visitors"] == 6
    assert schedule[0]["takings_cents"] == 9_200
    assert tours.guide_schedule(store, "Guide Nobody", JAN, MAR) == []


def test_route_position_takings_and_capacity(store: Store) -> None:
    tour = _tour(store)
    _book(store, int(tour["id"]))
    position = tours.route_position(store, "plant_room", JAN, MAR)
    assert position["tours"] == 1
    assert position["visitors"] == 6
    assert position["takings_cents"] == 9_200
    assert position["capacity_per_tour"] == 12
    with pytest.raises(ValidationError, match="unknown route"):
        tours.route_position(store, "roof", JAN, MAR)
