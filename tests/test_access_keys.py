"""Access keys: restricted zones, holder caps, renewal ceiling."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import access_keys
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def issue(
    ctx: Ctx,
    code: str = "FOB1",
    zones: str = "concourse,rink_side",
    email: str = "sam@example.org",
    expires: str = "2027-07-01T00:00:00Z",
    role: str = "manager",
) -> Record:
    return access_keys.issue(
        ctx(role),
        {
            "code": code,
            "kind": "fob",
            "holder_name": "Sam Staff",
            "holder_email": email,
            "zones": zones,
            "issued_at": "2027-01-01T00:00:00Z",
            "expires_at": expires,
        },
    )


def test_zone_parsing_is_strict() -> None:
    assert access_keys.parse_zones("concourse, plant_room") == ("concourse", "plant_room")
    assert access_keys.is_restricted(("concourse", "box_office"))
    with pytest.raises(ValidationError, match="unknown zone"):
        access_keys.parse_zones("concourse,roof")
    with pytest.raises(ValidationError, match="must not repeat"):
        access_keys.parse_zones("concourse,concourse")


def test_restricted_zones_need_a_manager(ctx_factory: Ctx) -> None:
    with pytest.raises(ConflictError, match="restricted-zone"):
        issue(ctx_factory, zones="plant_room", role="operator")
    entry = issue(ctx_factory, zones="plant_room")
    assert entry["zones"] == "plant_room"


def test_holder_cap_and_validity_ceiling(ctx_factory: Ctx) -> None:
    for index in range(3):
        issue(ctx_factory, code=f"FOB{index}")
    with pytest.raises(ConflictError, match="already has 3 live"):
        issue(ctx_factory, code="FOB9")
    with pytest.raises(ValidationError, match="at most 365 days"):
        issue(
            ctx_factory,
            code="FOB8",
            email="other@example.org",
            expires="2028-06-01T00:00:00Z",
        )


def test_lost_deactivates_with_fee_and_never_returns(ctx_factory: Ctx) -> None:
    entry = issue(ctx_factory)
    lost = access_keys.mark_lost(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    assert lost["status"] == "lost"
    assert lost["lost_fee_cents"] == 1_500
    with pytest.raises(ConflictError, match="is lost"):
        access_keys.mark_returned(
            ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-02T09:00:00Z"}
        )


def test_renewal_extends_from_old_expiry_within_year(ctx_factory: Ctx) -> None:
    entry = issue(ctx_factory, expires="2027-04-01T00:00:00Z")
    renewed = access_keys.renew(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "days": "90", "at": "2027-03-01T00:00:00Z"},
    )
    assert renewed["expires_at"] == "2027-06-30T00:00:00Z"
    with pytest.raises(ValidationError, match="pass 365 days"):
        access_keys.renew(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "days": "300", "at": "2027-03-02T00:00:00Z"},
        )
    with pytest.raises(ConflictError, match="already expired"):
        access_keys.renew(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "days": "10", "at": "2027-07-01T00:00:00Z"},
        )


def test_holders_expiring_and_permissions(ctx_factory: Ctx) -> None:
    issue(ctx_factory, zones="concourse,box_office")
    holders = access_keys.holders(ctx_factory("manager"), {"zone": "box_office"})
    assert [row["holder_name"] for row in holders] == ["Sam Staff"]
    soon = access_keys.expiring(
        ctx_factory("manager"), {"at": "2027-06-15T00:00:00Z", "days": "30"}
    )
    assert soon[0]["restricted"] is True
    assert soon[0]["days_left"] == 16
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "keys holders")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "keys lost")
