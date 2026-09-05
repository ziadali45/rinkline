"""Allotments: rent, sowing area, yield, inspections, water."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import allotments as allot
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2028, 2, 1, tzinfo=UTC)


def _plot(store: Store, code: str = "PLOT-1", area_m2: int = 250) -> Record:
    return store.create(
        "allotment_plots",
        {"code": code, "area_m2": area_m2, "soil": "loam", "water_connected": 1, "shed": 1},
    )


def _tenant(store: Store, email: str = "tenant@example.org") -> Record:
    return store.create(
        "allotment_tenants",
        {
            "name": "Tenant Tess",
            "email": email,
            "household_size": 4,
            "distance_m": 1_200,
            "joined_at": "2026-01-01T09:00:00Z",
        },
    )


def _let(store: Store) -> tuple[Record, Record]:
    plot = _plot(store)
    tenant = _tenant(store)
    tenancy = allot.let_plot(
        store,
        int(plot["id"]),
        int(tenant["id"]),
        "2027-01-01T09:00:00Z",
        "2028-01-01T09:00:00Z",
    )
    return plot, tenancy


def test_rent_spacing_yield_inspection_and_priority_exact() -> None:
    assert allot.annual_rent_cents(250, True) == 13_050
    assert allot.annual_rent_cents(250, False) == 11_250
    assert allot.plants_for_bed("potatoes", 600, 2) == 20
    assert allot.plants_for_bed("carrots", 300, 3) == 60
    assert allot.expected_yield_grams("potatoes", 10) == 30_000
    assert allot.yield_basis_points(24_000, "potatoes", 10) == 8_000
    assert allot.yield_basis_points(36_000, "potatoes", 10) == 12_000
    assert allot.inspection_result(6_500, 1_500) == "pass"
    assert allot.inspection_result(5_000, 3_000) == "warning"
    assert allot.inspection_result(3_000, 5_000) == "fail"
    assert allot.waiting_priority_points(3, 1_200, 4) == 56
    assert allot.grams_from_kg(Decimal("24")) == 24_000
    quote = allot.quote_allotment(250, True, "potatoes", 600)
    assert quote["annual_rent_cents"] == 13_050
    assert quote["plants_in_bed"] == 10
    with pytest.raises(ValidationError, match="whole plot"):
        allot.inspection_result(8_000, 3_000)


def test_let_sow_harvest_and_area_claim(store: Store) -> None:
    plot, tenancy = _let(store)
    assert tenancy["rent_cents_year"] == 13_050
    assert store.get("allotment_plots", int(plot["id"]))["status"] == "let"
    with pytest.raises(ConflictError, match="is let"):
        allot.let_plot(
            store,
            int(plot["id"]),
            int(_tenant(store, "other@example.org")["id"]),
            "2027-02-01T09:00:00Z",
            "2028-02-01T09:00:00Z",
        )
    planting = allot.sow_crop(store, int(tenancy["id"]), "potatoes", 10, "2027-03-15T09:00:00Z")
    assert planting["expected_yield_grams"] == 30_000
    with pytest.raises(ConflictError, match="already growing"):
        allot.sow_crop(store, int(tenancy["id"]), "beans", 241, "2027-03-16T09:00:00Z")
    harvested = allot.harvest_crop(store, int(planting["id"]), "2027-08-01T09:00:00Z", 24_000)
    assert harvested["yield_basis_points"] == 8_000
    assert harvested["status"] == "harvested"


def test_inspection_water_position_and_end(store: Store) -> None:
    plot, tenancy = _let(store)
    inspection = allot.inspect_plot(
        store, int(tenancy["id"]), "2027-06-01T09:00:00Z", "inspector-one", 6_500, 1_500
    )
    assert inspection["result"] == "pass"
    reading = allot.read_water_meter(store, int(plot["id"]), "2027-06-01T10:00:00Z", 10_000, 12_500)
    assert reading["used_litres"] == 2_500
    with pytest.raises(ValidationError, match="used_litres"):
        allot.read_water_meter(store, int(plot["id"]), "2027-07-01T10:00:00Z", 12_500, 12_000)
    allot.sow_crop(store, int(tenancy["id"]), "leeks", 20, "2027-04-01T09:00:00Z")
    position = allot.plot_position(store, int(plot["id"]))
    assert position["annual_rent_cents"] == 13_050
    assert position["water_used_litres"] == 2_500
    ended = allot.end_tenancy(store, int(tenancy["id"]), "2027-12-01T09:00:00Z")
    assert ended["plantings_failed"] == 1
    assert store.get("allotment_plots", int(plot["id"]))["status"] == "vacant"


def test_due_and_summary(store: Store) -> None:
    _plot_tenancy = _let(store)
    due = allot.tenancies_due(store, datetime(2027, 12, 1, tzinfo=UTC), 60)
    assert len(due) == 1
    assert due[0]["days_left"] == 31
    assert due[0]["plot_code"] == "PLOT-1"
    summary = allot.allotment_summary(store, JAN, FEB)
    assert summary["tenancies_started"] == 1
    assert summary["rent_cents_year"] == 13_050
    assert summary["plots_by_status"]["let"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "allotments quote")
    require_permission(ctx_factory("operator").actor, "allotments sow")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "allotments tenants")
    require_permission(ctx_factory("manager").actor, "allotments let")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = allot.allotment_catalogue(ctx_factory("viewer"), {})
    assert "potatoes" in catalogue["crops"]
    plot = allot.allotment_plot_add(
        manager,
        {
            "code": "PLOT-9",
            "area_m2": "100",
            "soil": "clay",
            "water_connected": "true",
            "shed": "false",
        },
    )
    assert plot["area_m2"] == 100


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "allotments",
        [
            manager(
                allot.allotment_plot_add,
                {
                    "code": "PLOT-2",
                    "area_m2": "250",
                    "soil": "loam",
                    "water_connected": "true",
                    "shed": "true",
                },
                save="plot",
            ),
            manager(
                allot.allotment_tenant_add,
                {
                    "name": "Tenant Tess",
                    "email": "tess@example.org",
                    "household_size": "4",
                    "distance_m": "1200",
                    "joined_at": "2026-01-01T09:00:00Z",
                },
                save="tenant",
            ),
            manager(
                allot.allotment_let,
                {
                    "plot_id": ref("plot"),
                    "tenant_id": ref("tenant"),
                    "starts_at": "2027-01-01T09:00:00Z",
                    "ends_at": "2028-01-01T09:00:00Z",
                },
                save="tenancy",
                checks=(("rent_cents_year", 13050),),
            ),
            operator(
                allot.allotment_sow,
                {
                    "tenancy_id": ref("tenancy"),
                    "crop": "potatoes",
                    "area_m2": "10",
                    "sown_at": "2027-03-15T09:00:00Z",
                },
                save="planting",
            ),
            operator(
                allot.allotment_harvest,
                {
                    "planting_id": ref("planting"),
                    "harvested_at": "2027-08-01T09:00:00Z",
                    "harvested_grams": "24000",
                },
                save="harvested",
                checks=(("yield_basis_points", 8000),),
            ),
            operator(
                allot.allotment_inspect,
                {
                    "tenancy_id": ref("tenancy"),
                    "inspected_at": "2027-06-01T09:00:00Z",
                    "inspector_name": "inspector-one",
                    "cultivated_bp": "6500",
                    "weeds_bp": "1500",
                },
                save="inspection",
                checks=(("result", "pass"),),
            ),
            operator(
                allot.allotment_water_read,
                {
                    "plot_id": ref("plot"),
                    "read_at": "2027-06-01T10:00:00Z",
                    "opening_litres": "10000",
                    "closing_litres": "12500",
                },
                save="reading",
                checks=(("used_litres", 2500),),
            ),
            manager(allot.allotment_plots, {"soil": "loam"}, checks=(("len", 1),)),
            manager(allot.allotment_tenants, {}, checks=(("len", 1),)),
            manager(allot.allotment_tenancies, {"plot_id": ref("plot")}, checks=(("len", 1),)),
            manager(allot.allotment_plantings, {"crop": "potatoes"}, checks=(("len", 1),)),
            manager(allot.allotment_inspections, {"result": "pass"}, checks=(("len", 1),)),
            manager(
                allot.allotment_position,
                {"plot_id": ref("plot")},
                save="position",
                checks=(("harvested_grams", 24000),),
            ),
            manager(
                allot.allotment_tenancies_due,
                {"at": "2027-12-01T00:00:00Z", "within_days": "60"},
                save="due",
                checks=(("len", 1),),
            ),
            manager(
                allot.allotment_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2028-02-01T00:00:00Z"},
                save="summary",
                checks=(("harvested_grams", 24000),),
            ),
            manager(
                allot.allotment_tenancy_end,
                {"tenancy_id": ref("tenancy"), "ended_at": "2027-12-01T09:00:00Z"},
                save="ended",
                checks=(("status", "ended"),),
            ),
            viewer(
                allot.allotment_quote,
                {
                    "area_m2": "250",
                    "water_connected": "true",
                    "crop": "potatoes",
                    "bed_length_cm": "600",
                },
                save="quote",
                checks=(("annual_rent_cents", 13050),),
            ),
        ],
    )


def test_rent_and_crop_edges(store: Store) -> None:
    assert allot.annual_rent_cents(10, False) == 450
    assert allot.annual_rent_cents(10, True) == 2_250
    assert allot.plants_for_bed("courgettes", 900, 1) == 10
    assert allot.plants_for_bed("soft_fruit", 1_200, 2) == 20
    assert allot.expected_yield_grams("herbs", 10) == 6_000
    assert allot.expected_yield_grams("tomatoes", 2) == 10_000
    assert allot.inspection_result(6_000, 2_000) == "pass"
    assert allot.inspection_result(6_000, 2_001) == "warning"
    assert allot.inspection_result(4_000, 6_000) == "warning"
    assert allot.inspection_result(3_999, 0) == "fail"
    assert allot.waiting_priority_points(0, 20_000, 1) == 2
    assert allot.waiting_priority_points(10, 0, 12) == 132
    with pytest.raises(ValidationError, match="crop must be"):
        allot.plants_for_bed("rice", 600, 1)
    plot = _plot(store, code="PLOT-EDGE", area_m2=100)
    position = allot.plot_position(store, int(plot["id"]))
    assert position["tenancies"] == 0
    assert position["harvested_grams"] == 0
    assert position["annual_rent_cents"] == 6_300
