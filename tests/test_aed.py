"""AED: three readiness clocks, deployment restock, oxygen."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import aed
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def unit(ctx: Ctx, code: str = "AED1") -> Record:
    return aed.add_unit(
        ctx("manager"),
        {
            "code": code,
            "location": "concourse",
            "installed_at": "2027-01-01T00:00:00Z",
            "pads_expire_at": "2028-01-01T00:00:00Z",
            "battery_expires_at": "2029-01-01T00:00:00Z",
        },
    )


def check(ctx: Ctx, entry_unit: Record, at: str, detail: str = "ready") -> Record:
    return aed.check(
        ctx("operator"),
        {
            "unit_id": str(entry_unit["id"]),
            "checked_at": at,
            "result_detail": detail,
            "checker_name": "Ana Aid",
        },
    )


def test_readiness_needs_all_three_clocks(ctx_factory: Ctx) -> None:
    entry_unit = unit(ctx_factory)
    rows = aed.readiness(ctx_factory("viewer"), {"at": "2027-02-01T09:00:00Z"})
    assert rows[0]["ready"] is False
    assert rows[0]["reasons"] == ["never_checked"]
    check(ctx_factory, entry_unit, "2027-02-01T08:00:00Z")
    rows = aed.readiness(ctx_factory("viewer"), {"at": "2027-02-01T09:00:00Z"})
    assert rows[0]["ready"] is True
    rows = aed.readiness(ctx_factory("viewer"), {"at": "2027-03-20T09:00:00Z"})
    assert rows[0]["reasons"] == ["check_overdue"]


def test_readiness_latest_non_void_check_per_unit(ctx_factory: Ctx, store: Store) -> None:
    # Created out of code order; a voided newest check must not
    # shadow the earlier pass, a failed newest check reports both
    # reasons, and the retired unit stays out of the report.
    never = unit(ctx_factory, "AED3")
    assert never["code"] == "AED3"
    failed = unit(ctx_factory, "AED2")
    ready = unit(ctx_factory, "AED1")
    retired = unit(ctx_factory, "AED4")
    check(ctx_factory, ready, "2027-01-20T08:00:00Z")
    voided = check(ctx_factory, ready, "2027-02-01T08:00:00Z")
    store.transition("aed_checks", int(voided["id"]), "void")
    check(ctx_factory, failed, "2027-01-20T08:00:00Z")
    check(ctx_factory, failed, "2027-02-01T08:00:00Z", detail="battery_low")
    store.transition("aed_units", int(retired["id"]), "retired")
    rows = aed.readiness(ctx_factory("viewer"), {"at": "2027-02-05T09:00:00Z"})
    assert rows == [
        {
            "code": "AED1",
            "location": "concourse",
            "ready": True,
            "reasons": [],
            "last_checked_at": "2027-01-20T08:00:00Z",
        },
        {
            "code": "AED2",
            "location": "concourse",
            "ready": False,
            "reasons": ["unit_out_of_service", "last_check_failed"],
            "last_checked_at": "2027-02-01T08:00:00Z",
        },
        {
            "code": "AED3",
            "location": "concourse",
            "ready": False,
            "reasons": ["never_checked"],
            "last_checked_at": None,
        },
    ]


def test_failed_check_takes_unit_out(ctx_factory: Ctx) -> None:
    entry_unit = unit(ctx_factory)
    entry = check(ctx_factory, entry_unit, "2027-02-01T08:00:00Z", detail="battery_low")
    assert entry["status"] == "failed"
    with pytest.raises(ConflictError, match="not ready"):
        aed.deploy(
            ctx_factory("operator"),
            {
                "unit_id": str(entry_unit["id"]),
                "deployed_at": "2027-02-01T12:00:00Z",
                "incident_reference": "INC-1",
                "shocks_delivered": "0",
            },
        )


def test_deploy_restock_return_cycle(ctx_factory: Ctx) -> None:
    entry_unit = unit(ctx_factory)
    check(ctx_factory, entry_unit, "2027-02-01T08:00:00Z")
    deployment = aed.deploy(
        ctx_factory("operator"),
        {
            "unit_id": str(entry_unit["id"]),
            "deployed_at": "2027-02-02T20:00:00Z",
            "incident_reference": "INC-7",
            "shocks_delivered": "2",
        },
    )
    with pytest.raises(ConflictError, match="not restocked"):
        aed.return_ready(
            ctx_factory("manager"), {"id": str(entry_unit["id"]), "at": "2027-02-03T09:00:00Z"}
        )
    aed.restock(
        ctx_factory("operator"),
        {
            "id": str(deployment["id"]),
            "at": "2027-02-03T10:00:00Z",
            "pads_expire_at": "2029-02-03T00:00:00Z",
        },
    )
    check(ctx_factory, entry_unit, "2027-02-03T11:00:00Z")
    back = aed.return_ready(
        ctx_factory("manager"), {"id": str(entry_unit["id"]), "at": "2027-02-03T12:00:00Z"}
    )
    assert back["status"] == "ready"
    assert back["pads_expire_at"] == "2029-02-03T00:00:00Z"


def test_consumables_and_oxygen_attention(ctx_factory: Ctx) -> None:
    unit(ctx_factory)
    rows = aed.consumables(ctx_factory("manager"), {"at": "2027-12-01T00:00:00Z", "days": "60"})
    assert rows[0]["consumable"] == "pads"
    assert rows[0]["days_left"] == 31
    aed.add_cylinder(
        ctx_factory("manager"),
        {
            "code": "O2-1",
            "capacity_litres": "5",
            "pressure_bar": "40",
            "hydrostatic_test_due_at": "2027-01-15T00:00:00Z",
            "location": "first aid room",
        },
    )
    attention = aed.oxygen(ctx_factory("viewer"), {"at": "2027-02-01T09:00:00Z"})
    assert attention[0]["reasons"] == ["low_pressure", "hydrostatic_overdue"]


def test_pads_missing_cannot_pass_and_permissions(ctx_factory: Ctx) -> None:
    entry_unit = unit(ctx_factory)
    entry = check(ctx_factory, entry_unit, "2027-02-01T08:00:00Z", detail="pads_missing")
    assert entry["status"] == "failed"
    with pytest.raises(ValidationError, match="expire after installation"):
        aed.add_unit(
            ctx_factory("manager"),
            {
                "code": "AED9",
                "location": "rink side",
                "installed_at": "2027-01-01T00:00:00Z",
                "pads_expire_at": "2026-01-01T00:00:00Z",
                "battery_expires_at": "2029-01-01T00:00:00Z",
            },
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "aed return")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "aed deploy")
