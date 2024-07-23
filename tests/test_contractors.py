"""Contractors: insurance bounds, hot-work watch, exclusive zones."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import contractors
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def company(ctx: Ctx, name: str = "Spark Electrical") -> Record:
    return contractors.add_company(
        ctx("manager"),
        {
            "name": name,
            "contact_email": "office@spark.example",
            "trade": "electrical",
            "insurance_from": "2027-01-01T00:00:00Z",
            "insurance_expires_at": "2027-12-31T00:00:00Z",
            "accreditation_expires_at": "2027-06-30T00:00:00Z",
            "insurance_cover_cents": "500000000",
        },
    )


def permit(
    ctx: Ctx,
    firm: Record,
    kind: str = "electrical",
    zone: str = "plant_room",
    starts: str = "2027-02-01T09:00:00Z",
    ends: str = "2027-02-01T17:00:00Z",
    fire_watch: str = "",
) -> Record:
    values = {
        "contractor_id": str(firm["id"]),
        "kind": kind,
        "zone": zone,
        "supervisor_name": "Sue Supervisor",
        "starts_at": starts,
        "ends_at": ends,
    }
    if fire_watch:
        values["fire_watch_name"] = fire_watch
    return contractors.open_permit(ctx("operator"), values)


def test_permit_must_sit_inside_paperwork(ctx_factory: Ctx) -> None:
    firm = company(ctx_factory)
    with pytest.raises(ConflictError, match="accreditation expires"):
        permit(ctx_factory, firm, starts="2027-07-01T09:00:00Z", ends="2027-07-01T17:00:00Z")
    with pytest.raises(ValidationError, match="at most 14 days"):
        permit(ctx_factory, firm, starts="2027-02-01T09:00:00Z", ends="2027-02-20T17:00:00Z")
    assert permit(ctx_factory, firm)["status"] == "open"


def test_hot_work_needs_named_fire_watch(ctx_factory: Ctx) -> None:
    firm = company(ctx_factory)
    with pytest.raises(ValidationError, match="fire_watch_name"):
        permit(ctx_factory, firm, kind="hot_work")
    entry = permit(ctx_factory, firm, kind="hot_work", fire_watch="Fred Watch")
    with pytest.raises(ConflictError, match="fire watch runs until"):
        contractors.close_permit(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "at": "2027-02-01T17:30:00Z", "signed_off_by": "Sue"},
        )
    closed = contractors.close_permit(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "at": "2027-02-01T18:00:00Z", "signed_off_by": "Sue"},
    )
    assert closed["overrun_minutes"] == 0


def test_exclusive_kinds_cannot_share_a_zone(ctx_factory: Ctx) -> None:
    firm = company(ctx_factory)
    permit(ctx_factory, firm)
    with pytest.raises(ConflictError, match="exclusive permit"):
        permit(
            ctx_factory,
            firm,
            kind="painting",
            starts="2027-02-01T10:00:00Z",
            ends="2027-02-01T12:00:00Z",
        )
    quiet = permit(
        ctx_factory,
        firm,
        kind="painting",
        zone="concourse",
        starts="2027-02-01T10:00:00Z",
        ends="2027-02-01T12:00:00Z",
    )
    assert quiet["status"] == "open"
    other_quiet = permit(
        ctx_factory,
        firm,
        kind="plumbing",
        zone="concourse",
        starts="2027-02-01T11:00:00Z",
        ends="2027-02-01T13:00:00Z",
    )
    assert other_quiet["status"] == "open"


def test_overrun_is_recorded_not_hidden(ctx_factory: Ctx) -> None:
    firm = company(ctx_factory)
    entry = permit(ctx_factory, firm)
    closed = contractors.close_permit(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "at": "2027-02-01T19:30:00Z", "signed_off_by": "Sue"},
    )
    assert closed["overrun_minutes"] == 150


def test_expiring_on_site_and_permissions(ctx_factory: Ctx) -> None:
    firm = company(ctx_factory)
    permit(ctx_factory, firm)
    soon = contractors.expiring(
        ctx_factory("manager"), {"at": "2027-06-01T00:00:00Z", "days": "45"}
    )
    assert soon[0]["lapsing"] == "accreditation"
    live = contractors.on_site(ctx_factory("manager"), {"at": "2027-02-01T12:00:00Z"})
    assert live[0]["contractor_name"] == "Spark Electrical"
    with pytest.raises(ConflictError, match="open permit"):
        contractors.company_status(
            ctx_factory("manager"),
            {"id": str(firm["id"]), "status": "suspended", "at": "2027-02-01T12:00:00Z"},
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "contractors list")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "contractors permit")
