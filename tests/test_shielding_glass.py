"""Per-slice tests for shielding_glass, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import shielding_glass
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)


def test_shielding_crack_verdicts_and_replacement_price() -> None:
    assert shielding_glass.crack_verdict(0, False) == "sound"
    assert shielding_glass.crack_verdict(150, False) == "monitor"
    assert shielding_glass.crack_verdict(151, False) == "replace"
    assert shielding_glass.crack_verdict(10, True) == "replace"
    # 24.5 m2 at 18500 cents a metre.
    assert shielding_glass.replacement_cost_cents(245) == 453_250
    assert shielding_glass.match_rated(12) is True
    assert shielding_glass.match_rated(11) is False


def test_shielding_monitor_replace_fit_and_no_repass(ctx_factory: Ctx, store: Store) -> None:
    panel = shielding_glass.register_panel(
        store, "GL-1", "goal_end", 15, 245, "2026-09-01T09:00:00Z"
    )
    pid = int(panel["id"])
    assert panel["match_rated"] is True
    assert panel["replacement_cost_cents"] == 453_250
    with pytest.raises(ValidationError, match="needs an explicit recheck_at"):
        shielding_glass.inspect_panel(
            store, pid, "2027-01-10T09:00:00Z", "Inspector Ina", 80, False, 5, None
        )
    monitored = shielding_glass.inspect_panel(
        store,
        pid,
        "2027-01-10T09:00:00Z",
        "Inspector Ina",
        80,
        False,
        45,
        "2027-02-10T09:00:00Z",
    )
    assert monitored["verdict"] == "monitor"
    assert monitored["panel_status"] == "monitored"
    assert monitored["scratch_over_limit"] is True
    position = shielding_glass.panel_position(store, pid)
    assert position["latest_verdict"] == "monitor"
    assert position["recheck_at"] == "2027-02-10T09:00:00Z"
    shielding_glass.clean_panel(store, pid, "2027-01-11T09:00:00Z", "operator-one", "water", 20)
    cracked = shielding_glass.inspect_panel(
        store, pid, "2027-02-10T09:00:00Z", "Inspector Ina", 200, False, 45, None
    )
    assert cracked["panel_status"] == "out_of_service"
    with pytest.raises(ConflictError, match="never re-passed"):
        shielding_glass.inspect_panel(
            store, pid, "2027-02-11T09:00:00Z", "Inspector Ina", 0, False, 0, None
        )
    order = shielding_glass.order_replacement(store, pid, "2027-02-12T09:00:00Z", "GlassCo")
    assert order["quoted_cents"] == 453_250
    with pytest.raises(ValidationError, match="before ordered_at"):
        shielding_glass.fit_replacement(store, int(order["id"]), "2027-02-11T09:00:00Z")
    shielding_glass.fit_replacement(store, int(order["id"]), "2027-02-20T09:00:00Z")
    assert store.get("shielding_panels", pid)["status"] == "replaced"
    summary = shielding_glass.glass_summary(store, JAN, datetime(2027, 3, 1, tzinfo=UTC))
    assert summary["inspections"] == 2
    assert summary["monitored"] == 1
    assert summary["replace_verdicts"] == 1
    assert summary["cleaning_minutes"] == 20
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "shielding order")
    require_permission(ctx_factory("viewer").actor, "shielding position")
