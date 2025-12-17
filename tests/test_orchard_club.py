"""Orchard club: pruning seasons, withholding, juice yields."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import orchard_club as orchard
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
NEXT_JAN = datetime(2028, 1, 1, tzinfo=UTC)


def _plot(store: Store) -> Record:
    return store.create(
        "orchard_plots",
        {"code": "PLOT-1", "name": "North plot", "soil": "loam", "area_m2": 2_000},
    )


def _member(store: Store, tier: str = "member") -> Record:
    return store.create(
        "orchard_members",
        {
            "name": "Picker Pam",
            "joined_at": "2026-09-01T09:00:00Z",
            "email": "pam@example.org",
            "tier": tier,
        },
    )


def _tree(store: Store, plot_id: int, variety: str = "apple", label: str = "A1") -> Record:
    return store.create(
        "orchard_trees",
        {
            "plot_id": plot_id,
            "label": label,
            "variety": variety,
            "rootstock": "semi_dwarf",
            "planted_at": "2020-01-01T09:00:00Z",
        },
    )


def _bearing_tree(store: Store, plot_id: int) -> Record:
    tree = _tree(store, plot_id)
    orchard.record_pruning(store, int(tree["id"]), "2027-01-10T09:00:00Z", "Pruner Pete", 40, 3_000)
    orchard.advance_tree(store, int(tree["id"]), "bearing")
    return tree


def test_yield_grade_crop_and_season_arithmetic_exact() -> None:
    assert orchard.juice_ml("apple", 10_000) == 6_200
    assert orchard.juice_ml("quince", 10_000) == 4_200
    assert orchard.juice_ml("pear", 5_000) == 3_400
    assert orchard.sugar_grade(1_500) == "dessert"
    assert orchard.sugar_grade(1_200) == "cider"
    assert orchard.sugar_grade(900) == "cooking"
    assert orchard.sugar_grade(500) == "windfall"
    assert orchard.expected_crop_grams("dwarf", 2) == 0
    assert orchard.expected_crop_grams("dwarf", 4) == 9_000
    assert orchard.expected_crop_grams("vigorous", 10) == 110_000
    assert orchard.pruning_in_season("apple", 1) is True
    assert orchard.pruning_in_season("apple", 7) is False
    assert orchard.pruning_in_season("plum", 7) is True
    assert orchard.pruning_in_season("plum", 1) is False
    assert orchard.spray_safe_at("copper", "2027-09-01T09:00:00Z") == "2027-09-22T09:00:00Z"
    assert orchard.spray_safe_at("limewash", "2027-09-01T09:00:00Z") == "2027-09-01T09:00:00Z"
    assert orchard.dose_ok("copper", 250) is True
    assert orchard.dose_ok("copper", 251) is False
    assert orchard.press_fee_cents(120, "member", 50) == 2_250
    assert orchard.press_fee_cents(60, "patron", 100) == 1_050
    quote = orchard.quote_orchard("apple", 40_000, 1_500, "semi_dwarf", 7, "member", 50, 120)
    assert quote["juice_ml"] == 24_800
    assert quote["sugar_grade"] == "dessert"
    assert quote["expected_crop_grams"] == 45_000
    assert quote["press_fee_cents"] == 2_250
    with pytest.raises(ValidationError, match="variety must"):
        orchard.juice_ml("mango", 1_000)


def test_tree_pruning_bearing_spray_and_harvest(store: Store) -> None:
    plot = _plot(store)
    tree = _tree(store, int(plot["id"]))
    with pytest.raises(ConflictError, match="never been pruned"):
        orchard.advance_tree(store, int(tree["id"]), "bearing")
    winter = orchard.record_pruning(
        store, int(tree["id"]), "2027-01-10T09:00:00Z", "Pruner Pete", 40, 3_000
    )
    assert winter["in_season"] is True
    summer = orchard.record_pruning(
        store, int(tree["id"]), "2027-07-10T09:00:00Z", "Pruner Pete", 5, 200
    )
    assert summer["in_season"] is False
    orchard.advance_tree(store, int(tree["id"]), "bearing")
    sprayed = orchard.spray_tree(
        store, int(tree["id"]), "copper", 300, "2027-09-01T09:00:00Z", "Sprayer Sue"
    )
    assert sprayed["passed"] is False
    assert sprayed["safe_to_pick_at"] == "2027-09-22T09:00:00Z"
    with pytest.raises(ConflictError, match="withholding period"):
        orchard.record_harvest(
            store, int(tree["id"]), "2027-09-10T09:00:00Z", "Picker Pam", 10_000, 1_500
        )
    picked = orchard.record_harvest(
        store, int(tree["id"]), "2027-09-25T09:00:00Z", "Picker Pam", 45_000, 1_500
    )
    assert picked["grade"] == "dessert"
    position = orchard.tree_position(store, int(tree["id"]), JAN)
    assert position["age_years"] == 7
    assert position["expected_crop_grams"] == 45_000
    assert position["harvested_grams"] == 45_000
    assert position["latest_grade"] == "dessert"
    assert orchard.plot_position(store, int(plot["id"]))["bearing_trees"] == 1


def test_graft_outcome_settles_once_and_young_tree_refused(store: Store) -> None:
    plot = _plot(store)
    tree = _bearing_tree(store, int(plot["id"]))
    graft = store.create(
        "orchard_grafts",
        {
            "tree_id": int(tree["id"]),
            "scion_variety": "pear",
            "grafted_at": "2027-02-01T09:00:00Z",
            "grafter_name": "Grafter Gus",
        },
    )
    settled = orchard.graft_outcome(store, int(graft["id"]), True)
    assert settled["status"] == "took"
    with pytest.raises(ConflictError, match="graft"):
        orchard.graft_outcome(store, int(graft["id"]), False)
    young = store.create(
        "orchard_trees",
        {
            "plot_id": int(plot["id"]),
            "label": "P1",
            "variety": "plum",
            "rootstock": "dwarf",
            "planted_at": "2026-06-01T09:00:00Z",
        },
    )
    july = orchard.record_pruning(
        store, int(young["id"]), "2027-07-10T09:00:00Z", "Pruner Pete", 10, 500
    )
    assert july["in_season"] is True
    with pytest.raises(ConflictError, match="under three seasons"):
        orchard.advance_tree(store, int(young["id"]), "bearing")
    with pytest.raises(ConflictError, match="not bearing"):
        orchard.record_harvest(
            store, int(young["id"]), "2027-09-01T09:00:00Z", "Picker Pam", 1_000, 1_200
        )


def test_inspection_rests_cankered_tree_and_recovers(store: Store) -> None:
    plot = _plot(store)
    tree = _bearing_tree(store, int(plot["id"]))
    assert orchard.canker_ok(500) is True
    assert orchard.canker_ok(501) is False
    bad = orchard.inspect_tree(store, int(tree["id"]), "2027-02-01T09:00:00Z", "Checker Cho", 900)
    assert (bad["passed"], bad["tree_status"]) == (False, "resting")
    good = orchard.inspect_tree(store, int(tree["id"]), "2027-08-01T09:00:00Z", "Checker Cho", 200)
    assert (good["passed"], good["tree_status"]) == (True, "bearing")
    position = orchard.tree_position(store, int(tree["id"]), JAN)
    assert position["inspections"] == 2
    assert position["sprays"] == 0


def test_press_booking_capacity_and_pressing(store: Store) -> None:
    member = _member(store)
    press = store.create(
        "orchard_presses", {"code": "PRESS-1", "name": "Screw press", "capacity_kg": 50}
    )
    booking = orchard.book_press(
        store, int(press["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    assert booking["fee_cents"] == 2_250
    with pytest.raises(ConflictError, match="press already booked"):
        orchard.book_press(
            store,
            int(press["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    orchard.check_in_press_booking(store, int(booking["id"]))
    assert store.get("orchard_presses", int(press["id"]))["status"] == "in_use"
    pressed = orchard.press_fruit(
        store, int(press["id"]), int(member["id"]), "apple", 40_000, "2027-01-10T11:00:00Z"
    )
    assert pressed["juice_ml"] == 24_800
    with pytest.raises(ConflictError, match="holds 50 kg"):
        orchard.press_fruit(
            store, int(press["id"]), int(member["id"]), "apple", 60_000, "2027-01-10T11:30:00Z"
        )
    orchard.complete_press_booking(store, int(booking["id"]))
    assert store.get("orchard_presses", int(press["id"]))["status"] == "available"


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    plot = _plot(store)
    tree = _bearing_tree(store, int(plot["id"]))
    member = _member(store)
    press = store.create(
        "orchard_presses", {"code": "PRESS-1", "name": "Screw press", "capacity_kg": 50}
    )
    booking = orchard.book_press(
        store, int(press["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    orchard.press_fruit(
        store, int(press["id"]), int(member["id"]), "apple", 40_000, "2027-01-10T11:00:00Z"
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "orchard catalogue")
    require_permission(viewer, "orchard quote")
    require_permission(operator, "orchard harvest")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "orchard harvest")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "orchard members")
    require_permission(ctx_factory("manager").actor, "orchard summary")
    summary = orchard.orchard_summary(store, JAN, NEXT_JAN)
    assert summary["trees_by_variety"]["apple"] == 1
    assert summary["juice_ml"] == 24_800
    assert summary["bookings"] == 1
    assert summary["inspections"] == 0
    assert summary["harvests"] == 0
    assert summary["pressings"] == 1
    assert summary["harvested_grams"] == 0
    assert summary["juice_ml"] == 24_800
    due = orchard.press_bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = orchard.orchard_quote(
        ctx_factory("viewer"),
        {
            "variety": "apple",
            "fruit_grams": "40000",
            "brix_bp": "1500",
            "rootstock": "semi_dwarf",
            "age_years": "7",
            "tier": "member",
            "capacity_kg": "50",
            "minutes": "120",
        },
    )
    assert quote["juice_ml"] == 24_800
    trees = orchard.orchard_trees(ctx_factory("manager"), {"variety": "apple"})
    assert [row["id"] for row in trees] == [tree["id"]]
