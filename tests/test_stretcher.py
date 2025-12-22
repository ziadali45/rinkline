"""Per-slice tests for stretcher, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import stretcher
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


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
