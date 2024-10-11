"""Noise: licence periods, breaches, complaint linking."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import noise
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError

Ctx = Callable[[str], Context]


def test_periods_and_breach_limits() -> None:
    assert noise.period_for("2027-05-01T10:00:00Z") == "day"
    assert noise.period_for("2027-05-01T20:00:00Z") == "evening"
    assert noise.period_for("2027-05-01T23:30:00Z") == "night"
    assert noise.period_for("2027-05-01T03:00:00Z") == "night"
    assert noise.is_breach("2027-05-01T10:00:00Z", 550) is False
    assert noise.is_breach("2027-05-01T10:00:00Z", 551) is True
    assert noise.is_breach("2027-05-01T23:30:00Z", 500) is True


def test_reading_verdict_and_over_rating(ctx_factory: Ctx) -> None:
    source = noise.add_source(
        ctx_factory("manager"),
        {
            "name": "compressor 1",
            "source": "compressor",
            "rated_tenths_db": "600",
            "location": "plant yard",
        },
    )
    entry = noise.record(
        ctx_factory("operator"),
        {
            "recorded_at": "2027-05-01T23:30:00Z",
            "boundary_point": "north fence",
            "level_tenths_db": "640",
            "source_id": str(source["id"]),
        },
    )
    assert entry["period"] == "night"
    assert entry["verdict"] == "breach"
    assert entry["limit_tenths_db"] == 450
    assert entry["over_rating"] is True


def test_complaint_linking_and_escalation(ctx_factory: Ctx) -> None:
    for hour in ("23:00", "23:20", "23:40"):
        noise.record(
            ctx_factory("operator"),
            {
                "recorded_at": f"2027-05-01T{hour}:00Z",
                "boundary_point": "north fence",
                "level_tenths_db": "500",
            },
        )
    linked = noise.complain(
        ctx_factory("operator"),
        {
            "received_at": "2027-05-01T23:50:00Z",
            "area": "north street",
            "description": "plant hum keeping children awake",
        },
    )
    assert linked["linked_reading"] is True
    unlinked = noise.complain(
        ctx_factory("operator"),
        {"received_at": "2027-05-03T23:50:00Z", "area": "north street", "description": "hum again"},
    )
    assert unlinked["linked_reading"] is False
    report = noise.summary(
        ctx_factory("manager"), {"from": "2027-05-01T00:00:00Z", "to": "2027-06-01T00:00:00Z"}
    )
    assert report["breaches"] == 3
    assert report["licence_review"] is True
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "noise summary")
