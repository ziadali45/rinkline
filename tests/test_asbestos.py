"""Asbestos: computed risk, reinspection clocks, removal."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import asbestos
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def material(ctx: Ctx) -> Record:
    return asbestos.add_material(
        ctx("manager"),
        {
            "location": "plant room ceiling",
            "material_type": "insulating_board",
            "extent_m2_tenths": "450",
            "condition": "damaged",
            "accessibility": "routine",
            "identified_at": "2027-01-10T09:00:00Z",
        },
    )


def test_risk_score_and_bands() -> None:
    assert asbestos.risk_score("insulating_board", "damaged", "routine") == 11
    assert asbestos.risk_band(11) == "high"
    assert asbestos.risk_band(10) == "medium"
    assert asbestos.risk_band(6) == "low"
    assert asbestos.reinspection_due("2027-01-10T09:00:00Z", 11) == "2027-07-09T09:00:00Z"
    assert asbestos.reinspection_due("2027-01-10T09:00:00Z", 3) == "2028-12-30T09:00:00Z"


def test_register_inspect_and_due(ctx_factory: Ctx) -> None:
    row = material(ctx_factory)
    assert row["risk_band"] == "high"
    due = asbestos.due(ctx_factory("manager"), {"at": "2027-08-01T00:00:00Z"})
    assert [item["location"] for item in due] == ["plant room ceiling"]
    entry = asbestos.inspect(
        ctx_factory("manager"),
        {
            "material_id": str(row["id"]),
            "inspected_at": "2027-07-01T09:00:00Z",
            "inspector": "surveyor",
            "condition": "good",
        },
    )
    assert entry["risk_score"] == 8
    assert entry["risk_band"] == "medium"


def test_removal_and_board_summary(ctx_factory: Ctx) -> None:
    row = material(ctx_factory)
    asbestos.remove(
        ctx_factory("manager"),
        {
            "material_id": str(row["id"]),
            "removed_at": "2027-02-01T09:00:00Z",
            "contractor_ref": "LIC-441",
            "waste_note_ref": "WN-9",
            "cost_cents": "250000",
        },
    )
    report = asbestos.summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-12-31T00:00:00Z"}
    )
    assert report["removed"] == 1
    assert report["removal_cost_cents"] == 250000
    assert "plant room" not in str(report)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "asbestos materials")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "asbestos summary")
