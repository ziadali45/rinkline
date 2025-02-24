"""Game pucks and goal frames: freezer band, counts, mesh, pegs.

Tenths of a degree, exact cents, and millimetres of mesh decide
these rules, so each is asserted at its boundary with the date
the batch or net was stated.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import goal_frames, pucks
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def batch(ctx: Ctx, code: str = "PUCK-1", bought: str = "60") -> Record:
    row: Record = pucks.buy(
        ctx("manager"),
        {
            "code": code,
            "kind": "game",
            "bought": bought,
            "unit_price_cents": "350",
            "frozen_at": "2027-01-09T08:00:00Z",
        },
    )
    return row


def frame(ctx: Ctx, code: str = "GF-1") -> Record:
    row: Record = goal_frames.add(
        ctx("manager"),
        {
            "code": code,
            "sheet_label": "Main",
            "size": "senior",
            "net_installed_at": "2026-01-01T09:00:00Z",
        },
    )
    return row


def test_freezer_band_and_shortfall_are_exact() -> None:
    assert pucks.freezer_ok(-180) is True
    assert pucks.freezer_ok(-120) is True
    assert pucks.freezer_ok(-119) is False
    assert pucks.freezer_ok(-181) is False
    assert pucks.shortfall_cents(24, 21, 350) == 1050
    assert pucks.shortfall_cents(24, 24, 350) == 0
    with pytest.raises(ValidationError, match="more pucks returned"):
        pucks.shortfall_cents(24, 25, 350)
    assert pucks.freeze_ready_at("2027-01-09T08:00:00Z") == "2027-01-09T20:00:00Z"


def test_issue_return_and_refreeze_cycles(ctx_factory: Ctx, store: Store) -> None:
    row = batch(ctx_factory)
    assert row["batch_cost_cents"] == 21_000
    assert row["ready_at"] == "2027-01-09T20:00:00Z"
    with pytest.raises(ConflictError, match="not frozen through"):
        pucks.issue_pucks(store, int(row["id"]), "Reds v Blues", 24, "2027-01-09T12:00:00Z")
    with pytest.raises(ConflictError, match="cannot issue 61"):
        pucks.issue_pucks(store, int(row["id"]), "Reds v Blues", 61, "2027-01-10T18:00:00Z")
    issue = pucks.issue(
        ctx_factory("operator"),
        {
            "batch_id": str(row["id"]),
            "game_label": "Reds v Blues",
            "issued": "24",
            "issued_at": "2027-01-10T18:00:00Z",
        },
    )
    assert issue["on_hand_after"] == 36
    returned = pucks.return_(
        ctx_factory("operator"),
        {"id": str(issue["id"]), "returned": "21", "returned_at": "2027-01-10T21:00:00Z"},
    )
    assert returned["missing"] == 3
    assert returned["shortfall_cents"] == 1050
    assert returned["batch_status"] == "frozen"
    stored = store.get("puck_batches", int(row["id"]))
    assert stored["on_hand"] == 57
    assert stored["refreeze_cycles"] == 1


def test_fourth_refreeze_makes_batch_practice_only(ctx_factory: Ctx, store: Store) -> None:
    row = batch(ctx_factory, bought="10")
    store.update("puck_batches", int(row["id"]), {"refreeze_cycles": 3})
    issue = pucks.issue_pucks(store, int(row["id"]), "Final", 10, "2027-01-10T18:00:00Z")
    returned = pucks.return_pucks(store, int(issue["id"]), 10, "2027-01-10T21:00:00Z")
    assert returned["batch_status"] == "practice_only"
    with pytest.raises(ConflictError, match="is practice_only"):
        pucks.issue_pucks(store, int(row["id"]), "Next game", 5, "2027-01-12T18:00:00Z")


def test_cull_freezer_clearance_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = batch(ctx_factory)
    culled = pucks.cull(
        ctx_factory("operator"),
        {
            "batch_id": str(row["id"]),
            "culled": "4",
            "reason": "cracked",
            "culled_at": "2027-01-11T09:00:00Z",
        },
    )
    assert culled["on_hand_after"] == 56
    warm = pucks.check(
        ctx_factory("operator"),
        {
            "checked_at": "2027-01-11T10:00:00Z",
            "temp_tenths_c": "-100",
            "checker_name": "operator-one",
        },
    )
    assert warm["passed"] == 0
    refused = pucks.freezer_clearance(store, datetime(2027, 1, 11, 18, tzinfo=UTC))
    assert refused["cleared"] is False
    assert "outside the band" in str(refused["reason"])
    pucks.record_freezer_check(store, "2027-01-11T17:00:00Z", -160, "operator-one")
    cleared = pucks.freezer_clearance(store, datetime(2027, 1, 11, 18, tzinfo=UTC))
    assert cleared["cleared"] is True
    assert cleared["latest_temp_tenths_c"] == -160
    stale = pucks.freezer_clearance(store, datetime(2027, 1, 13, 18, tzinfo=UTC))
    assert stale["cleared"] is False
    report = pucks.pucks_summary(store, JAN, MAR)
    assert report["culled"] == 4
    assert report["culls_by_reason"]["cracked"] == 4
    assert report["freezer_checks"] == 2
    assert report["freezer_checks_failed"] == 1
    assert report["on_hand"] == 56
    for command in ("pucks buy", "pucks summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "pucks clearance")
    require_permission(ctx_factory("operator").actor, "pucks issue")


def test_frame_area_mesh_and_peg_rules() -> None:
    assert goal_frames.frame_area_cm2("senior") == 22_326
    assert goal_frames.frame_area_cm2("mini") == 10_800
    with pytest.raises(ValidationError, match="size must be one of"):
        goal_frames.frame_area_cm2("huge")
    assert goal_frames.inspection_passes(45, "flexible", True) is True
    assert goal_frames.inspection_passes(46, "flexible", True) is False
    assert goal_frames.inspection_passes(40, "rigid", True) is False
    assert goal_frames.inspection_passes(40, "breakaway", False) is False
    assert goal_frames.net_due_at("2026-01-01T09:00:00Z") == "2027-06-25T09:00:00Z"


def test_inspection_sidelines_and_returns_frame(ctx_factory: Ctx, store: Store) -> None:
    row = frame(ctx_factory)
    assert row["mouth_area_cm2"] == 22_326
    assert row["net_due_at"] == "2027-06-25T09:00:00Z"
    failed = goal_frames.inspect(
        ctx_factory("operator"),
        {
            "frame_id": str(row["id"]),
            "inspected_at": "2027-01-10T17:00:00Z",
            "mesh_mm": "52",
            "peg_kind": "flexible",
            "padding_ok": "true",
            "inspector_name": "operator-one",
        },
    )
    assert failed["passed"] == 0
    assert failed["frame_status"] == "out_of_service"
    with pytest.raises(ConflictError, match="is out_of_service"):
        goal_frames.record_displacement(
            store, int(row["id"]), "Reds v Blues", 1, "2027-01-10T19:00:00Z", True
        )
    passed = goal_frames.inspect_frame(
        store, int(row["id"]), "2027-01-11T09:00:00Z", 40, "breakaway", True, "operator-one"
    )
    assert passed["frame_status"] == "in_service"


def test_displacements_flag_peg_set_and_net_due(ctx_factory: Ctx, store: Store) -> None:
    row = frame(ctx_factory)
    for period in (1, 2):
        event = goal_frames.record_displacement(
            store, int(row["id"]), "Reds v Blues", period, "2027-01-10T19:00:00Z", True
        )
        assert event["peg_set_flagged"] is False
    third = goal_frames.displacement(
        ctx_factory("operator"),
        {
            "frame_id": str(row["id"]),
            "game_label": "Reds v Blues",
            "period_number": "3",
            "occurred_at": "2027-01-10T20:00:00Z",
            "play_stopped": "true",
        },
    )
    assert third["displacements_in_game"] == 3
    assert third["peg_set_flagged"] is True
    assert goal_frames.nets_due(store, datetime(2027, 6, 28, tzinfo=UTC)) == []
    due = goal_frames.nets_due(store, datetime(2027, 7, 10, tzinfo=UTC))
    assert due[0]["code"] == "GF-1"
    assert due[0]["days_overdue"] == 14
    replaced = goal_frames.net_replace(
        ctx_factory("manager"),
        {
            "frame_id": str(row["id"]),
            "replaced_at": "2027-01-20T09:00:00Z",
            "cost_cents": "18000",
            "fitter_name": "manager-one",
        },
    )
    assert replaced["net_due_at"] == "2028-07-13T09:00:00Z"
    report = goal_frames.goal_frames_summary(store, JAN, MAR)
    assert report["displacements"] == 3
    assert report["play_stopped"] == 3
    assert report["nets_replaced"] == 1
    assert report["net_cost_cents"] == 18_000
    assert report["frames_by_size"]["senior"] == 1
    for command in ("goalframes frame-add", "goalframes nets-due", "goalframes summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "goalframes frames")
    require_permission(ctx_factory("operator").actor, "goalframes inspect")
