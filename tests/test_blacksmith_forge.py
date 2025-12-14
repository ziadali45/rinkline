"""Blacksmith forge: temper colours, quenches, steel draws."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import blacksmith_forge as forge
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _hearth(store: Store, status: str = "lit") -> Record:
    row = store.create(
        "forge_hearths",
        {"code": "HEARTH-1", "name": "Gas hearth", "kind": "gas", "firepot_mm": 300},
    )
    if status != "cold":
        store.transition("forge_hearths", int(row["id"]), status)
    return row


def _member(store: Store, skill: str = "intermediate") -> Record:
    return store.create(
        "forge_members",
        {
            "name": "Smith Sia",
            "joined_at": "2026-09-01T09:00:00Z",
            "skill": skill,
            "email": "sia@example.org",
        },
    )


def _steel(store: Store, bars: int = 10, grade: str = "tool", code: str = "TOOL-1") -> Record:
    return store.create(
        "forge_steel_lots",
        {
            "code": code,
            "grade": grade,
            "bar_weight_grams": 1_000,
            "bars_total": bars,
            "bars_left": bars,
            "price_cents_per_bar": 2_500,
        },
    )


def _project(store: Store, member_id: int) -> Record:
    return store.create(
        "forge_projects",
        {
            "member_id": member_id,
            "title": "Chef knife",
            "kind": "knife",
            "grade": "tool",
            "target_grams": 800,
        },
    )


def test_temper_quench_and_fee_arithmetic_exact() -> None:
    assert forge.temper_colour(100) == "bright"
    assert forge.temper_colour(200) == "pale_straw"
    assert forge.temper_colour(230) == "straw"
    assert forge.temper_colour(250) == "brown"
    assert forge.temper_colour(270) == "purple"
    assert forge.temper_colour(290) == "blue"
    assert forge.temper_colour(400) == "grey"
    assert forge.quench_passed("tool", "oil", 820, 620) is True
    assert forge.quench_passed("tool", "water", 820, 620) is False
    assert forge.quench_passed("tool", "oil", 700, 620) is False
    assert forge.quench_passed("tool", "oil", 820, 580) is False
    assert forge.quench_passed("damascus", "oil", 830, 580) is True
    assert forge.grind_loss_bp(1_000, 800) == 2_000
    assert forge.carbon_bp("tool") == 95
    assert forge.hearth_fee_cents(60, "beginner", "coal") == 2_400
    assert forge.hearth_fee_cents(120, "advanced", "induction") == 3_180
    assert forge.face_sound("anvil", 60) is True
    assert forge.face_sound("anvil", 61) is False
    quote = forge.quote_forge("tool", 2, 2_500, 1_000, 800, 230, "intermediate", "gas", 120)
    assert quote["steel_cost_cents"] == 5_000
    assert quote["grind_loss_bp"] == 2_000
    assert quote["temper_colour"] == "straw"
    assert quote["hearth_fee_cents"] == 4_200
    with pytest.raises(ValidationError, match="grade must"):
        forge.carbon_bp("adamant")


def test_project_from_steel_to_quenched_finish(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    steel = _steel(store)
    forge.advance_project(store, int(project["id"]), "forging")
    with pytest.raises(ConflictError, match="drawn no steel"):
        forge.advance_project(store, int(project["id"]), "grinding")
    used = forge.use_steel(store, int(project["id"]), int(steel["id"]), 2, "2027-01-10T10:00:00Z")
    assert used["cost_cents"] == 5_000
    assert used["bars_left"] == 8
    assert used["grams_drawn"] == 2_000
    forge.advance_project(store, int(project["id"]), "grinding")
    forge.advance_project(store, int(project["id"]), "heat_treat")
    cracked = forge.record_quench(
        store, int(project["id"]), "2027-01-12T09:00:00Z", "Smith Sia", "water", 820, 620
    )
    assert cracked["passed"] is False
    with pytest.raises(ConflictError, match="no passed quench"):
        forge.advance_project(store, int(project["id"]), "finished")
    sound = forge.record_quench(
        store, int(project["id"]), "2027-01-13T09:00:00Z", "Smith Sia", "oil", 820, 620
    )
    assert sound["passed"] is True
    assert sound["carbon_bp"] == 95
    finished = forge.advance_project(store, int(project["id"]), "finished")
    assert finished["status"] == "finished"
    position = forge.project_position(store, int(project["id"]))
    assert position["bars_used"] == 2
    assert position["steel_cost_cents"] == 5_000
    assert position["latest_hardness_hrc_x10"] == 620


def test_steel_grade_stock_coal_and_restock(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    mild = _steel(store, grade="mild", code="MILD-1")
    with pytest.raises(ValidationError, match="grade does not match"):
        forge.use_steel(store, int(project["id"]), int(mild["id"]), 1, "2027-01-10T10:00:00Z")
    small = _steel(store, bars=6, code="TOOL-2")
    with pytest.raises(ConflictError, match="holds 6 bars"):
        forge.use_steel(store, int(project["id"]), int(small["id"]), 7, "2027-01-10T10:00:00Z")
    drawn = forge.use_steel(store, int(project["id"]), int(small["id"]), 3, "2027-01-10T11:00:00Z")
    assert drawn["lot_status"] == "low"
    restocked = forge.restock_steel(store, int(small["id"]), 3)
    assert restocked["bars_left"] == 6
    assert store.get("forge_steel_lots", int(small["id"]))["status"] == "available"
    coal = store.create(
        "forge_coal_lots",
        {"code": "COAL-1", "kg_total": 500, "kg_left": 500, "price_cents_per_kg": 80},
    )
    burned = forge.burn_coal(store, int(coal["id"]), 460, "2027-01-10T08:00:00Z")
    assert burned["kg_left"] == 40
    assert burned["cost_cents"] == 36_800
    assert burned["lot_status"] == "low"
    with pytest.raises(ConflictError, match="holds 40 kg"):
        forge.burn_coal(store, int(coal["id"]), 41, "2027-01-10T09:00:00Z")


def test_booking_needs_lit_hearth_and_tool_dressing(store: Store) -> None:
    hearth = _hearth(store, status="cold")
    member = _member(store)
    booking = forge.book_hearth(
        store, int(hearth["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    assert booking["fee_cents"] == 4_200
    with pytest.raises(ConflictError, match="hearth already booked"):
        forge.book_hearth(
            store,
            int(hearth["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    with pytest.raises(ConflictError, match="not lit"):
        forge.check_in_hearth_booking(store, int(booking["id"]))
    store.transition("forge_hearths", int(hearth["id"]), "lit")
    forge.check_in_hearth_booking(store, int(booking["id"]))
    forge.complete_hearth_booking(store, int(booking["id"]))
    assert forge.hearth_position(store, int(hearth["id"]))["booking_fees_cents"] == 4_200
    tool = store.create("forge_tools", {"code": "ANVIL-1", "name": "London anvil", "kind": "anvil"})
    dished = forge.dress_tool(store, int(tool["id"]), "2027-01-11T09:00:00Z", "Dresser Dan", 80)
    assert (dished["passed"], dished["tool_status"]) == (0, "damaged")
    flat = forge.dress_tool(store, int(tool["id"]), "2027-01-12T09:00:00Z", "Dresser Dan", 40)
    assert (flat["passed"], flat["tool_status"]) == (1, "ready")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    hearth = _hearth(store)
    member = _member(store)
    booking = forge.book_hearth(
        store, int(hearth["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "forge catalogue")
    require_permission(viewer, "forge quote")
    require_permission(operator, "forge quench")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "forge quench")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "forge members")
    require_permission(ctx_factory("manager").actor, "forge summary")
    summary = forge.forge_summary(store, JAN, MAR)
    assert summary["hearths_by_kind"]["gas"] == 1
    assert summary["bookings"] == 1
    assert summary["coal_burns"] == 0
    assert summary["steel_cost_cents"] == 0
    assert summary["coal_burned_kg"] == 0
    assert summary["coal_cost_cents"] == 0
    assert summary["bars_left"] == 0
    assert summary["coal_kg_left"] == 0
    due = forge.hearth_bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = forge.forge_quote(
        ctx_factory("viewer"),
        {
            "grade": "tool",
            "bars": "2",
            "price_cents_per_bar": "2500",
            "forged_grams": "1000",
            "finished_grams": "800",
            "temper_temp_c": "230",
            "skill": "intermediate",
            "hearth_kind": "gas",
            "minutes": "120",
        },
    )
    assert quote["steel_cost_cents"] == 5_000
    hearths = forge.forge_hearths(ctx_factory("manager"), {"kind": "gas"})
    assert len(hearths) == 1
