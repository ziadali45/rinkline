"""Pest control: activity scores and evidence-based treatment."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import pest_control
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError

Ctx = Callable[[str], Context]


def test_activity_and_due_arithmetic() -> None:
    assert pest_control.activity_bps(3, 40) == 750
    assert pest_control.activity_bps(0, 40) == 0
    assert pest_control.check_due("2027-01-01T00:00:00Z", "kitchen") == "2027-01-29T00:00:00Z"
    assert pest_control.check_due("2027-01-01T00:00:00Z", "roof") == "2027-02-26T00:00:00Z"


def test_visit_treatment_threshold(ctx_factory: Ctx) -> None:
    pest_control.add_station(
        ctx_factory("manager"),
        {"code": "PS-1", "area": "kitchen", "location": "under counter", "target_pest": "mouse"},
    )
    quiet = pest_control.visit(
        ctx_factory("operator"),
        {
            "visited_at": "2027-03-01T08:00:00Z",
            "technician": "pest co",
            "stations_checked": "40",
            "stations_with_take": "1",
            "take_grams": "5",
            "station_codes": "PS-1",
        },
    )
    assert quiet["activity_bps"] == 250
    assert quiet["treatment_justified"] is False
    with pytest.raises(ConflictError, match="justification required"):
        pest_control.treat(
            ctx_factory("manager"),
            {
                "visit_id": str(quiet["id"]),
                "treated_at": "2027-03-01T09:00:00Z",
                "method": "baiting",
            },
        )
    treated = pest_control.treat(
        ctx_factory("manager"),
        {
            "visit_id": str(quiet["id"]),
            "treated_at": "2027-03-01T09:00:00Z",
            "method": "baiting",
            "justification": "droppings in dry store",
            "cost_cents": "12000",
        },
    )
    assert treated["cost_cents"] == 12000


def test_proofing_and_overdue(ctx_factory: Ctx) -> None:
    pest_control.add_station(
        ctx_factory("manager"),
        {"code": "PS-2", "area": "cafe", "location": "bin store", "target_pest": "rat"},
    )
    overdue = pest_control.overdue(ctx_factory("viewer"), {"at": "2027-03-01T00:00:00Z"})
    assert overdue[0]["code"] == "PS-2"
    defect = pest_control.proofing(
        ctx_factory("operator"),
        {"area": "kitchen", "defect": "gap under rear door", "found_at": "2027-03-01T08:00:00Z"},
    )
    assert defect["deadline_at"] == "2027-03-31T08:00:00Z"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "pests stations")
