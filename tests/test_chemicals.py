"""Chemicals: segregation, exact stock, dilution, spills."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import chemicals
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def chemical(
    ctx: Ctx, name: str = "descaler", hazard: str = "acid", zone: str = "zone-a"
) -> Record:
    return chemicals.add_chemical(
        ctx("manager"),
        {
            "name": name,
            "hazard_class": hazard,
            "zone": zone,
            "litres_tenths": "200",
            "concentration_pct_tenths": "500",
            "sds_ref": "SDS-1",
            "sds_review_at": "2028-01-01T00:00:00Z",
            "received_at": "2027-01-01T00:00:00Z",
            "expires_at": "2028-06-01T00:00:00Z",
        },
    )


def test_segregation_and_dilution() -> None:
    assert chemicals.compatible("acid", "alkali") is False
    assert chemicals.compatible("oxidiser", "flammable") is False
    assert chemicals.compatible("acid", "general") is True
    assert chemicals.stock_for_dilution(100, 500, 50) == 10
    assert chemicals.stock_for_dilution(95, 500, 50) == 10
    with pytest.raises(ValidationError, match="stronger"):
        chemicals.stock_for_dilution(100, 50, 50)


def test_incompatible_zone_refused(ctx_factory: Ctx) -> None:
    chemical(ctx_factory)
    with pytest.raises(ConflictError, match="cannot share zone"):
        chemical(ctx_factory, name="caustic", hazard="alkali")
    other = chemical(ctx_factory, name="caustic", hazard="alkali", zone="zone-b")
    assert other["zone"] == "zone-b"


def test_issue_spill_and_expiry(ctx_factory: Ctx) -> None:
    row = chemical(ctx_factory)
    issued = chemicals.issue(
        ctx_factory("operator"),
        {
            "chemical_id": str(row["id"]),
            "issued_at": "2027-02-01T09:00:00Z",
            "issued_to": "cleaning",
            "purpose": "descale showers",
            "litres_tenths": "35",
        },
    )
    assert issued["remaining_tenths"] == 165
    with pytest.raises(ValidationError, match="expired chemical"):
        chemicals.issue(
            ctx_factory("operator"),
            {
                "chemical_id": str(row["id"]),
                "issued_at": "2028-07-01T09:00:00Z",
                "issued_to": "cleaning",
                "purpose": "late",
                "litres_tenths": "5",
            },
        )
    spill = chemicals.spill(
        ctx_factory("operator"),
        {
            "chemical_id": str(row["id"]),
            "spilled_at": "2027-02-02T09:00:00Z",
            "litres_tenths": "15",
        },
    )
    closed = chemicals.close_spill(
        ctx_factory("manager"),
        {
            "id": str(spill["id"]),
            "closed_at": "2027-02-02T11:00:00Z",
            "cleanup": "neutralised and bagged",
        },
    )
    assert closed["status"] == "closed"
    diluted = chemicals.dilute(
        ctx_factory("operator"),
        {"chemical_id": str(row["id"]), "batch_litres_tenths": "100", "working_pct_tenths": "50"},
    )
    assert diluted["stock_needed_tenths"] == 10
    assert diluted["water_tenths"] == 90
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "chemicals stock")
