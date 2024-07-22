"""Broadcast: rights windows, camera minimums, revenue shares."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import broadcast
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def deal(ctx: Ctx) -> Record:
    return broadcast.add_deal(
        ctx("manager"),
        {
            "holder_name": "NorthStream",
            "competition": "league",
            "territory": "domestic",
            "starts_at": "2027-01-01T00:00:00Z",
            "ends_at": "2027-04-30T00:00:00Z",
            "share_basis_points": "3000",
            "minimum_guarantee_cents": "100000",
        },
    )


def positions(ctx: Ctx) -> None:
    for code, mount in (("CAM-A", "centre_ice"), ("CAM-B", "goal_line"), ("CAM-C", "bench")):
        broadcast.add_position(
            ctx("manager"),
            {
                "code": code,
                "mount": mount,
                "wireless": "false",
                "sees_penalty_boxes": "true",
            },
        )


def schedule(
    ctx: Ctx,
    starts: str = "2027-02-01T18:00:00Z",
    ends: str = "2027-02-01T20:30:00Z",
    competition: str = "league",
    cams: str = "CAM-A,CAM-B,CAM-C",
) -> Record:
    return broadcast.schedule(
        ctx("operator"),
        {
            "fixture": "Home v Away",
            "competition": competition,
            "starts_at": starts,
            "ends_at": ends,
            "positions": cams,
        },
    )


def test_revenue_share_arithmetic() -> None:
    assert broadcast.revenue_share_cents(10_001, 3_000) == 3_000
    assert broadcast.revenue_share_cents(0, 3_000) == 0
    with pytest.raises(ValidationError, match="basis points"):
        broadcast.revenue_share_cents(100, 10_001)


def test_stream_must_sit_inside_a_live_deal(ctx_factory: Ctx) -> None:
    positions(ctx_factory)
    with pytest.raises(ConflictError, match="no active rights deal"):
        schedule(ctx_factory)
    deal(ctx_factory)
    with pytest.raises(ConflictError, match="no active rights deal"):
        schedule(ctx_factory, competition="cup")
    with pytest.raises(ConflictError, match="no active rights deal"):
        schedule(ctx_factory, starts="2027-05-01T18:00:00Z", ends="2027-05-01T20:30:00Z")
    assert schedule(ctx_factory)["deal_id"] is not None


def test_production_needs_three_positions_including_centre(ctx_factory: Ctx) -> None:
    deal(ctx_factory)
    positions(ctx_factory)
    with pytest.raises(ValidationError, match="at least 3 positions"):
        schedule(ctx_factory, cams="CAM-A,CAM-B")
    with pytest.raises(ValidationError, match="centre_ice position"):
        broadcast.add_position(
            ctx_factory("manager"),
            {
                "code": "CAM-D",
                "mount": "overhead",
                "wireless": "false",
                "sees_penalty_boxes": "false",
            },
        )
        schedule(ctx_factory, cams="CAM-B,CAM-C,CAM-D")
    with pytest.raises(ValidationError, match="unknown camera position"):
        schedule(ctx_factory, cams="CAM-A,CAM-B,CAM-Z")


def test_live_finish_and_revenue_report(ctx_factory: Ctx) -> None:
    deal(ctx_factory)
    positions(ctx_factory)
    entry = schedule(ctx_factory)
    with pytest.raises(ConflictError, match="before its scheduled start"):
        broadcast.go_live(
            ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T17:00:00Z"}
        )
    broadcast.go_live(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T18:00:00Z"}
    )
    finished = broadcast.finish(
        ctx_factory("operator"),
        {
            "id": str(entry["id"]),
            "at": "2027-02-01T20:45:00Z",
            "peak_viewers": "12500",
            "gross_cents": "10001",
        },
    )
    assert finished["status"] == "finished"
    report = broadcast.revenue(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["by_holder"]["NorthStream"]["share_cents"] == 3_000
    assert report["rights_overrun_fixtures"] == []


def test_roving_must_be_wireless_and_permissions(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="must be wireless"):
        broadcast.add_position(
            ctx_factory("manager"),
            {
                "code": "CAM-R",
                "mount": "roving",
                "wireless": "false",
                "sees_penalty_boxes": "false",
            },
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "broadcast revenue")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "broadcast schedule")
