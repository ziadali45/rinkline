"""Kit slices that had no tests: towels, recovery room, boot
oven, stretchers, neck guards, and hydration stations.

Weighed shortfalls, dose bands and screening, bake recipes,
strap and load discipline, cut levels, and meter/filter rules
are pinned at the values where they flip.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import (
    boot_oven,
    hydration_stations,
    neck_guards,
    recovery_room,
    stretcher,
    towel_service,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_towel_dry_weight_shortfall_and_loss_charge() -> None:
    assert towel_service.expected_dry_grams("gym", 100) == 18_000
    assert towel_service.expected_dry_grams("shower", 10) == 4200
    # Three percent tolerance on 18000 g is 540 g: 17460 g still passes.
    assert towel_service.weight_shortfall_towels("gym", 100, 17_460) == 0
    # 17000 g is 460 g under the tolerated floor: two whole towels.
    assert towel_service.weight_shortfall_towels("gym", 100, 17_000) == 2
    assert towel_service.loss_charge_cents("gym", 3) == 1350
    assert towel_service.loss_charge_cents("shower", 2) == 1800
    with pytest.raises(ValidationError, match="kind must be one of"):
        towel_service.expected_dry_grams("beach", 1)


def test_towel_issue_return_loss_and_wash_temperature(ctx_factory: Ctx, store: Store) -> None:
    batch = towel_service.buy_batch(store, "TW-GYM-1", "gym", 100)
    bid = int(batch["id"])
    assert batch["dry_grams_each"] == 180
    with pytest.raises(ConflictError, match="holds 100"):
        towel_service.issue_towels(store, bid, "Team Alpha", 101, "2027-01-10T09:00:00Z")
    issue = towel_service.issue_towels(store, bid, "Team Alpha", 40, "2027-01-10T09:00:00Z")
    assert issue["on_hand_after"] == 60
    with pytest.raises(ValidationError, match="more towels returned"):
        towel_service.return_towels(store, int(issue["id"]), 41, "2027-01-10T12:00:00Z")
    returned = towel_service.return_towels(store, int(issue["id"]), 37, "2027-01-10T12:00:00Z")
    assert returned["missing"] == 3
    assert returned["loss_cents"] == 1350
    assert store.get("towel_batches", bid)["on_hand"] == 97
    assert store.get("towel_batches", bid)["status"] == "laundry"
    cool = towel_service.wash_load(store, bid, "2027-01-10T13:00:00Z", 37, 6660, 590)
    assert cool["passed"] == 0
    assert cool["status"] == "rerun"
    assert cool["washes_after"] == 0  # a failed wash does not age the batch
    hot = towel_service.wash_load(store, bid, "2027-01-10T14:00:00Z", 37, 6000, 600)
    assert hot["passed"] == 1
    assert hot["shortfall_towels"] == 2
    assert hot["washes_after"] == 1
    assert store.get("towel_batches", bid)["status"] == "in_service"
    summary = towel_service.towel_summary(store, JAN, FEB)
    assert summary["issued"] == 40
    assert summary["returned"] == 37
    assert summary["loss_cents"] == 1350
    assert summary["failed_washes"] == 1
    assert summary["on_hand"] == 97
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "towels buy")
    require_permission(ctx_factory("viewer").actor, "towels batches")


def test_recovery_dose_bands_chlorine_and_screening() -> None:
    assert recovery_room.in_band("sauna", 800) is True
    assert recovery_room.in_band("sauna", 950) is True
    assert recovery_room.in_band("sauna", 951) is False
    assert recovery_room.in_band("cold_plunge", 79) is False
    assert recovery_room.in_band("cold_plunge", 150) is True
    assert recovery_room.chlorine_ok(10) is True
    assert recovery_room.chlorine_ok(30) is True
    assert recovery_room.chlorine_ok(31) is False
    assert recovery_room.screening_clears(False, False, False, False) is True
    assert recovery_room.screening_clears(False, False, False, True) is False


def test_recovery_plunge_needs_clear_screening_and_water_pass(
    ctx_factory: Ctx, store: Store
) -> None:
    plunge = recovery_room.add_facility(store, "PLUNGE-1", "cold_plunge", 4)
    pid = int(plunge["id"])
    assert plunge["band_tenths_c"] == [80, 150]
    assert plunge["max_minutes"] == 5
    with pytest.raises(ConflictError, match="no cleared screening"):
        recovery_room.book_session(store, pid, "Mia Member", "2027-01-10T10:00:00Z", 3, 100)
    refused = recovery_room.screen_member(
        store, "Mia Member", "2027-01-10T09:00:00Z", True, False, False, False, "Screener Sue"
    )
    assert refused["cleared"] == 0
    with pytest.raises(ConflictError, match="no cleared screening"):
        recovery_room.book_session(store, pid, "Mia Member", "2027-01-10T10:00:00Z", 3, 100)
    recovery_room.screen_member(
        store, "Cal Clear", "2027-01-10T09:00:00Z", False, False, False, False, "Screener Sue"
    )
    with pytest.raises(ConflictError, match="cap at 5 minutes"):
        recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 6, 100)
    with pytest.raises(ConflictError, match="outside its band"):
        recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 3, 160)
    session = recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 3, 100)
    assert session["fee_cents"] == 800
    recovery_room.complete_session(store, int(session["id"]), "2027-01-10T10:05:00Z")
    sauna = recovery_room.add_facility(store, "SAUNA-1", "sauna", 8)
    with pytest.raises(ConflictError, match="only the cold plunge"):
        recovery_room.test_water(store, int(sauna["id"]), "2027-01-10T11:00:00Z", 20, "Tester Tess")
    failed = recovery_room.test_water(store, pid, "2027-01-10T11:00:00Z", 45, "Tester Tess")
    assert failed["passed"] == 0
    assert store.get("recovery_facilities", pid)["status"] == "closed_water"
    recovery_room.test_water(store, pid, "2027-01-10T12:00:00Z", 20, "Tester Tess")
    assert store.get("recovery_facilities", pid)["status"] == "open"
    summary = recovery_room.recovery_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["fees_cents"] == 800
    assert summary["screenings_refused"] == 1
    assert summary["water_failures"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "recovery screen")
    require_permission(ctx_factory("operator").actor, "recovery book")


def test_boot_oven_recipes_cooldown_and_punch_limit() -> None:
    assert boot_oven.bake_recipe("carbon") == (800, 6)
    assert boot_oven.bake_recipe("leather") == (700, 12)
    with pytest.raises(ValidationError, match="material must be one of"):
        boot_oven.bake_recipe("plastic")
    assert boot_oven.ready_at("2027-01-10T10:00:00Z") == "2027-01-10T10:15:00Z"
    assert boot_oven.punch_ok("ankle_bone", 5) is True
    assert boot_oven.punch_ok("ankle_bone", 6) is False
    with pytest.raises(ValidationError, match="spot must be one of"):
        boot_oven.punch_ok("shin", 3)


def test_boot_bake_limit_oven_ceiling_and_fit_after_cooldown(
    ctx_factory: Ctx, store: Store
) -> None:
    oven = boot_oven.add_oven(store, "OVEN-1", 850)
    oid = int(oven["id"])
    with pytest.raises(ConflictError, match="cannot reach 900"):
        boot_oven.bake_boots(store, oid, "Cal Customer", "thermoplastic", 1, "2027-01-10T10:00:00Z")
    with pytest.raises(ConflictError, match="passes the 3-bake"):
        boot_oven.bake_boots(store, oid, "Cal Customer", "carbon", 4, "2027-01-10T10:00:00Z")
    bake = boot_oven.bake_boots(store, oid, "Cal Customer", "carbon", 3, "2027-01-10T10:00:00Z")
    assert bake["temp_tenths_c"] == 800
    assert bake["minutes"] == 6
    assert bake["fee_cents"] == 2500
    assert bake["ready_at"] == "2027-01-10T10:15:00Z"
    assert bake["bakes_remaining"] == 0
    with pytest.raises(ConflictError, match="boots cool until"):
        boot_oven.fit_boots(store, int(bake["id"]), "2027-01-10T10:14:00Z")
    fitted = boot_oven.fit_boots(store, int(bake["id"]), "2027-01-10T10:15:00Z")
    assert fitted["status"] == "fitted"
    with pytest.raises(ConflictError, match="passes the 5 mm"):
        boot_oven.punch_boot(store, "Cal Customer", "forefoot", 6, "2027-01-10T11:00:00Z")
    punch = boot_oven.punch_boot(store, "Cal Customer", "forefoot", 5, "2027-01-10T11:00:00Z")
    assert punch["fee_cents"] == 1200
    summary = boot_oven.oven_summary(store, JAN, FEB)
    assert summary["bakes"] == 1
    assert summary["bake_fees_cents"] == 2500
    assert summary["punches"] == 1
    assert summary["punch_fees_cents"] == 1200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "bootoven summary")
    require_permission(ctx_factory("viewer").actor, "bootoven ovens")


def test_stretcher_load_margin_drill_and_due_date() -> None:
    assert stretcher.load_margin_kg(250, 90, 10) == 150
    assert stretcher.load_margin_kg(150, 145, 10) == -5
    assert stretcher.drill_verdict(240) == "inside_target"
    assert stretcher.drill_verdict(241) == "training_action"
    with pytest.raises(ValidationError, match="between 1 and 3600"):
        stretcher.drill_verdict(0)
    assert stretcher.next_drill_due("2027-01-10T09:00:00Z") == "2027-04-10T09:00:00Z"


def test_stretcher_strap_sidelining_overload_and_decon(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ConflictError, match="at least 4 straps"):
        stretcher.add_board(store, "BOARD-0", "spine_board", 250, 3)
    board = stretcher.add_board(store, "BOARD-1", "spine_board", 150, 5)
    bid = int(board["id"])
    failed = stretcher.inspect_board(store, bid, "2027-01-10T09:00:00Z", 4, True, "Inspector Ina")
    assert failed["passed"] == 0
    assert failed["straps_required"] == 5
    assert store.get("stretcher_boards", bid)["status"] == "sidelined"
    stretcher.inspect_board(store, bid, "2027-01-10T10:00:00Z", 5, True, "Inspector Ina")
    assert store.get("stretcher_boards", bid)["status"] == "ready"
    with pytest.raises(ConflictError, match="rating by 5 kg"):
        stretcher.deploy_board(store, bid, "Casualty Cal", 145, 10, "2027-01-16T20:00:00Z", "none")
    deployed = stretcher.deploy_board(
        store, bid, "Casualty Cal", 90, 10, "2027-01-16T20:00:00Z", "blood"
    )
    assert deployed["load_margin_kg"] == 50
    assert store.get("stretcher_boards", bid)["status"] == "decontaminating"
    with pytest.raises(ConflictError, match="under the 10 minute floor"):
        stretcher.decontaminate(store, bid, "2027-01-16T21:00:00Z", "chlorine_1000ppm", 9)
    stretcher.decontaminate(store, bid, "2027-01-16T21:00:00Z", "chlorine_1000ppm", 10)
    assert store.get("stretcher_boards", bid)["status"] == "ready"
    drill = stretcher.record_drill(store, bid, "2027-01-17T09:00:00Z", 300, "Crew A")
    assert drill["verdict"] == "training_action"
    assert drill["next_drill_due_at"] == "2027-04-17T09:00:00Z"
    summary = stretcher.stretcher_summary(store, JAN, FEB)
    assert summary["inspection_failures"] == 1
    assert summary["contaminated_deployments"] == 1
    assert summary["drills_over_target"] == 1
    assert summary["decontaminations"] == 1
    assert summary["boards_ready"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "stretchers deploy")
    require_permission(ctx_factory("viewer").actor, "stretchers boards")


def test_neck_guard_levels_abrasion_and_overdue() -> None:
    assert neck_guards.required_level("neck", "adult") == 3
    assert neck_guards.required_level("neck", "youth") == 4
    assert neck_guards.required_level("wrist", "youth") == 2
    assert neck_guards.inspection_passes(False, 20) is True
    assert neck_guards.inspection_passes(False, 21) is False
    assert neck_guards.inspection_passes(True, 0) is False
    assert neck_guards.overdue_days("2027-01-10T09:00:00Z", "2027-01-10T09:00:00Z") == 0
    assert neck_guards.overdue_days("2027-01-10T09:00:00Z", "2027-01-13T10:00:00Z") == 3


def test_neck_guard_youth_level_quarantine_and_lost_charge(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="need cut level 3"):
        neck_guards.register_guard(store, "NG-0", "neck", "youth", 2, 3000)
    guard = neck_guards.register_guard(store, "NG-1", "neck", "youth", 3, 3000)
    gid = int(guard["id"])
    with pytest.raises(ConflictError, match="under the level 4"):
        neck_guards.issue_guard(
            store,
            gid,
            "Young Player",
            "U14",
            "youth",
            "2027-01-10T09:00:00Z",
            "2027-01-17T09:00:00Z",
        )
    issue = neck_guards.issue_guard(
        store,
        gid,
        "Adult Player",
        "Seniors",
        "adult",
        "2027-01-10T09:00:00Z",
        "2027-01-17T09:00:00Z",
    )
    assert issue["cut_level"] == 3
    returned = neck_guards.return_guard(store, int(issue["id"]), "2027-01-20T09:00:00Z")
    assert returned["overdue_days"] == 3
    failed = neck_guards.inspect_guard(
        store, gid, "2027-01-20T10:00:00Z", "Inspector Ina", False, 25
    )
    assert failed["passed"] == 0
    assert failed["guard_status"] == "quarantined"
    with pytest.raises(ConflictError, match="is quarantined"):
        neck_guards.issue_guard(
            store,
            gid,
            "Adult Player",
            "Seniors",
            "adult",
            "2027-01-21T09:00:00Z",
            "2027-01-28T09:00:00Z",
        )
    order = neck_guards.order_replacement(store, gid, "2027-01-21T09:00:00Z", "GuardCo", 3200)
    with pytest.raises(ValidationError, match="before ordered_at"):
        neck_guards.receive_replacement(store, int(order["id"]), "2027-01-20T09:00:00Z")
    neck_guards.receive_replacement(store, int(order["id"]), "2027-01-25T09:00:00Z")
    assert store.get("neck_guards", gid)["status"] == "retired"
    wrist = neck_guards.register_guard(store, "WG-1", "wrist", "adult_m", 2, 2000)
    wrist_issue = neck_guards.issue_guard(
        store,
        int(wrist["id"]),
        "Adult Player",
        "Seniors",
        "adult",
        "2027-01-10T09:00:00Z",
        "2027-01-17T09:00:00Z",
    )
    lost = neck_guards.mark_lost(store, int(wrist_issue["id"]), "2027-01-18T09:00:00Z")
    assert lost["charge_cents"] == 4500
    summary = neck_guards.guard_summary(store, JAN, FEB)
    assert summary["issues"] == 2
    assert summary["lost_charge_cents"] == 4500
    assert summary["inspections_failed"] == 1
    assert summary["order_cost_cents"] == 3200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "neckguards issues")
    require_permission(ctx_factory("viewer").actor, "neckguards guards")


def test_hydration_flush_and_filter_boundaries() -> None:
    assert hydration_stations.flush_passes(2, 250) is True
    assert hydration_stations.flush_passes(2, 251) is False
    assert hydration_stations.flush_passes(1, 100) is False
    assert hydration_stations.filter_due(5000, 5000) is True
    assert hydration_stations.filter_due(4999, 5000) is False


def test_hydration_meter_filter_due_flush_and_change(ctx_factory: Ctx, store: Store) -> None:
    station = hydration_stations.register_station(
        store, "HYD-1", "bottle_refill", "concourse", 5000
    )
    sid = int(station["id"])
    first = hydration_stations.record_reading(
        store, sid, "2027-01-10T09:00:00Z", 3200, "operator-one"
    )
    assert first["dispensed_litres"] == 3200
    assert first["litres_since_filter"] == 3200
    with pytest.raises(ConflictError, match="meters do not run backwards"):
        hydration_stations.record_reading(store, sid, "2027-01-11T09:00:00Z", 3100, "operator-one")
    due = hydration_stations.record_reading(
        store, sid, "2027-01-17T09:00:00Z", 5000, "operator-one"
    )
    assert due["dispensed_litres"] == 1800
    assert store.get("hydration_stations", sid)["status"] == "filter_due"
    position = hydration_stations.station_position(store, sid)
    assert position["filter_litres_left"] == 0
    warm = hydration_stations.flush_station(
        store, sid, "2027-01-17T10:00:00Z", 3, 280, "operator-one"
    )
    assert warm["passed"] == 0
    assert warm["station_status"] == "out_of_service"
    # A passing flush returns it to filter-due, not straight to service.
    flushed = hydration_stations.flush_station(
        store, sid, "2027-01-17T11:00:00Z", 3, 180, "operator-one"
    )
    assert flushed["station_status"] == "filter_due"
    hydration_stations.change_filter(
        store, sid, "2027-01-18T09:00:00Z", "carbon_block", 6500, "operator-one"
    )
    assert store.get("hydration_stations", sid)["status"] == "in_service"
    assert hydration_stations.station_position(store, sid)["litres_since_filter"] == 0
    summary = hydration_stations.hydration_summary(store, JAN, FEB)
    assert summary["litres_dispensed"] == 5000
    assert summary["flushes_failed"] == 1
    assert summary["filter_cost_cents"] == 6500
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "hydration filter-change")
    require_permission(ctx_factory("viewer").actor, "hydration position")
