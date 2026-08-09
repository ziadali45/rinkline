"""Access keys: restricted zones, holder caps, renewal ceiling."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import access_keys
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.permissions import PERMISSION_MAP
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


def test_restricted_floor_comes_from_the_permission_map(ctx_factory: Ctx) -> None:
    # The verb exists in the map at manager; the handler's
    # restricted-zone re-check derives from that entry, so an
    # operator is refused a plant-room fob by both gates while a
    # plain concourse fob adds no second handler gate.
    assert PERMISSION_MAP["keys issue"] == "manager"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "keys issue")
    require_permission(ctx_factory("manager").actor, "keys issue")
    with pytest.raises(ConflictError, match="restricted-zone"):
        issue(ctx_factory, code="FOBV", zones="box_office", role="viewer")
    plain = issue(ctx_factory, code="FOBP", zones="concourse", role="operator")
    assert plain["zones"] == "concourse"


def test_holders_and_expiring_boundaries_and_empty(ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    assert access_keys.holders(manager, {"zone": "rink_side"}) == []
    assert access_keys.expiring(manager, {"at": "2027-06-15T00:00:00Z", "days": "30"}) == []
    issue(ctx_factory, code="FOBA", email="a@example.org", expires="2027-06-15T00:00:00Z")
    issue(ctx_factory, code="FOBB", email="b@example.org", expires="2027-07-15T00:00:00Z")
    issue(ctx_factory, code="FOBC", email="c@example.org", expires="2027-07-15T00:00:01Z")
    issue(ctx_factory, code="FOBD", email="d@example.org", expires="2027-06-14T00:00:00Z")
    returned = issue(
        ctx_factory, code="FOBE", email="e@example.org", expires="2027-06-20T00:00:00Z"
    )
    access_keys.mark_returned(
        ctx_factory("operator"), {"id": str(returned["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    soon = access_keys.expiring(manager, {"at": "2027-06-15T00:00:00Z", "days": "30"})
    assert [(row["code"], row["days_left"]) for row in soon] == [("FOBA", 0), ("FOBB", 30)]
    # Zone membership is by element: rink_side holders are the
    # default concourse,rink_side fobs, never the changing fob.
    issue(ctx_factory, code="FOBF", zones="changing", email="f@example.org")
    rink_side = access_keys.holders(manager, {"zone": "rink_side"})
    assert [row["code"] for row in rink_side] == ["FOBA", "FOBB", "FOBC", "FOBD"]
    changing = access_keys.holders(manager, {"zone": "changing"})
    assert [row["code"] for row in changing] == ["FOBF"]
    assert access_keys.holders(manager, {"zone": "plant_room"}) == []
