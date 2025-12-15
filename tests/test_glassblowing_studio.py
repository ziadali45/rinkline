"""Glassblowing studio: annealing, gathers, furnace bookings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import glassblowing_studio as glass
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _furnace(store: Store, status: str = "hot") -> Record:
    row = store.create(
        "glass_furnaces",
        {"code": "FURN-1", "name": "Tank one", "kind": "tank", "capacity_kg": 100},
    )
    if status != "cold":
        store.transition("glass_furnaces", int(row["id"]), status)
    return row


def _member(store: Store, skill: str = "intermediate") -> Record:
    return store.create(
        "glass_members",
        {
            "name": "Gaffer Gia",
            "email": "gia@example.org",
            "joined_at": "2026-09-01T09:00:00Z",
            "skill": skill,
        },
    )


def _batch(
    store: Store, grams: int = 100_000, colour: str = "cobalt", code: str = "COB-1"
) -> Record:
    return store.create(
        "glass_batches",
        {
            "code": code,
            "colour": colour,
            "grams_total": grams,
            "grams_left": grams,
            "cullet_grams": grams * 3 // 10,
            "price_cents_per_kg": 4_500,
        },
    )


def _piece(store: Store, member_id: int) -> Record:
    return store.create(
        "glass_pieces",
        {
            "member_id": member_id,
            "title": "Cobalt vessel",
            "kind": "vessel",
            "colour": "cobalt",
            "target_grams": 2_000,
            "thickness_mm": 10,
        },
    )


def test_annealing_gather_and_fee_arithmetic_exact() -> None:
    assert glass.soak_minutes(10) == 120
    assert glass.cooling_hours("vessel", 60) == 9
    assert glass.cooling_hours("platter", 35) == 14
    assert glass.anneal_passed("vessel", 10, 120, 60) is True
    assert glass.anneal_passed("vessel", 10, 119, 60) is False
    assert glass.anneal_passed("vessel", 10, 120, 61) is False
    assert glass.gather_cost_cents(2_000, 4_500) == 9_000
    assert glass.gather_cost_cents(333, 1_000) == 333
    assert glass.weight_variance_bp(2_000, 1_500) == -2_500
    assert glass.weight_variance_bp(2_000, 2_500) == 2_500
    assert glass.furnace_fee_cents(120, "intermediate", "tank", 100) == 4_500
    assert glass.furnace_fee_cents(60, "beginner", "pot", 50) == 2_600
    assert glass.cullet_share_bp(30_000, 100_000) == 3_000
    assert glass.wall_sound("blowpipe", 18) is True
    assert glass.wall_sound("blowpipe", 17) is False
    quote = glass.quote_glass("vessel", 10, 2_000, 4_500, "intermediate", "tank", 100, 120)
    assert quote["soak_minutes"] == 120
    assert quote["cooling_hours_at_max_rate"] == 9
    assert quote["gather_cost_cents"] == 9_000
    assert quote["furnace_fee_cents"] == 4_500
    with pytest.raises(ValidationError, match="kind must"):
        glass.quote_glass("orb", 10, 2_000, 4_500, "intermediate", "tank", 100, 120)


def test_piece_from_gather_to_annealed_finish(store: Store) -> None:
    member = _member(store)
    piece = _piece(store, int(member["id"]))
    batch = _batch(store)
    glass.advance_piece(store, int(piece["id"]), "gathering")
    with pytest.raises(ConflictError, match="no gather"):
        glass.advance_piece(store, int(piece["id"]), "shaping")
    gathered = glass.gather_glass(
        store, int(piece["id"]), int(batch["id"]), 2_000, "2027-01-10T10:00:00Z"
    )
    assert gathered["cost_cents"] == 9_000
    assert gathered["grams_left"] == 98_000
    glass.advance_piece(store, int(piece["id"]), "shaping")
    glass.advance_piece(store, int(piece["id"]), "annealing")
    rushed = glass.record_annealing(
        store, int(piece["id"]), "2027-01-10T12:00:00Z", "Annealer Ann", 60, 90
    )
    assert rushed["passed"] is False
    with pytest.raises(ConflictError, match="no passed annealing"):
        glass.advance_piece(store, int(piece["id"]), "finished")
    sound = glass.record_annealing(
        store, int(piece["id"]), "2027-01-11T09:00:00Z", "Annealer Ann", 120, 60
    )
    assert sound["passed"] is True
    assert sound["ready_at"] == "2027-01-11T20:00:00Z"
    finished = glass.advance_piece(store, int(piece["id"]), "finished")
    assert finished["status"] == "finished"
    position = glass.piece_position(store, int(piece["id"]))
    assert position["gathered_grams"] == 2_000
    assert position["variance_bp"] == 0
    assert position["gather_cost_cents"] == 9_000
    assert glass.batch_position(store, int(batch["id"]))["cullet_share_bp"] == 3_000


def test_batch_colour_stock_and_restock_refusals(store: Store) -> None:
    member = _member(store)
    piece = _piece(store, int(member["id"]))
    amber = _batch(store, colour="amber", code="AMB-1")
    with pytest.raises(ValidationError, match="colour does not match"):
        glass.gather_glass(store, int(piece["id"]), int(amber["id"]), 100, "2027-01-10T10:00:00Z")
    small = _batch(store, grams=6_000, code="COB-2")
    with pytest.raises(ConflictError, match="holds 6000 grams"):
        glass.gather_glass(store, int(piece["id"]), int(small["id"]), 6_001, "2027-01-10T10:00:00Z")
    drawn = glass.gather_glass(
        store, int(piece["id"]), int(small["id"]), 2_000, "2027-01-10T11:00:00Z"
    )
    assert drawn["batch_status"] == "low"
    restocked = glass.restock_batch(store, int(small["id"]), 2_000)
    assert restocked["grams_left"] == 6_000
    assert store.get("glass_batches", int(small["id"]))["status"] == "available"
    with pytest.raises(ConflictError, match="original weight"):
        glass.restock_batch(store, int(small["id"]), 1)


def test_frit_use_draws_lot_and_refuses_colour_clash(store: Store) -> None:
    member = _member(store)
    piece = _piece(store, int(member["id"]))
    lot = store.create(
        "glass_frit_lots",
        {
            "code": "FRIT-1",
            "colour": "cobalt",
            "grams_total": 2_000,
            "grams_left": 2_000,
            "price_cents_per_kg": 6_000,
        },
    )
    used = glass.use_frit(store, int(piece["id"]), int(lot["id"]), 500, "2027-01-10T10:30:00Z")
    assert used["cost_cents"] == 3_000
    assert used["grams_left"] == 1_500
    position = glass.piece_position(store, int(piece["id"]))
    assert position["frit_grams"] == 500
    assert position["frit_cost_cents"] == 3_000
    amber = store.create(
        "glass_frit_lots",
        {
            "code": "FRIT-2",
            "colour": "amber",
            "grams_total": 1_000,
            "grams_left": 1_000,
            "price_cents_per_kg": 6_000,
        },
    )
    with pytest.raises(ValidationError, match="frit colour"):
        glass.use_frit(store, int(piece["id"]), int(amber["id"]), 100, "2027-01-10T11:00:00Z")


def test_booking_needs_hot_furnace_and_tool_inspection(store: Store) -> None:
    furnace = _furnace(store, status="cold")
    member = _member(store)
    booking = glass.book_furnace(
        store,
        int(furnace["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    assert booking["fee_cents"] == 4_500
    with pytest.raises(ConflictError, match="furnace already booked"):
        glass.book_furnace(
            store,
            int(furnace["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    with pytest.raises(ConflictError, match="not hot"):
        glass.check_in_furnace_booking(store, int(booking["id"]))
    store.transition("glass_furnaces", int(furnace["id"]), "hot")
    glass.check_in_furnace_booking(store, int(booking["id"]))
    glass.complete_furnace_booking(store, int(booking["id"]))
    assert glass.furnace_position(store, int(furnace["id"]))["booking_fees_cents"] == 4_500
    tool = store.create(
        "glass_tools", {"code": "PIPE-1", "name": "Blowpipe one", "kind": "blowpipe"}
    )
    thin = glass.inspect_tool(store, int(tool["id"]), "2027-01-11T09:00:00Z", "Checker Cho", 12)
    assert (thin["passed"], thin["tool_status"]) == (0, "damaged")
    sound = glass.inspect_tool(store, int(tool["id"]), "2027-01-12T09:00:00Z", "Checker Cho", 20)
    assert (sound["passed"], sound["tool_status"]) == (1, "ready")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    furnace = _furnace(store)
    member = _member(store)
    booking = glass.book_furnace(
        store,
        int(furnace["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "glassblowing catalogue")
    require_permission(viewer, "glassblowing quote")
    require_permission(operator, "glassblowing gather")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "glassblowing gather")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "glassblowing members")
    require_permission(ctx_factory("manager").actor, "glassblowing summary")
    summary = glass.glass_summary(store, JAN, MAR)
    assert summary["furnaces_by_kind"]["tank"] == 1
    assert summary["bookings"] == 1
    assert summary["frit_uses"] == 0
    assert summary["grams_left"] == 0
    assert summary["frit_grams_left"] == 0
    assert summary["gathers"] == 0
    assert summary["annealings"] == 0
    due = glass.furnace_bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = glass.glassblowing_quote(
        ctx_factory("viewer"),
        {
            "kind": "vessel",
            "thickness_mm": "10",
            "target_grams": "2000",
            "price_cents_per_kg": "4500",
            "skill": "intermediate",
            "furnace_kind": "tank",
            "capacity_kg": "100",
            "minutes": "120",
        },
    )
    assert quote["gather_cost_cents"] == 9_000
    furnaces = glass.glassblowing_furnaces(ctx_factory("manager"), {"kind": "tank"})
    assert len(furnaces) == 1
