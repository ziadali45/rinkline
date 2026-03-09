"""Snowshoe services: capacity, conditions, completion, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import snowshoe_club as snowshoe
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T09:00:00Z"


def make_route(store: Store, grade: str = "moderate", max_party: int = 16) -> int:
    route = snowshoe.add_route(store, "SS-1", "Pine Loop", grade, 7_000, 350, max_party)
    return int(route["id"])


def make_outing(store: Store, route_id: int, places: int = 2) -> int:
    outing = snowshoe.plan_outing(store, route_id, "Rue Leader", START, places, 1, 150, 20)
    return int(outing["id"])


def test_route_derives_duration_and_leaders(store: Store) -> None:
    route = snowshoe.add_route(store, "SS-9", "Pine Loop", "moderate", 7_000, 350, 16)
    assert route["estimated_minutes"] == 155
    assert route["leaders_for_full_party"] == 2
    assert route["status"] == "open"


def test_thin_conditions_rest_the_route(store: Store) -> None:
    route_id = make_route(store)
    report = snowshoe.report_conditions(
        store, route_id, "2027-01-05T08:00:00Z", 100, "icy", "Rue Leader"
    )
    assert report["verdict"] == "thin"
    assert report["route_status"] == "resting"
    assert store.get("snowshoe_routes", route_id)["status"] == "resting"
    with pytest.raises(ConflictError, match="is resting"):
        make_outing(store, route_id)
    store.transition("snowshoe_routes", route_id, "open")
    deep = snowshoe.report_conditions(
        store, route_id, "2027-01-06T08:00:00Z", 200, "powder", "Rue Leader"
    )
    assert deep["verdict"] == "open"
    assert deep["route_status"] == "open"


def test_outing_refuses_wind_leaders_and_party_cap(store: Store) -> None:
    route_id = make_route(store, grade="steep", max_party=12)
    with pytest.raises(ConflictError, match="conditions are windy"):
        snowshoe.plan_outing(store, route_id, "Rue", START, 5, 1, 300, 40)
    with pytest.raises(ValidationError, match="need 3 leaders"):
        snowshoe.plan_outing(store, route_id, "Rue", START, 11, 2, 300, 10)
    with pytest.raises(ValidationError, match="at most 12"):
        snowshoe.plan_outing(store, route_id, "Rue", START, 13, 3, 300, 10)
    with pytest.raises(ConflictError, match="conditions are thin"):
        snowshoe.plan_outing(store, route_id, "Rue", START, 5, 1, 100, 10)


def test_booking_capacity_fees_and_refund(store: Store) -> None:
    route_id = make_route(store)
    outing_id = make_outing(store, route_id, places=2)
    first = snowshoe.book_place(store, outing_id, "Sam", "member", 28, "2027-01-02T09:00:00Z")
    assert first["fee_cents"] == 1_035
    assert first["deposit_cents"] == 1_000
    assert first["places_left"] == 1
    guest = snowshoe.book_place(store, outing_id, "Jo", "guest", 27, "2027-01-02T10:00:00Z")
    assert guest["fee_cents"] == 1_840
    assert guest["places_left"] == 0
    with pytest.raises(ConflictError, match="is full at 2 places"):
        snowshoe.book_place(store, outing_id, "Kit", "junior", 20, "2027-01-02T11:00:00Z")
    cancelled = snowshoe.cancel_booking(store, int(guest["id"]), "2027-01-06T09:00:00Z")
    assert cancelled["refund_cents"] == 1_840
    junior = snowshoe.book_place(store, outing_id, "Kit", "junior", 20, "2027-01-06T10:00:00Z")
    assert junior["fee_cents"] == 575
    with pytest.raises(ConflictError, match="is cancelled"):
        snowshoe.cancel_booking(store, int(guest["id"]), "2027-01-07T09:00:00Z")


def test_booking_refuses_unstocked_boot_and_late_booking(store: Store) -> None:
    route_id = make_route(store)
    outing_id = make_outing(store, route_id, places=4)
    with pytest.raises(ValidationError, match="no junior snowshoe fits"):
        snowshoe.book_place(store, outing_id, "Kit", "junior", 28, "2027-01-02T09:00:00Z")
    with pytest.raises(ValidationError, match="before the outing starts"):
        snowshoe.book_place(store, outing_id, "Sam", "member", 28, START)


def test_completion_needs_every_booking_resolved(store: Store) -> None:
    route_id = make_route(store)
    outing_id = make_outing(store, route_id, places=2)
    sam = snowshoe.book_place(store, outing_id, "Sam", "member", 28, "2027-01-02T09:00:00Z")
    kit = snowshoe.book_place(store, outing_id, "Kit", "junior", 20, "2027-01-02T10:00:00Z")
    with pytest.raises(ConflictError, match="2 unresolved bookings"):
        snowshoe.complete_outing(store, outing_id, "2027-01-10T13:00:00Z")
    with pytest.raises(ValidationError, match="before the outing starts"):
        snowshoe.complete_outing(store, outing_id, "2027-01-10T08:00:00Z")
    store.transition("snowshoe_bookings", int(sam["id"]), "checked_in")
    store.transition("snowshoe_bookings", int(kit["id"]), "no_show")
    done = snowshoe.complete_outing(store, outing_id, "2027-01-10T13:00:00Z")
    assert done["status"] == "completed"
    assert done["walked"] == 1
    assert done["no_shows"] == 1
    with pytest.raises(ConflictError, match="is completed"):
        snowshoe.complete_outing(store, outing_id, "2027-01-10T14:00:00Z")


def test_position_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    route_id = make_route(store)
    outing_id = make_outing(store, route_id, places=4)
    sam = snowshoe.book_place(store, outing_id, "Sam", "member", 28, "2027-01-02T09:00:00Z")
    snowshoe.book_place(store, outing_id, "Jo", "guest", 27, "2027-01-02T10:00:00Z")
    snowshoe.report_conditions(store, route_id, "2027-01-05T08:00:00Z", 200, "packed", "Rue")
    position = snowshoe.route_position(store, route_id)
    assert position["outings_planned"] == 1
    assert position["fees_cents"] == 1_035 + 1_840
    assert position["deposits_held_cents"] == 1_000 + 2_500
    assert position["latest_snow_depth_mm"] == 200
    assert position["latest_crust"] == "packed"
    store.transition("snowshoe_bookings", int(sam["id"]), "checked_in")
    summary = snowshoe.snowshoe_summary(store, JAN, FEB)
    assert summary["routes_by_grade"] == {"gentle": 0, "moderate": 1, "steep": 0}
    assert summary["outings"] == 1
    assert summary["bookings"] == 2
    assert summary["fees_cents"] == 2_875
    assert summary["conditions_by_crust"]["packed"] == 1
    empty = snowshoe.snowshoe_summary(store, FEB, datetime(2027, 3, 1, tzinfo=UTC))
    assert empty["outings"] == 0
    assert empty["fill_basis_points"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "snowshoe bookings")
    require_permission(ctx_factory("operator").actor, "snowshoe book")
    require_permission(ctx_factory("viewer").actor, "snowshoe quote")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "snowshoe book")


def test_cancel_outing_refunds_every_live_booking(store: Store) -> None:
    route_id = make_route(store)
    outing_id = make_outing(store, route_id, places=4)
    snowshoe.book_place(store, outing_id, "Sam", "member", 28, "2027-01-02T09:00:00Z")
    snowshoe.book_place(store, outing_id, "Jo", "guest", 27, "2027-01-02T10:00:00Z")
    gone = snowshoe.book_place(store, outing_id, "Kit", "junior", 20, "2027-01-02T11:00:00Z")
    snowshoe.cancel_booking(store, int(gone["id"]), "2027-01-03T09:00:00Z")
    cancelled = snowshoe.cancel_outing(store, outing_id, "2027-01-06T09:00:00Z")
    assert cancelled["status"] == "cancelled"
    assert cancelled["bookings_refunded"] == 2
    assert cancelled["refunds_cents"] == 1_035 + 1_840
    rows = store.list("snowshoe_bookings", where={"outing_id": outing_id})
    assert {row["status"] for row in rows} == {"cancelled"}
    with pytest.raises(ConflictError, match="is cancelled"):
        snowshoe.cancel_outing(store, outing_id, "2027-01-07T09:00:00Z")


def test_cli_surface(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = snowshoe.catalogue(ctx_factory("viewer"), {})
    assert "steep" in catalogue["grades"]
    quote = snowshoe.quote(
        ctx_factory("viewer"),
        {"grade": "moderate", "members": "2", "guests": "1", "juniors": "0"},
    )
    assert quote["fee_cents"] == 2 * 1_035 + 1_840
    route = snowshoe.route_add(
        manager,
        {
            "code": "SS-7",
            "name": "CLI Loop",
            "grade": "gentle",
            "distance_m": "4000",
            "ascent_m": "100",
            "max_party": "10",
        },
    )
    outing = snowshoe.outing_plan(
        operator,
        {
            "route_id": str(route["id"]),
            "leader_name": "Rue Leader",
            "starts_at": START,
            "places": "4",
            "leaders": "1",
            "snow_depth_mm": "150",
            "wind_kmh": "10",
        },
    )
    booking = snowshoe.book(
        operator,
        {
            "outing_id": str(outing["id"]),
            "member_name": "Sam",
            "member_kind": "member",
            "boot_cm": "28",
            "booked_at": "2027-01-02T09:00:00Z",
        },
    )
    assert booking["fee_cents"] == 900
    routes = snowshoe.list_routes(manager, {"grade": "gentle"})
    assert [row["code"] for row in routes] == ["SS-7"]
    summary = snowshoe.summary(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["outings"] == 1


def test_cli_route_lifecycle_and_outing_cancel(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    route = snowshoe.route_add(
        manager,
        {
            "code": "SS-8",
            "name": "Lifecycle Loop",
            "grade": "moderate",
            "distance_m": "7000",
            "ascent_m": "350",
            "max_party": "16",
        },
    )
    route_id = str(route["id"])
    assert snowshoe.route_rest(manager, {"id": route_id})["status"] == "resting"
    assert snowshoe.route_reopen(manager, {"id": route_id})["status"] == "open"
    outing = snowshoe.outing_plan(
        operator,
        {
            "route_id": route_id,
            "leader_name": "Rue Leader",
            "starts_at": START,
            "places": "4",
            "leaders": "1",
            "snow_depth_mm": "150",
            "wind_kmh": "20",
        },
    )
    booking = snowshoe.book(
        operator,
        {
            "outing_id": str(outing["id"]),
            "member_name": "Sam",
            "member_kind": "member",
            "boot_cm": "28",
            "booked_at": "2027-01-02T09:00:00Z",
        },
    )
    checked = snowshoe.booking_checkin(operator, {"id": str(booking["id"])})
    assert checked["status"] == "checked_in"
    position = snowshoe.position(manager, {"id": route_id})
    assert position["outings_planned"] == 1
    assert snowshoe.route_close(manager, {"id": route_id})["status"] == "closed"
    outings = snowshoe.list_outings(manager, {"route_id": route_id})
    assert [row["id"] for row in outings] == [outing["id"]]
    bookings = snowshoe.list_bookings(manager, {"outing_id": str(outing["id"])})
    assert [row["member_name"] for row in bookings] == ["Sam"]


def test_second_route_outing_isolation(store: Store) -> None:
    first_route = make_route(store)
    second = snowshoe.add_route(store, "SS-2", "Birch Loop", "gentle", 4_000, 100, 10)
    second_route = int(second["id"])
    first_outing = make_outing(store, first_route, places=2)
    second_outing = snowshoe.plan_outing(store, second_route, "Jo Leader", START, 2, 1, 100, 10)
    snowshoe.book_place(store, first_outing, "Sam", "member", 28, "2027-01-02T09:00:00Z")
    position = snowshoe.route_position(store, second_route)
    assert position["outings_planned"] == 1
    assert position["fees_cents"] == 0
    assert position["latest_snow_depth_mm"] is None
    assert position["latest_crust"] is None
    booking = snowshoe.book_place(
        store,
        int(second_outing["id"]),
        "Kim",
        "guest",
        27,
        "2027-01-02T10:00:00Z",
    )
    assert booking["fee_cents"] == 1_600
    assert booking["places_left"] == 1


def test_conditions_on_closed_route_refused(store: Store) -> None:
    route_id = make_route(store)
    store.transition("snowshoe_routes", route_id, "closed")
    with pytest.raises(ConflictError, match="closed for the season"):
        snowshoe.report_conditions(store, route_id, "2027-01-05T08:00:00Z", 200, "powder", "Rue")
    with pytest.raises(ConflictError, match="is closed"):
        make_outing(store, route_id)
