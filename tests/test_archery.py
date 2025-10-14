"""Archery: scoring classes, lanes, bows, inspections, leaderboard."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import archery as ar
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _range(store: Store, lanes: int = 4) -> Record:
    return store.create(
        "archery_ranges",
        {"code": "RNG-1", "name": "North field", "lanes": lanes, "max_distance_m": 70},
    )


def _bow(store: Store, code: str = "BOW-1", inspected: str = "2027-01-01T09:00:00Z") -> Record:
    return store.create(
        "archery_bows",
        {
            "code": code,
            "kind": "recurve",
            "draw_grams": 16_000,
            "length_cm": 168,
            "inspected_at": inspected,
        },
    )


def _session(store: Store, range_id: int) -> Record:
    return ar.schedule_session(
        store,
        range_id,
        "Coach Cleo",
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
        50,
        800,
    )


def _book(
    store: Store, session_id: int, email: str, lane: int, bow_id: int | None = None
) -> Record:
    return ar.book_archer(store, session_id, "Archer Ana", email, lane, bow_id)


def test_scoring_classes_and_handicap() -> None:
    assert ar.end_max_points(6) == 60
    assert ar.score_basis_points(54, 6) == 9_000
    assert ar.score_class(54, 6) == "master"
    assert ar.score_class(39, 6) == "sharpshooter"
    assert ar.score_class(20, 6) == "novice"
    assert ar.handicap_points(100, "longbow", 50) == 117
    assert ar.handicap_points(100, "compound", 50) == 107
    assert ar.grams_from_kg(Decimal("16.5")) == 16_500
    with pytest.raises(ValidationError, match="whole number"):
        ar.grams_from_kg(Decimal("16.5005"))


def test_fee_refund_and_quote_exact() -> None:
    assert ar.session_fee_cents(800, 50) == 900
    starts = "2027-01-10T10:00:00Z"
    assert ar.archery_refund_cents(900, starts, "2027-01-02T10:00:00Z") == 900
    assert ar.archery_refund_cents(900, starts, "2027-01-07T10:00:00Z") == 450
    assert ar.archery_refund_cents(900, starts, "2027-01-09T10:00:00Z") == 0
    quote = ar.quote_archery(800, 50, 4, 6)
    assert quote["fee_cents"] == 900
    assert quote["capacity"] == 8
    assert quote["end_max_points"] == 60


def test_session_distance_and_clash_refused(store: Store) -> None:
    archery_range = _range(store)
    session = _session(store, int(archery_range["id"]))
    assert session["fee_cents"] == 900
    assert session["capacity"] == 8
    with pytest.raises(ConflictError, match="already hosts"):
        _session(store, int(archery_range["id"]))
    with pytest.raises(ValidationError, match="range maximum"):
        ar.schedule_session(
            store,
            int(archery_range["id"]),
            "Coach Cleo",
            "2027-01-11T10:00:00Z",
            "2027-01-11T12:00:00Z",
            90,
            800,
        )


def test_lane_capacity_and_bow_double_booking(store: Store) -> None:
    archery_range = _range(store)
    bow = _bow(store)
    session = _session(store, int(archery_range["id"]))
    _book(store, int(session["id"]), "ana@example.org", 1, int(bow["id"]))
    _book(store, int(session["id"]), "bea@example.org", 1)
    with pytest.raises(ConflictError, match="lane 1 already"):
        _book(store, int(session["id"]), "cy@example.org", 1)
    with pytest.raises(ConflictError, match="bow is already booked"):
        _book(store, int(session["id"]), "di@example.org", 2, int(bow["id"]))
    with pytest.raises(ConflictError, match="already shoots"):
        _book(store, int(session["id"]), "ANA@example.org", 2)


def test_lapsed_bow_inspection_refuses_booking(store: Store) -> None:
    archery_range = _range(store)
    bow = _bow(store, inspected="2026-06-01T09:00:00Z")
    session = _session(store, int(archery_range["id"]))
    with pytest.raises(ConflictError, match="inspection lapses"):
        _book(store, int(session["id"]), "ana@example.org", 1, int(bow["id"]))


def test_end_scoring_rules_and_leaderboard(store: Store) -> None:
    archery_range = _range(store)
    session = _session(store, int(archery_range["id"]))
    first = _book(store, int(session["id"]), "ana@example.org", 1)
    second = _book(store, int(session["id"]), "bea@example.org", 2)
    with pytest.raises(ConflictError, match="checked-in"):
        ar.record_end(store, int(first["id"]), "2027-01-10T10:30:00Z", 6, 50, 2, 0)
    ar.check_in_archer(store, int(first["id"]), "2027-01-10T10:00:00Z")
    ar.check_in_archer(store, int(second["id"]), "2027-01-10T10:00:00Z")
    end = ar.record_end(store, int(first["id"]), "2027-01-10T10:30:00Z", 6, 54, 3, 0)
    assert end["score_class"] == "master"
    ar.record_end(store, int(second["id"]), "2027-01-10T10:30:00Z", 6, 40, 1, 1)
    with pytest.raises(ValidationError, match="respect the misses"):
        ar.record_end(store, int(second["id"]), "2027-01-10T10:45:00Z", 6, 55, 0, 1)
    board = ar.leaderboard(store, int(session["id"]))
    assert [row["archer_name"] for row in board] == ["Archer Ana", "Archer Ana"]
    assert board[0]["points"] == 54
    assert board[0]["golds"] == 3
    assert board[1]["score_basis_points"] == 6_666


def test_inspection_sidelines_and_restores_bow(store: Store) -> None:
    bow = _bow(store)
    failed = ar.record_inspection(
        store, int(bow["id"]), "2027-01-05T09:00:00Z", "operator-one", 4_500
    )
    assert failed["passed"] == 0
    assert store.get("archery_bows", int(bow["id"]))["status"] == "maintenance"
    passed = ar.record_inspection(
        store, int(bow["id"]), "2027-01-06T09:00:00Z", "operator-one", 900
    )
    assert passed["passed"] == 1
    assert passed["due_at"] == "2027-04-06T09:00:00Z"
    assert store.get("archery_bows", int(bow["id"]))["status"] == "available"
    due = ar.bows_due(store, datetime(2027, 3, 20, tzinfo=UTC), 30)
    assert [row["code"] for row in due] == ["BOW-1"]


def test_cancel_position_and_summary(store: Store) -> None:
    archery_range = _range(store)
    session = _session(store, int(archery_range["id"]))
    booking = _book(store, int(session["id"]), "ana@example.org", 1)
    store.patch("archery_bookings", int(booking["id"]), paid_cents=900)
    row = ar.cancel_archery_booking(store, int(booking["id"]), "2027-01-07T10:00:00Z")
    assert row["refunded_cents"] == 450
    assert row["kept_cents"] == 450
    position = ar.range_position(store, int(archery_range["id"]))
    assert position["capacity"] == 8
    assert position["paid_cents"] == 900
    summary = ar.archery_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["bows_available"] == 0


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "archery quote")
    require_permission(ctx_factory("operator").actor, "archery end-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "archery leaderboard")
    require_permission(ctx_factory("manager").actor, "archery bookings")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = ar.archery_catalogue(ctx_factory("viewer"), {})
    assert catalogue["archers_per_lane"] == 2
    archery_range = ar.archery_range_add(
        manager, {"code": "RNG-9", "name": "South field", "lanes": "2", "max_distance_m": "70"}
    )
    session = ar.archery_session_add(
        manager,
        {
            "range_id": str(archery_range["id"]),
            "coach_name": "Coach Cleo",
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T12:00:00Z",
            "distance_m": "50",
            "base_cents": "800",
        },
    )
    opened = ar.archery_session_open(ctx_factory("operator"), {"id": str(session["id"])})
    assert opened["status"] == "open"
    booking = ar.archery_book(
        manager,
        {
            "session_id": str(session["id"]),
            "archer_name": "Archer Ana",
            "archer_email": "ana@example.org",
            "lane": "1",
        },
    )
    assert booking["fee_cents"] == 900
    assert booking["bow_id"] is None


def test_range_position_aggregates_exclude_other_ranges(store: Store) -> None:
    north = _range(store)
    south = store.create(
        "archery_ranges",
        {"code": "RNG-2", "name": "South field", "lanes": 2, "max_distance_m": 70},
    )
    north_session = _session(store, int(north["id"]))
    south_session = _session(store, int(south["id"]))
    north_booking = _book(store, int(north_session["id"]), "ana@example.org", 1)
    south_booking = _book(store, int(south_session["id"]), "bea@example.org", 1)
    store.patch("archery_bookings", int(north_booking["id"]), paid_cents=900)
    store.patch("archery_bookings", int(south_booking["id"]), paid_cents=700)
    ar.check_in_archer(store, int(north_booking["id"]), "2027-01-10T10:00:00Z")
    ar.check_in_archer(store, int(south_booking["id"]), "2027-01-10T10:00:00Z")
    ar.record_end(store, int(north_booking["id"]), "2027-01-10T10:30:00Z", 6, 54, 3, 0)
    ar.record_end(store, int(south_booking["id"]), "2027-01-10T10:30:00Z", 6, 60, 6, 0)
    position = ar.range_position(store, int(north["id"]))
    assert position["archers"] == 1
    assert position["paid_cents"] == 900
    assert position["refunded_cents"] == 0
    assert position["arrows_shot"] == 6
    assert position["points"] == 54
    assert position["golds"] == 3
    summary = ar.archery_summary(store, JAN, FEB)
    assert summary["sessions"] == 2
    assert summary["ends"] == 2
    assert summary["arrows_shot"] == 12
    assert summary["points"] == 114
    assert summary["golds"] == 9
