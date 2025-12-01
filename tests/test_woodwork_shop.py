"""Woodwork shop: board feet, moisture gate, sharpening, finishes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import woodwork_shop as woodwork
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _bench(store: Store) -> Record:
    return store.create(
        "woodwork_benches",
        {"code": "BENCH-1", "name": "Joinery bench one", "bench_type": "joinery", "vice_count": 2},
    )


def _member(store: Store, skill: str = "intermediate") -> Record:
    return store.create(
        "woodwork_members",
        {
            "name": "Maker Mia",
            "skill": skill,
            "email": "mia@example.org",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _timber(store: Store, boards: int = 20, species: str = "oak", code: str = "OAK-1") -> Record:
    return store.create(
        "woodwork_timber_lots",
        {
            "code": code,
            "species": species,
            "length_mm": 2_400,
            "width_mm": 200,
            "thickness_mm": 25,
            "boards_total": boards,
            "boards_left": boards,
            "price_cents_per_board": 3_000,
        },
    )


def _project(store: Store, member_id: int) -> Record:
    return store.create(
        "woodwork_projects",
        {
            "member_id": member_id,
            "title": "Oak table",
            "species": "oak",
            "length_mm": 1_200,
            "width_mm": 1_000,
            "thickness_mm": 25,
        },
    )


def test_board_feet_angles_and_finish_arithmetic_exact() -> None:
    assert woodwork.board_feet_x100(2_400, 200, 25) == 508
    assert woodwork.boards_needed(12_000_000, 12_000_000) == 2
    assert woodwork.boards_needed(1_000_000, 12_000_000) == 1
    assert woodwork.moisture_ready(800) is True
    assert woodwork.moisture_ready(1_200) is True
    assert woodwork.moisture_ready(1_201) is False
    assert woodwork.angle_ok("plane", 25) is True
    assert woodwork.angle_ok("plane", 35) is False
    assert woodwork.angle_ok("saw", 15) is True
    assert woodwork.finish_ml("oil", 1_200_000, 2) == 192
    assert woodwork.finish_ml("wax", 1_200_000, 1) == 48
    assert woodwork.booking_fee_cents(120, "beginner") == 1_800
    assert woodwork.booking_fee_cents(120, "advanced") == 900
    quote = woodwork.quote_woodwork(1_200, 1_000, 25, 2_400, 200, 25, "intermediate", 120)
    assert quote["board_feet_x100"] == 1_271
    assert quote["boards_needed"] == 3
    assert quote["booking_fee_cents"] == 1_200
    with pytest.raises(ValidationError, match="kind must"):
        woodwork.angle_ok("laser", 25)


def test_project_from_moisture_to_finish(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    timber = _timber(store)
    wet = woodwork.record_moisture(store, int(project["id"]), "2027-01-05T09:00:00Z", 1_600)
    assert wet["ready"] is False
    with pytest.raises(ConflictError, match="moisture reading"):
        woodwork.advance_project(store, int(project["id"]), "milling")
    dry = woodwork.record_moisture(store, int(project["id"]), "2027-01-20T09:00:00Z", 1_000)
    assert dry["ready"] is True
    woodwork.advance_project(store, int(project["id"]), "milling")
    used = woodwork.use_timber(
        store, int(project["id"]), int(timber["id"]), 3, "2027-01-21T09:00:00Z"
    )
    assert used["cost_cents"] == 9_000
    assert used["boards_left"] == 17
    woodwork.advance_project(store, int(project["id"]), "joinery")
    woodwork.advance_project(store, int(project["id"]), "finishing")
    with pytest.raises(ConflictError, match="no finish applied"):
        woodwork.advance_project(store, int(project["id"]), "completed")
    finish = woodwork.apply_finish(store, int(project["id"]), "oil", 2, "2027-01-25T09:00:00Z")
    assert finish["ml_used"] == 192
    assert finish["next_coat_at"] == "2027-01-26T09:00:00Z"
    completed = woodwork.advance_project(store, int(project["id"]), "completed")
    assert completed["status"] == "completed"
    position = woodwork.project_position(store, int(project["id"]))
    assert position["boards_used"] == 3
    assert position["timber_cost_cents"] == 9_000
    assert position["finish_ml_used"] == 192
    assert position["moisture_ready"] is True


def test_timber_species_and_stock_refusals(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    pine = _timber(store, species="pine")
    with pytest.raises(ValidationError, match="species does not match"):
        woodwork.use_timber(store, int(project["id"]), int(pine["id"]), 1, "2027-01-21T09:00:00Z")
    oak = _timber(store, boards=6, code="OAK-2")
    with pytest.raises(ConflictError, match="holds 6 boards"):
        woodwork.use_timber(store, int(project["id"]), int(oak["id"]), 7, "2027-01-21T09:00:00Z")
    used = woodwork.use_timber(store, int(project["id"]), int(oak["id"]), 2, "2027-01-21T10:00:00Z")
    assert used["lot_status"] == "low"
    restocked = woodwork.restock_timber(store, int(oak["id"]), 2)
    assert restocked["boards_left"] == 6
    assert store.get("woodwork_timber_lots", int(oak["id"]))["status"] == "available"


def test_booking_and_sharpening(store: Store) -> None:
    bench = _bench(store)
    member = _member(store, skill="beginner")
    booking = woodwork.book_bench(
        store,
        int(bench["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    assert booking["fee_cents"] == 1_800
    with pytest.raises(ConflictError, match="bench already booked"):
        woodwork.book_bench(
            store,
            int(bench["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    woodwork.check_in_booking(store, int(booking["id"]))
    assert store.get("woodwork_benches", int(bench["id"]))["status"] == "in_use"
    woodwork.complete_booking(store, int(booking["id"]))
    assert store.get("woodwork_benches", int(bench["id"]))["status"] == "available"
    tool = store.create(
        "woodwork_tools", {"code": "PLANE-1", "name": "Smoothing plane", "kind": "plane"}
    )
    store.transition("woodwork_tools", int(tool["id"]), "dull")
    wrong = woodwork.sharpen_tool(
        store, int(tool["id"]), "2027-01-11T09:00:00Z", "Sharpener Sam", 40
    )
    assert (wrong["passed"], wrong["tool_status"]) == (0, "quarantined")
    right = woodwork.sharpen_tool(
        store, int(tool["id"]), "2027-01-11T10:00:00Z", "Sharpener Sam", 27
    )
    assert (right["passed"], right["tool_status"]) == (1, "sharp")
    position = woodwork.bench_position(store, int(bench["id"]))
    assert position["booking_fees_cents"] == 1_800


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    bench = _bench(store)
    member = _member(store)
    booking = woodwork.book_bench(
        store,
        int(bench["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "woodwork catalogue")
    require_permission(viewer, "woodwork quote")
    require_permission(operator, "woodwork timber-use")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "woodwork timber-use")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "woodwork members")
    require_permission(ctx_factory("manager").actor, "woodwork summary")
    summary = woodwork.woodwork_summary(store, JAN, MAR)
    assert summary["benches_by_type"]["joinery"] == 1
    assert summary["bookings"] == 1
    due = woodwork.bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = woodwork.woodwork_quote(
        ctx_factory("viewer"),
        {
            "length_mm": "1200",
            "width_mm": "1000",
            "thickness_mm": "25",
            "board_length_mm": "2400",
            "board_width_mm": "200",
            "board_thickness_mm": "25",
            "skill": "intermediate",
            "minutes": "120",
        },
    )
    assert quote["boards_needed"] == 3
    benches = woodwork.woodwork_benches(ctx_factory("manager"), {"bench_type": "joinery"})
    assert len(benches) == 1
