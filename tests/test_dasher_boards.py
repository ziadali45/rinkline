"""Dasher boards: worst-of-three grade, impact bursts."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import dasher_boards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def panel(ctx: Ctx, code: str = "P1", position: str = "straight") -> Record:
    values = {
        "code": code,
        "position": position,
        "material": "hdpe",
        "height_mm": "1070",
        "installed_at": "2025-01-01T00:00:00Z",
    }
    if position == "gate":
        values["latch_kind"] = "spring"
    return dasher_boards.add_panel(ctx("manager"), values)


def inspect(
    ctx: Ctx, entry_panel: Record, at: str, face: str, acrylic: str, fixings: str
) -> Record:
    return dasher_boards.inspect(
        ctx("operator"),
        {
            "panel_id": str(entry_panel["id"]),
            "inspected_at": at,
            "face_score": face,
            "acrylic_score": acrylic,
            "fixings_score": fixings,
            "inspector_name": "Ivy Inspect",
        },
    )


def test_grade_is_worst_of_three() -> None:
    assert dasher_boards.panel_grade(5, 1, 5) == 1
    assert dasher_boards.panel_grade(4, 4, 3) == 3
    with pytest.raises(ValidationError, match="scores run 0-5"):
        dasher_boards.panel_grade(6, 4, 4)


def test_gate_latch_and_height_rules(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="declare its latch_kind"):
        dasher_boards.add_panel(
            ctx_factory("manager"),
            {
                "code": "G1",
                "position": "gate",
                "material": "hdpe",
                "height_mm": "1070",
                "installed_at": "2025-01-01T00:00:00Z",
            },
        )
    with pytest.raises(ValidationError, match="900-1300 mm"):
        dasher_boards.add_panel(
            ctx_factory("manager"),
            {
                "code": "P9",
                "position": "straight",
                "material": "hdpe",
                "height_mm": "800",
                "installed_at": "2025-01-01T00:00:00Z",
            },
        )
    assert panel(ctx_factory, code="G2", position="gate")["latch_kind"] == "spring"


def test_low_grade_takes_panel_out_until_fresh_pass(ctx_factory: Ctx) -> None:
    entry_panel = panel(ctx_factory)
    entry = inspect(ctx_factory, entry_panel, "2027-02-01T09:00:00Z", "5", "1", "5")
    assert entry["grade"] == 1
    with pytest.raises(ConflictError, match="grading 3"):
        dasher_boards.return_to_service(
            ctx_factory("manager"), {"id": str(entry_panel["id"]), "at": "2027-02-02T09:00:00Z"}
        )
    inspect(ctx_factory, entry_panel, "2027-02-03T09:00:00Z", "4", "4", "4")
    back = dasher_boards.return_to_service(
        ctx_factory("manager"), {"id": str(entry_panel["id"]), "at": "2027-02-04T09:00:00Z"}
    )
    assert back["status"] == "in_service"


def test_impact_burst_forces_inspection_due(ctx_factory: Ctx) -> None:
    entry_panel = panel(ctx_factory)
    inspect(ctx_factory, entry_panel, "2027-02-01T09:00:00Z", "5", "5", "5")
    for day in ("05", "10", "15"):
        dasher_boards.log_impact(
            ctx_factory("operator"),
            {
                "panel_id": str(entry_panel["id"]),
                "hit_at": f"2027-02-{day}T20:00:00Z",
                "speed_band": "fast",
                "description": "checked into boards",
            },
        )
    due = dasher_boards.due(ctx_factory("viewer"), {"at": "2027-02-20T09:00:00Z"})
    assert due[0]["reasons"] == ["impact_burst"]


def test_replacement_plan_and_permissions(ctx_factory: Ctx) -> None:
    entry_panel = panel(ctx_factory)
    inspect(ctx_factory, entry_panel, "2027-02-01T09:00:00Z", "2", "4", "4")
    plan = dasher_boards.replacement_plan(ctx_factory("manager"), {"at": "2027-02-02T09:00:00Z"})
    assert plan[0]["last_grade"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "panels return")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "panels inspect")
