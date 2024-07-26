"""Roof: snow load arithmetic, ponding defects, urgent leaks."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import roof
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def zone(ctx: Ctx, code: str = "R1") -> Record:
    return roof.add_zone(
        ctx("manager"),
        {
            "code": code,
            "membrane": "single_ply",
            "fall": "internal_drain",
            "area_m2": "4000",
            "snow_load_limit_kg_per_m2": "60",
            "gutter_interval_days": "180",
        },
    )


def inspect(
    ctx: Ctx,
    entry_zone: Record,
    at: str,
    ponding: str = "0",
    depth: str = "0",
    density: str = "fresh",
    gutters: str = "true",
) -> Record:
    return roof.inspect(
        ctx("operator"),
        {
            "zone_id": str(entry_zone["id"]),
            "inspected_at": at,
            "ponding_mm": ponding,
            "snow_depth_mm": depth,
            "snow_density": density,
            "gutters_clear": gutters,
            "inspector_name": "Rob Roof",
        },
    )


def test_snow_load_arithmetic_exact() -> None:
    assert roof.snow_load_kg_per_m2(200, "wet") == 80
    assert roof.snow_load_kg_per_m2(100, "fresh") == 10
    assert roof.snow_load_kg_per_m2(0, "ice_layer") == 0
    with pytest.raises(ValidationError, match="unknown snow density"):
        roof.snow_load_kg_per_m2(100, "powder")


def test_inspection_defects_are_derived(ctx_factory: Ctx) -> None:
    entry_zone = zone(ctx_factory)
    entry = inspect(
        ctx_factory,
        entry_zone,
        "2027-02-01T09:00:00Z",
        ponding="40",
        depth="200",
        density="wet",
        gutters="false",
    )
    assert entry["snow_load_kg_per_m2"] == 80
    assert entry["defects"] == "ponding,snow_load,gutters_blocked"
    clean = inspect(ctx_factory, entry_zone, "2027-03-01T09:00:00Z", ponding="25")
    assert not clean["defects"]


def test_urgent_leak_escalates_after_a_day(ctx_factory: Ctx) -> None:
    entry_zone = zone(ctx_factory)
    leak = roof.report_leak(
        ctx_factory("operator"),
        {
            "zone_id": str(entry_zone["id"]),
            "reported_at": "2027-02-01T09:00:00Z",
            "location": "over_electrical",
            "drips_per_minute": "3",
            "note": "above the switch room",
        },
    )
    assert roof.urgent(ctx_factory("viewer"), {"at": "2027-02-01T20:00:00Z"}) == []
    rows = roof.urgent(ctx_factory("viewer"), {"at": "2027-02-03T09:00:00Z"})
    assert rows[0]["hours_open"] == 48
    roof.make_safe(ctx_factory("manager"), {"id": str(leak["id"]), "at": "2027-02-03T10:00:00Z"})
    assert roof.urgent(ctx_factory("viewer"), {"at": "2027-02-04T09:00:00Z"}) == []
    repaired = roof.repair(
        ctx_factory("manager"), {"id": str(leak["id"]), "at": "2027-02-05T09:00:00Z"}
    )
    assert repaired["status"] == "repaired"


def test_gutter_due_puts_open_leaks_first(ctx_factory: Ctx) -> None:
    first = zone(ctx_factory, code="R1")
    second = zone(ctx_factory, code="R2")
    inspect(ctx_factory, first, "2027-01-01T09:00:00Z")
    inspect(ctx_factory, second, "2027-01-01T09:00:00Z")
    roof.report_leak(
        ctx_factory("operator"),
        {
            "zone_id": str(second["id"]),
            "reported_at": "2027-02-01T09:00:00Z",
            "location": "concourse",
            "drips_per_minute": "1",
            "note": "stain on ceiling tile",
        },
    )
    rows = roof.gutter_due(ctx_factory("viewer"), {"at": "2027-08-01T09:00:00Z"})
    assert [row["code"] for row in rows] == ["R2", "R1"]


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry_zone = zone(ctx_factory)
    inspect(ctx_factory, entry_zone, "2027-02-01T09:00:00Z", depth="200", density="wet")
    report = roof.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["max_snow_load_kg_per_m2"] == 80
    assert report["inspections_with_defects"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "roof repair")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "roof leak")
