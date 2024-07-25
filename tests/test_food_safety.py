"""Food safety: tenth-degree bands, breach quarantine."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import food_safety
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def point(ctx: Ctx, code: str = "FRIDGE1", kind: str = "chiller") -> Record:
    return food_safety.add_point(
        ctx("manager"),
        {
            "code": code,
            "kind": kind,
            "location": "concessions",
            "probe_calibrated_at": "2027-01-01T00:00:00Z",
            "calibration_interval_days": "90",
        },
    )


def record(ctx: Ctx, entry_point: Record, at: str, tenths: str, action: str = "") -> Record:
    values = {
        "point_id": str(entry_point["id"]),
        "read_at": at,
        "temp_tenths_c": tenths,
        "reader_name": "Fay Food",
    }
    if action:
        values["corrective_action"] = action
    return food_safety.record(ctx("operator"), values)


def test_bands_are_exact_in_tenths() -> None:
    assert food_safety.in_band("chiller", 50)
    assert not food_safety.in_band("chiller", 51)
    assert food_safety.in_band("freezer", -180)
    assert not food_safety.in_band("freezer", -179)
    assert food_safety.in_band("hot_hold", 630)
    assert not food_safety.in_band("hot_hold", 629)


def test_breach_needs_corrective_action(ctx_factory: Ctx) -> None:
    fridge = point(ctx_factory)
    with pytest.raises(ValidationError, match="corrective_action"):
        record(ctx_factory, fridge, "2027-02-01T09:00:00Z", "72")
    breach = record(ctx_factory, fridge, "2027-02-01T09:00:00Z", "72", "moved stock")
    assert breach["breach"] == 1
    clean = record(ctx_factory, fridge, "2027-02-01T12:00:00Z", "38")
    assert clean["breach"] == 0


def test_three_breaches_in_a_week_quarantine(ctx_factory: Ctx) -> None:
    fridge = point(ctx_factory)
    for day in ("01", "03", "05"):
        record(ctx_factory, fridge, f"2027-02-{day}T09:00:00Z", "80", "called engineer")
    latest = food_safety.latest(ctx_factory("viewer"), {"at": "2027-02-06T09:00:00Z"})
    assert latest[0]["status"] == "quarantined"
    with pytest.raises(ConflictError, match="is quarantined"):
        record(ctx_factory, fridge, "2027-02-06T10:00:00Z", "40")
    released = food_safety.release(
        ctx_factory("manager"), {"id": str(fridge["id"]), "at": "2027-02-07T09:00:00Z"}
    )
    assert released["status"] == "in_service"


def test_probe_overdue_flags_reading(ctx_factory: Ctx) -> None:
    fridge = point(ctx_factory)
    entry = record(ctx_factory, fridge, "2027-05-01T09:00:00Z", "40")
    assert entry["probe_overdue"] == 1
    due = food_safety.calibration_due(ctx_factory("viewer"), {"at": "2027-05-01T09:00:00Z"})
    assert due[0]["code"] == "FRIDGE1"
    food_safety.calibrate(
        ctx_factory("operator"),
        {
            "id": str(fridge["id"]),
            "at": "2027-05-02T09:00:00Z",
            "probe_calibrated_at": "2027-05-02T08:00:00Z",
        },
    )
    assert food_safety.calibration_due(ctx_factory("viewer"), {"at": "2027-05-03T09:00:00Z"}) == []


def test_breach_report_and_permissions(ctx_factory: Ctx) -> None:
    fridge = point(ctx_factory)
    record(ctx_factory, fridge, "2027-02-01T09:00:00Z", "72", "moved stock")
    rows = food_safety.breaches(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert rows[0]["point_code"] == "FRIDGE1"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "foodsafety release")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "foodsafety record")
