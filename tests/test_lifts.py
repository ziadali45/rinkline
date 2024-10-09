"""Lifts: examination clocks, category A stops, entrapments."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import lifts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def lift(ctx: Ctx) -> Record:
    return lifts.add_lift(
        ctx("manager"),
        {"code": "LIFT-1", "location": "lobby", "rated_load_kg": "630", "floors": "3"},
    )


def test_exam_and_release_arithmetic() -> None:
    assert lifts.exam_due("2027-01-01T00:00:00Z") == "2027-07-02T00:00:00Z"
    assert lifts.release_minutes("2027-01-01T10:00:00Z", "2027-01-01T11:15:00Z") == 75
    with pytest.raises(ValidationError, match="before alarm"):
        lifts.release_minutes("2027-01-01T11:00:00Z", "2027-01-01T10:00:00Z")


def test_category_a_stops_and_remedy_returns(ctx_factory: Ctx) -> None:
    row = lift(ctx_factory)
    lifts.examine(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "examined_at": "2027-01-05T09:00:00Z",
            "examiner": "insurer engineer",
            "verdict": "fit_with_defects",
        },
    )
    defect = lifts.defect(
        ctx_factory("manager"),
        {
            "lift_id": str(row["id"]),
            "found_at": "2027-01-05T10:00:00Z",
            "category": "a",
            "description": "door interlock fault",
        },
    )
    assert defect["lift_stopped"] is True
    current = ctx_factory("manager").store.get("lifts", int(row["id"]))
    assert current["status"] == "stopped"
    remedied = lifts.remedy(
        ctx_factory("manager"), {"id": str(defect["id"]), "remedied_at": "2027-01-06T09:00:00Z"}
    )
    assert remedied["lift_returned"] is True


def test_entrapment_load_and_permissions(ctx_factory: Ctx) -> None:
    row = lift(ctx_factory)
    entry = lifts.entrapment(
        ctx_factory("operator"),
        {
            "lift_id": str(row["id"]),
            "alarm_at": "2027-02-01T18:00:00Z",
            "released_at": "2027-02-01T19:20:00Z",
            "passengers": "4",
        },
    )
    assert entry["release_minutes"] == 80
    assert entry["over_target"] is True
    check = lifts.load_check(ctx_factory("viewer"), {"lift_id": str(row["id"]), "load_kg": "631"})
    assert check["fits"] is False
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lifts examine")
