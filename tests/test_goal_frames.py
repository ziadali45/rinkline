"""Goal frames: mesh, pegs, inspections, and nets due.
Goal-frame tests, split verbatim from the grouped pucks file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import goal_frames
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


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
    report = goal_frames.goal_frames_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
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
