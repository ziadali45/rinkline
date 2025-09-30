"""Climbing wall: grades, capacity, belay checks, harness hire, falls."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import climbing_wall as cw
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _wall(store: Store, kind: str = "top_rope", lanes: int = 4) -> Record:
    return store.create(
        "climbing_walls",
        {
            "code": "WALL-A",
            "name": "North wall",
            "kind": kind,
            "height_cm": 1_200,
            "lanes": lanes,
            "block_cents": 400,
        },
    )


def _route(store: Store, wall_id: int, name: str = "Crimson Arete") -> Record:
    return store.create(
        "climbing_routes",
        {
            "wall_id": wall_id,
            "name": name,
            "grade": "6b",
            "setter_name": "Setter Sam",
            "set_at": "2027-01-02T09:00:00Z",
            "retires_at": cw.route_retires_at("2027-01-02T09:00:00Z"),
            "holds": 40,
        },
    )


def _book(
    store: Store,
    wall_id: int,
    email: str = "climber@example.org",
    party: int = 2,
    starts: str = "2027-01-10T10:00:00Z",
    ends: str = "2027-01-10T11:00:00Z",
) -> Record:
    return cw.book_climbing(store, wall_id, "Climber Cara", email, starts, ends, party, False)


def test_grade_ladder_and_ascent_points() -> None:
    assert cw.grade_rank("4") == 0
    assert cw.grade_rank("8a") == 11
    with pytest.raises(ValidationError, match="grade must be"):
        cw.grade_rank("9c")
    assert cw.ascent_points("6b", True, 1) == 225
    assert cw.ascent_points("6b", False, 3) == 155
    assert cw.ascent_points("4", False, 20) == 5
    with pytest.raises(ValidationError, match="attempts"):
        cw.ascent_points("6b", True, 0)


def test_fee_blocks_peak_and_capacity() -> None:
    starts, ends = "2027-01-10T10:00:00Z", "2027-01-10T11:10:00Z"
    assert cw.climb_blocks(starts, ends) == 3
    assert cw.climbing_fee_cents(400, starts, ends, 2, False) == 2_400
    assert cw.climbing_fee_cents(400, starts, ends, 2, True) == 3_000
    assert cw.wall_capacity("boulder", 4) == 12
    assert cw.wall_capacity("top_rope", 4) == 8
    assert cw.wall_capacity("auto_belay", 4) == 4
    quote = cw.quote_climbing(400, starts, ends, 2, True, "lead", 4)
    assert quote["fee_cents"] == 3_000
    assert quote["party_fits"] is True
    with pytest.raises(ValidationError, match="at most 480"):
        cw.climb_blocks(starts, "2027-01-10T19:00:00Z")


def test_refund_ladder_and_fall_factor() -> None:
    starts = "2027-01-10T10:00:00Z"
    assert cw.climbing_refund_cents(2_000, starts, "2027-01-06T10:00:00Z") == 2_000
    assert cw.climbing_refund_cents(2_000, starts, "2027-01-09T09:00:00Z") == 1_500
    assert cw.climbing_refund_cents(2_000, starts, "2027-01-10T05:00:00Z") == 1_000
    assert cw.climbing_refund_cents(2_000, starts, "2027-01-10T09:00:00Z") == 0
    assert cw.fall_factor_basis_points(200, 800) == 2_500
    with pytest.raises(ValidationError, match="twice the rope"):
        cw.fall_factor_basis_points(2_000, 800)
    assert cw.grams_from_kg(Decimal("0.45")) == 450
    with pytest.raises(ValidationError, match="whole number"):
        cw.grams_from_kg(Decimal("0.4505"))


def test_route_retirement_and_name_stand_once(store: Store) -> None:
    wall = _wall(store)
    route = _route(store, int(wall["id"]))
    assert route["retires_at"] == "2027-04-02T09:00:00Z"
    with pytest.raises(ConflictError, match="already stands"):
        _route(store, int(wall["id"]), name="crimson arete")
    with pytest.raises(ValidationError, match="computed"):
        store.create(
            "climbing_routes",
            {
                "wall_id": wall["id"],
                "name": "Blue Slab",
                "grade": "5",
                "setter_name": "Setter Sam",
                "set_at": "2027-01-02T09:00:00Z",
                "retires_at": "2027-02-02T09:00:00Z",
                "holds": 40,
            },
        )


def test_booking_capacity_and_duplicate_climber(store: Store) -> None:
    wall = _wall(store, lanes=2)
    _book(store, int(wall["id"]), party=3)
    with pytest.raises(ConflictError, match="holds 4 climbers"):
        _book(store, int(wall["id"]), email="other@example.org", party=2)
    with pytest.raises(ConflictError, match="already climbs"):
        _book(
            store,
            int(wall["id"]),
            party=1,
            starts="2027-01-10T10:30:00Z",
            ends="2027-01-10T11:30:00Z",
        )


def test_check_in_demands_fresh_belay_check(store: Store) -> None:
    wall = _wall(store)
    booking = _book(store, int(wall["id"]))
    with pytest.raises(ConflictError, match="belay check"):
        cw.check_in_climber(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    failed = cw.record_belay_check(
        store,
        int(booking["id"]),
        "2027-01-10T09:40:00Z",
        "operator-one",
        "figure_eight",
        True,
        False,
    )
    assert failed["passed"] == 0
    cw.record_belay_check(
        store,
        int(booking["id"]),
        "2027-01-10T09:50:00Z",
        "operator-one",
        "figure_eight",
        True,
        True,
    )
    row = cw.check_in_climber(store, int(booking["id"]), "2027-01-10T10:00:00Z")
    assert row["status"] == "checked_in"


def test_boulder_check_in_needs_no_belay(store: Store) -> None:
    wall = _wall(store, kind="boulder")
    booking = _book(store, int(wall["id"]))
    row = cw.check_in_climber(store, int(booking["id"]), "2027-01-10T10:05:00Z")
    assert row["wall_kind"] == "boulder"


def test_harness_hire_return_and_damage(store: Store) -> None:
    wall = _wall(store)
    booking = _book(store, int(wall["id"]))
    harness = store.create(
        "climbing_harnesses",
        {"code": "H-01", "size": "m", "weight_grams": 450, "inspected_at": "2027-01-01T09:00:00Z"},
    )
    hire = cw.hire_harness(store, int(harness["id"]), int(booking["id"]), "2027-01-10T09:55:00Z")
    assert hire["fee_cents"] == 400
    assert hire["deposit_cents"] == 3_000
    assert store.get("climbing_harnesses", int(harness["id"]))["status"] == "hired"
    back = cw.return_harness(store, int(hire["id"]), "2027-01-10T11:05:00Z", True)
    assert back["deposit_back_cents"] == 0
    assert store.get("climbing_harnesses", int(harness["id"]))["status"] == "maintenance"


def test_lapsed_harness_inspection_refuses_hire(store: Store) -> None:
    wall = _wall(store)
    booking = _book(store, int(wall["id"]))
    harness = store.create(
        "climbing_harnesses",
        {"code": "H-02", "size": "s", "weight_grams": 380, "inspected_at": "2026-01-01T09:00:00Z"},
    )
    with pytest.raises(ConflictError, match="inspection has lapsed"):
        cw.hire_harness(store, int(harness["id"]), int(booking["id"]), "2027-01-10T09:55:00Z")


def test_ascent_points_and_fall_closes_route(store: Store) -> None:
    wall = _wall(store)
    route = _route(store, int(wall["id"]))
    booking = _book(store, int(wall["id"]))
    ascent = cw.record_ascent(
        store, int(booking["id"]), int(route["id"]), "2027-01-10T10:20:00Z", True, 2
    )
    assert ascent["points"] == 215
    fall = cw.record_fall(
        store,
        int(booking["id"]),
        int(route["id"]),
        "2027-01-10T10:40:00Z",
        350,
        900,
        False,
        "operator-one",
    )
    assert fall["route_closed"] is True
    assert fall["fall_factor_basis_points"] == 3_888
    assert store.get("climbing_routes", int(route["id"]))["status"] == "closed"


def test_cancel_refund_and_routes_due(store: Store) -> None:
    wall = _wall(store)
    _route(store, int(wall["id"]))
    booking = _book(store, int(wall["id"]))
    store.patch("climbing_bookings", int(booking["id"]), paid_cents=int(booking["fee_cents"]))
    row = cw.cancel_climbing_booking(store, int(booking["id"]), "2027-01-09T09:00:00Z")
    assert row["refunded_cents"] == 1_200
    assert row["kept_cents"] == 400
    due = cw.routes_due(store, datetime(2027, 3, 20, tzinfo=UTC), 30)
    assert [item["name"] for item in due] == ["Crimson Arete"]
    assert due[0]["days_left"] == 13


def test_position_and_summary_exact(store: Store) -> None:
    wall = _wall(store)
    route = _route(store, int(wall["id"]))
    booking = _book(store, int(wall["id"]))
    cw.record_ascent(store, int(booking["id"]), int(route["id"]), "2027-01-10T10:20:00Z", True, 1)
    position = cw.wall_position(store, int(wall["id"]))
    assert position["capacity"] == 8
    assert position["ascent_points"] == 225
    assert position["tops"] == 1
    summary = cw.climbing_summary(store, JAN, MAR)
    assert summary["bookings"] == 1
    assert summary["climbers"] == 2
    assert summary["fees_cents"] == 1_600
    assert summary["routes_open"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "climbing quote")
    require_permission(ctx_factory("operator").actor, "climbing belay-check")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "climbing bookings")
    require_permission(ctx_factory("manager").actor, "climbing summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = cw.climbing_catalogue(ctx_factory("viewer"), {})
    assert catalogue["block_minutes"] == 30
    wall = cw.climbing_wall_add(
        manager,
        {
            "code": "WALL-A",
            "name": "North wall",
            "kind": "boulder",
            "height_cm": "450",
            "lanes": "6",
            "block_cents": "300",
        },
    )
    booking = cw.climbing_book(
        manager,
        {
            "wall_id": str(wall["id"]),
            "climber_name": "Climber Cara",
            "climber_email": "cara@example.org",
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T11:00:00Z",
            "party_size": "2",
            "peak": "false",
        },
    )
    assert booking["fee_cents"] == 1_200
    arrived = cw.climbing_check_in(
        ctx_factory("operator"), {"id": str(booking["id"]), "at": "2027-01-10T10:01:00Z"}
    )
    assert arrived["status"] == "checked_in"
    quote = cw.climbing_quote(
        ctx_factory("viewer"),
        {
            "block_cents": "300",
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T11:00:00Z",
            "party_size": "2",
            "peak": "false",
            "kind": "boulder",
            "lanes": "6",
        },
    )
    assert quote["capacity"] == 18
