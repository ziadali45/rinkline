"""Fire safety: pass bands, quarantine, clearing, service due."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import fire_safety
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def asset(ctx: Ctx, code: str = "EXT-1", kind: str = "extinguisher") -> Record:
    return fire_safety.add_asset(
        ctx("manager"),
        {
            "code": code,
            "kind": kind,
            "location": "Lobby",
            "installed_at": "2026-01-15T00:00:00Z",
            "service_interval_days": "365",
        },
    )


def check(ctx: Ctx, item: Record, reading: str, at: str = "2027-01-10T09:00:00Z") -> Record:
    return fire_safety.check(
        ctx("operator"),
        {"asset_id": str(item["id"]), "checked_at": at, "reading_value": reading},
    )


def test_pass_bands_exact_per_kind() -> None:
    assert fire_safety.result_for("extinguisher", 10.0) == "pass"
    assert fire_safety.result_for("extinguisher", 15.0) == "pass"
    assert fire_safety.result_for("extinguisher", 9.9) == "fail"
    assert fire_safety.result_for("extinguisher", 15.1) == "fail"
    assert fire_safety.result_for("alarm", 65.0) == "pass"
    assert fire_safety.result_for("alarm", 64.9) == "fail"
    assert fire_safety.result_for("emergency_light", 180.0) == "pass"
    assert fire_safety.result_for("emergency_light", 179.0) == "fail"
    with pytest.raises(ValidationError, match="must be 0-30"):
        fire_safety.result_for("extinguisher", 31.0)
    with pytest.raises(ValidationError, match="kind must be one of"):
        fire_safety.result_for("sprinkler", 5.0)


def test_failing_check_quarantines_and_clear_needs_later_pass(ctx_factory: Ctx) -> None:
    item = asset(ctx_factory)
    failed = check(ctx_factory, item, "8.0")
    assert failed["result"] == "fail"
    assert failed["status"] == "action_required"
    assert failed["asset_status"] == "quarantined"
    assert failed["checker_name"] == "operator-one"
    alerts = fire_safety.alerts(ctx_factory("viewer"), {})
    assert [row["id"] for row in alerts] == [failed["id"]]
    with pytest.raises(ConflictError, match="no passing check"):
        fire_safety.clear(
            ctx_factory("manager"), {"id": str(failed["id"]), "at": "2027-01-11T09:00:00Z"}
        )
    passed = check(ctx_factory, item, "12.5", at="2027-01-12T09:00:00Z")
    assert passed["result"] == "pass"
    cleared = fire_safety.clear(
        ctx_factory("manager"), {"id": str(failed["id"]), "at": "2027-01-12T10:00:00Z"}
    )
    assert cleared["status"] == "cleared"
    assert cleared["asset_status"] == "in_service"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "fire clear")
    require_permission(ctx_factory("viewer").actor, "fire alerts")


def test_service_due_from_installation_then_last_service(ctx_factory: Ctx) -> None:
    item = asset(ctx_factory)
    assert fire_safety.service_due_at(item) == "2027-01-15T00:00:00Z"
    due = fire_safety.due(ctx_factory("viewer"), {"at": "2027-01-20T00:00:00Z", "days": "0"})
    assert [row["code"] for row in due] == ["EXT-1"]
    assert due[0]["overdue"] is True
    serviced = fire_safety.record_service(
        ctx_factory("operator"), {"id": str(item["id"]), "at": "2027-01-20T09:00:00Z"}
    )
    assert serviced["service_due_at"] == "2028-01-20T09:00:00Z"
    with pytest.raises(ValidationError, match="before the previous service"):
        fire_safety.record_service(
            ctx_factory("operator"), {"id": str(item["id"]), "at": "2027-01-19T09:00:00Z"}
        )
    not_due = fire_safety.due(ctx_factory("viewer"), {"at": "2027-01-21T00:00:00Z", "days": "30"})
    assert not_due == []


def test_retired_asset_not_checked_and_interval_bounds(ctx_factory: Ctx) -> None:
    item = asset(ctx_factory, code="ALM-1", kind="alarm")
    fire_safety.retire_asset(ctx_factory("manager"), {"id": str(item["id"])})
    with pytest.raises(ConflictError, match="is retired"):
        check(ctx_factory, item, "70")
    with pytest.raises(ValidationError, match="service_interval_days must be 30-730"):
        fire_safety.add_asset(
            ctx_factory("manager"),
            {
                "code": "EXT-2",
                "kind": "extinguisher",
                "location": "Plant",
                "installed_at": "2026-01-15T00:00:00Z",
                "service_interval_days": "10",
            },
        )
    with pytest.raises(ValidationError, match="before the asset was installed"):
        other = asset(ctx_factory, code="EXT-3")
        check(ctx_factory, other, "12", at="2025-01-01T09:00:00Z")


def test_summary_counts_by_kind(ctx_factory: Ctx) -> None:
    ext = asset(ctx_factory)
    alm = asset(ctx_factory, code="ALM-1", kind="alarm")
    check(ctx_factory, ext, "12")
    check(ctx_factory, ext, "8", at="2027-01-11T09:00:00Z")
    check(ctx_factory, alm, "70", at="2027-01-11T10:00:00Z")
    summary = fire_safety.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["checks"] == 3
    assert summary["fails"] == 1
    assert summary["pass_rate"] == round(2 / 3, 4)
    assert summary["by_kind"]["extinguisher"] == {"checks": 2, "fails": 1}
    assert summary["assets_by_status"] == {"in_service": 1, "quarantined": 1}
