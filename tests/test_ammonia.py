"""Ammonia safety: ppm levels, calibration refusal, action trail."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ammonia
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def record(ctx: Ctx, ppm: str, **overrides: str) -> Record:
    args = {
        "plant_zone": "plant_room",
        "checked_at": "2027-01-10T08:00:00Z",
        "detector_ppm": ppm,
        "calibration_due_at": "2027-06-01T00:00:00Z",
    }
    args.update(overrides)
    return ammonia.record_check(ctx("operator"), args)


def test_level_thresholds_exact() -> None:
    assert ammonia.classify_ppm(0) == "normal"
    assert ammonia.classify_ppm(24.9) == "normal"
    assert ammonia.classify_ppm(25) == "warning"
    assert ammonia.classify_ppm(34.9) == "warning"
    assert ammonia.classify_ppm(35) == "alarm"
    assert ammonia.classify_ppm(299) == "alarm"
    assert ammonia.classify_ppm(300) == "emergency"
    with pytest.raises(ValidationError, match="detector_ppm must be"):
        ammonia.classify_ppm(-1)


def test_non_normal_opens_action_required(ctx_factory: Ctx) -> None:
    calm = record(ctx_factory, "12")
    assert calm["level"] == "normal"
    assert calm["status"] == "recorded"
    assert calm["checker_name"] == "operator-one"
    warning = record(ctx_factory, "28", plant_zone="pit", checked_at="2027-01-10T09:00:00Z")
    assert warning["level"] == "warning"
    assert warning["status"] == "action_required"


def test_expired_calibration_refuses_reading(ctx_factory: Ctx) -> None:
    with pytest.raises(ConflictError, match="calibration expired"):
        record(ctx_factory, "5", calibration_due_at="2027-01-01T00:00:00Z")


def test_clear_needs_action_and_manager(ctx_factory: Ctx) -> None:
    alarm = record(ctx_factory, "80")
    with pytest.raises(ConflictError, match="needs a recorded action"):
        ammonia.clear_check(
            ctx_factory("manager"),
            {"id": str(alarm["id"]), "at": "2027-01-10T12:00:00Z"},
        )
    ammonia.record_action(
        ctx_factory("operator"),
        {
            "check_id": str(alarm["id"]),
            "action": "evacuated",
            "acted_at": "2027-01-10T08:20:00Z",
        },
    )
    cleared = ammonia.clear_check(
        ctx_factory("manager"), {"id": str(alarm["id"]), "at": "2027-01-10T12:00:00Z"}
    )
    assert cleared["status"] == "cleared"
    assert cleared["actions_recorded"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "ammonia clear")


def test_alerts_calibration_due_and_summary(ctx_factory: Ctx) -> None:
    record(ctx_factory, "28", calibration_due_at="2027-01-20T00:00:00Z")
    record(ctx_factory, "10", plant_zone="pit", checked_at="2027-01-10T09:00:00Z")
    alerts = ammonia.alerts(ctx_factory("viewer"), {})
    assert [row["plant_zone"] for row in alerts] == ["plant_room"]
    due = ammonia.calibration_due(
        ctx_factory("viewer"), {"at": "2027-01-10T00:00:00Z", "days": "14"}
    )
    assert [row["plant_zone"] for row in due] == ["plant_room"]
    assert due[0]["days_left"] == 10
    summary = ammonia.summary(
        ctx_factory("viewer"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["checks"] == 2
    assert summary["by_level"] == {"warning": 1, "normal": 1}
    assert summary["peak_ppm_by_zone"]["plant_room"] == 28.0
    assert summary["uncleared"] == 1
