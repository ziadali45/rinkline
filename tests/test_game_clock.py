"""Game clock: drift levels, horn bounds, and clearance.
Game-clock tests, split verbatim from the grouped cycle file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import game_clock
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def clock(ctx: Ctx, code: str = "CLK-1") -> Record:
    return game_clock.add_clock(
        ctx("manager"), {"code": code, "sheet_label": "Main", "display_digits": "4"}
    )


def test_clock_levels_drift_and_horn_bounds() -> None:
    assert game_clock.period_seconds("senior") == 1200
    assert game_clock.period_seconds("junior") == 900
    assert game_clock.period_seconds("youth") == 720
    assert game_clock.period_seconds("mini") == 600
    with pytest.raises(ValidationError, match="level must be one of"):
        game_clock.period_seconds("pro")
    assert game_clock.sync_ok(500) is True
    assert game_clock.sync_ok(-501) is False
    assert game_clock.horn_ok(85) is True
    assert game_clock.horn_ok(84) is False
    with pytest.raises(ValidationError, match="decibels must be 0-140"):
        game_clock.horn_ok(141)


def test_clock_clearance_names_the_reason(ctx_factory: Ctx, store: Store) -> None:
    row = clock(ctx_factory)
    at = datetime(2027, 1, 10, 18, tzinfo=UTC)
    assert game_clock.clock_clearance(store, int(row["id"]), at)["reason"] == (
        "no sync check recorded"
    )
    failed = game_clock.sync(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "checked_at": "2027-01-10T17:00:00Z",
            "drift_ms": "750",
            "checker_name": "operator-one",
        },
    )
    assert failed["passed"] == 0
    assert failed["valid_until"] == "2027-01-17T17:00:00Z"
    refused = game_clock.clock_clearance(store, int(row["id"]), at)
    assert refused["cleared"] is False
    assert "latest sync check failed" in str(refused["reason"])
    game_clock.record_sync(store, int(row["id"]), "2027-01-10T17:30:00Z", 120, "operator-one")
    cleared = game_clock.clock_clearance(store, int(row["id"]), at)
    assert cleared["cleared"] is True
    assert cleared["latest_drift_ms"] == 120
    stale = game_clock.clock_clearance(store, int(row["id"]), datetime(2027, 1, 20, 18, tzinfo=UTC))
    assert stale["cleared"] is False
    assert "is stale" in str(stale["reason"])


def test_period_variance_and_horn_sidelining(ctx_factory: Ctx, store: Store) -> None:
    row = clock(ctx_factory)
    period = game_clock.period(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "game_label": "U16 final",
            "level": "junior",
            "period_number": "2",
            "played_seconds": "905",
            "stoppages": "11",
            "stoppage_seconds": "240",
            "recorded_at": "2027-01-10T19:00:00Z",
        },
    )
    assert period["regulation_seconds"] == 900
    assert period["variance_seconds"] == 5
    assert period["within_tolerance"] is True
    quiet = game_clock.horn(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "tested_at": "2027-01-10T20:00:00Z",
            "decibels": "80",
            "tester_name": "operator-one",
        },
    )
    assert quiet["passed"] == 0
    assert quiet["clock_status"] == "out_of_service"
    loud = game_clock.record_horn_test(
        store, int(row["id"]), "2027-01-11T09:00:00Z", 92, "operator-one"
    )
    assert loud["clock_status"] == "in_service"
    report = game_clock.clock_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["periods"] == 1
    assert report["stoppages"] == 11
    assert report["stoppage_seconds"] == 240
    assert report["horn_tests"] == 2
    assert report["horn_failed"] == 1
    assert report["clocks_in_service"] == 1
    for command in ("gameclock clock-add", "gameclock summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "gameclock clearance")
    require_permission(ctx_factory("operator").actor, "gameclock sync")
