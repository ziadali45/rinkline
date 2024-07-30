"""Waste: contamination rejection, diversion basis points."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import waste
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def stream(ctx: Ctx, name: str = "Recycling", kind: str = "recycling") -> Record:
    return waste.add_stream(
        ctx("manager"),
        {
            "name": name,
            "kind": kind,
            "container_capacity_kg": "500",
            "collection_interval_days": "7",
            "compound_zone": "yard",
        },
    )


def collect(
    ctx: Ctx, entry_stream: Record, at: str, kg: str, contamination: str = "0", **extra: str
) -> Record:
    values = {
        "stream_id": str(entry_stream["id"]),
        "collected_at": at,
        "weight_kg": kg,
        "contamination_pct": contamination,
        "cost_cents": "1200",
    }
    values.update(extra)
    return waste.collect(ctx("operator"), values)


def test_diversion_basis_points_exact() -> None:
    assert waste.diversion_basis_points(300, 400) == 7_500
    assert waste.diversion_basis_points(1, 3) == 3_333
    assert waste.diversion_basis_points(0, 0) == 0


def test_contamination_past_limit_is_rejected(ctx_factory: Ctx) -> None:
    recycling = stream(ctx_factory)
    clean = collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "200", "10")
    assert clean["status"] == "collected"
    dirty = collect(ctx_factory, recycling, "2027-02-08T08:00:00Z", "180", "11")
    assert dirty["status"] == "rejected"


def test_container_capacity_and_hazardous_paperwork(ctx_factory: Ctx) -> None:
    recycling = stream(ctx_factory)
    with pytest.raises(ValidationError, match="exceeds the 500 kg container"):
        collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "501")
    hazardous = stream(ctx_factory, name="Oils", kind="hazardous")
    with pytest.raises(ValidationError, match="consignment_note"):
        collect(ctx_factory, hazardous, "2027-02-01T08:00:00Z", "50")
    entry = collect(
        ctx_factory,
        hazardous,
        "2027-02-01T08:00:00Z",
        "50",
        contractor_name="SafeWaste Ltd",
        consignment_note="CN-100",
    )
    assert entry["status"] == "collected"


def test_overdue_and_diversion_report(ctx_factory: Ctx) -> None:
    recycling = stream(ctx_factory)
    general = stream(ctx_factory, name="General", kind="general")
    collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "300")
    collect(ctx_factory, general, "2027-02-01T08:00:00Z", "100", "40")
    report = waste.diversion(
        ctx_factory("viewer"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["diversion_basis_points"] == 7_500
    overdue = waste.overdue(ctx_factory("viewer"), {"at": "2027-02-20T08:00:00Z"})
    assert {row["name"] for row in overdue} == {"Recycling", "General"}
    assert overdue[0]["days_overdue"] == 12


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    recycling = stream(ctx_factory)
    collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "200")
    collect(ctx_factory, recycling, "2027-02-08T08:00:00Z", "180", "25")
    report = waste.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["rejected"] == 1
    assert report["by_kind"]["recycling"]["weight_kg"] == 200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "waste stream-add")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "waste collect")
