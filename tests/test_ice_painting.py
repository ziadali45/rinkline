"""Ice painting: coverage, layer order, drying, stock."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ice_painting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def job_with_stock(ctx: Ctx, sheet: Record) -> Record:
    ice_painting.add_stock(
        ctx("manager"),
        {
            "colour": "white",
            "litres_on_hand": "1000",
            "cost_per_litre_cents": "900",
            "expires_at": "2028-01-01T00:00:00Z",
        },
    )
    return ice_painting.add_job(
        ctx("manager"),
        {
            "sheet_id": str(sheet["id"]),
            "planned_at": "2027-08-01T06:00:00Z",
            "coats": "2",
            "paint_ordered_litres": "500",
            "budget_cents": "500000",
        },
    )


def test_coverage_rounds_up() -> None:
    assert ice_painting.litres_needed(1800, 2) == 450
    assert ice_painting.litres_needed(1801, 1) == 226
    assert (
        ice_painting.earliest_next_layer("white_base", "2027-08-01T12:00:00Z")
        == "2027-08-01T18:00:00Z"
    )


def test_job_refuses_under_ordered_paint(ctx_factory: Ctx, sheet: Record) -> None:
    with pytest.raises(ValidationError, match="needs 450 litres"):
        ice_painting.add_job(
            ctx_factory("manager"),
            {
                "sheet_id": str(sheet["id"]),
                "planned_at": "2027-08-01T06:00:00Z",
                "coats": "2",
                "paint_ordered_litres": "449",
            },
        )


def test_layer_order_drying_and_seal(ctx_factory: Ctx, sheet: Record) -> None:
    job = job_with_stock(ctx_factory, sheet)
    with pytest.raises(ConflictError, match="next layer must be white_base"):
        ice_painting.record_layer(
            ctx_factory("operator"),
            {
                "job_id": str(job["id"]),
                "layer": "markings",
                "started_at": "2027-08-01T06:00:00Z",
                "finished_at": "2027-08-01T10:00:00Z",
                "litres_used": "10",
                "colour": "white",
            },
        )
    ice_painting.record_layer(
        ctx_factory("operator"),
        {
            "job_id": str(job["id"]),
            "layer": "white_base",
            "started_at": "2027-08-01T06:00:00Z",
            "finished_at": "2027-08-01T12:00:00Z",
            "litres_used": "450",
            "colour": "white",
        },
    )
    with pytest.raises(ConflictError, match="drying"):
        ice_painting.record_layer(
            ctx_factory("operator"),
            {
                "job_id": str(job["id"]),
                "layer": "markings",
                "started_at": "2027-08-01T15:00:00Z",
                "finished_at": "2027-08-01T17:00:00Z",
                "litres_used": "20",
                "colour": "white",
            },
        )
    ice_painting.add_marking(
        ctx_factory("operator"),
        {
            "job_id": str(job["id"]),
            "marking": "blue_line",
            "colour": "blue",
            "width_mm": "300",
            "count_painted": "2",
        },
    )
    with pytest.raises(ValidationError, match="width must be 50 mm"):
        ice_painting.add_marking(
            ctx_factory("operator"),
            {"job_id": str(job["id"]), "marking": "goal_line", "colour": "red", "width_mm": "300"},
        )


def test_quote_stock_and_permissions(ctx_factory: Ctx, sheet: Record) -> None:
    job_with_stock(ctx_factory, sheet)
    quote = ice_painting.quote(ctx_factory("viewer"), {"sheet_id": str(sheet["id"]), "coats": "2"})
    assert quote == {
        "sheet": "Main rink",
        "area_m2": 1800,
        "coats": 2,
        "litres_needed": 450,
        "paint_cost_cents": 405000,
    }
    returned = ice_painting.return_paint(
        ctx_factory("operator"), {"colour": "white", "litres": "25", "at": "2027-08-02T06:00:00Z"}
    )
    assert returned["litres_on_hand"] == 1025
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "ice-paint stock")
