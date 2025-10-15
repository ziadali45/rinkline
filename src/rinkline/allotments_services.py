"""Service layer for allotments: transactional domain logic.

Constants, pure rent/yield rules, validators, and specs live in
``allotments_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.allotments_domain import (
    CROPS,
    PLOT_STATUSES,
    annual_rent_cents,
    expected_yield_grams,
    inspection_result,
    plants_for_bed,
    yield_basis_points,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def let_plot(store: Store, plot_id: int, tenant_id: int, starts_at: str, ends_at: str) -> Record:
    """Let a vacant plot; rent computed, plot moves with tenancy."""
    plot = store.get("allotment_plots", plot_id)
    rent = annual_rent_cents(int(plot["area_m2"]), bool(plot["water_connected"]))
    with store.transaction():
        row = store.add(
            "allotment_tenancies",
            plot_id=plot_id,
            tenant_id=tenant_id,
            starts_at=starts_at,
            ends_at=ends_at,
            rent_cents_year=rent,
        )
        store.transition("allotment_plots", plot_id, "let")
    row["rent_cents_year"] = rent
    row["plot_code"] = plot["code"]
    return row


def end_tenancy(store: Store, tenancy_id: int, ended_at: str) -> Record:
    """End a tenancy and free its plot in one transaction.

    Growing plantings are failed, not silently deleted, so the
    plot's history still shows what was standing at the end.
    """
    parse_ts(ended_at, "ended_at")
    tenancy = store.get_in("allotment_tenancies", tenancy_id, ("active", "notice"), "tenancy")
    growing = store.list(
        "allotment_plantings", where={"tenancy_id": tenancy_id, "status": "growing"}
    )
    with store.transaction():
        row = store.transition("allotment_tenancies", tenancy_id, "ended")
        for planting in growing:
            store.transition("allotment_plantings", int(planting["id"]), "failed")
        store.transition("allotment_plots", int(tenancy["plot_id"]), "vacant")
    row["ended_at"] = ended_at
    row["plantings_failed"] = len(growing)
    return row


def sow_crop(store: Store, tenancy_id: int, crop: str, area_m2: int, sown_at: str) -> Record:
    """Sow a crop; expected yield stated from the handbook."""
    row = store.add(
        "allotment_plantings",
        tenancy_id=tenancy_id,
        crop=crop,
        area_m2=area_m2,
        sown_at=sown_at,
    )
    row["expected_yield_grams"] = expected_yield_grams(crop, area_m2)
    return row


def harvest_crop(store: Store, planting_id: int, harvested_at: str, harvested_grams: int) -> Record:
    """Harvest a planting; yield against expectation in bp."""
    planting = store.get_in("allotment_plantings", planting_id, ("growing",), "planting")
    if parse_ts(harvested_at, "harvested_at") < parse_ts(str(planting["sown_at"])):
        raise ValidationError("a crop harvests after it is sown, not before")
    row = store.transition(
        "allotment_plantings",
        planting_id,
        "harvested",
        {"harvested_at": harvested_at, "harvested_grams": harvested_grams},
    )
    row["yield_basis_points"] = yield_basis_points(
        harvested_grams, str(planting["crop"]), int(planting["area_m2"])
    )
    return row


def inspect_plot(
    store: Store,
    tenancy_id: int,
    inspected_at: str,
    inspector_name: str,
    cultivated_bp: int,
    weeds_bp: int,
) -> Record:
    """Inspect a plot; the result word is computed, not chosen."""
    result = inspection_result(cultivated_bp, weeds_bp)
    row = store.add(
        "allotment_inspections",
        tenancy_id=tenancy_id,
        inspected_at=inspected_at,
        inspector_name=inspector_name,
        cultivated_bp=cultivated_bp,
        weeds_bp=weeds_bp,
        result=result,
    )
    row["result"] = result
    return row


def read_water_meter(
    store: Store, plot_id: int, read_at: str, opening_litres: int, closing_litres: int
) -> Record:
    """Record a meter reading; usage is the exact difference."""
    row = store.add(
        "allotment_water_readings",
        plot_id=plot_id,
        read_at=read_at,
        opening_litres=opening_litres,
        closing_litres=closing_litres,
        used_litres=closing_litres - opening_litres,
    )
    row["used_litres"] = closing_litres - opening_litres
    return row


def tenancies_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active tenancies ending inside a stated horizon."""
    if not 0 <= within_days <= 730:
        raise ValidationError("within_days must be 0-730")
    rows = store.list_between(
        "allotment_tenancies",
        "ends_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": ("active", "notice")},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["ends_at"])).date() - at.date()).days
        row["plot_code"] = store.get("allotment_plots", int(row["plot_id"]))["code"]
    return rows


def plot_position(store: Store, plot_id: int) -> Record:
    """Tenancy, plantings, harvest, and water for one plot."""
    plot = store.get("allotment_plots", plot_id)
    tenancies = store.list("allotment_tenancies", where={"plot_id": plot_id})
    tenancy_ids = [int(row["id"]) for row in tenancies]
    harvest_grams = 0
    inspections_failed = 0
    for tenancy_id in tenancy_ids:
        harvest_grams += store.sum_field(
            "allotment_plantings",
            "harvested_grams",
            {"tenancy_id": tenancy_id, "status": "harvested"},
        )
        inspections_failed += store.count(
            "allotment_inspections",
            {"tenancy_id": tenancy_id, "status": "recorded", "result": "fail"},
        )
    return {
        "plot_id": plot_id,
        "code": plot["code"],
        "status": plot["status"],
        "area_m2": plot["area_m2"],
        "annual_rent_cents": annual_rent_cents(int(plot["area_m2"]), bool(plot["water_connected"])),
        "tenancies": len(tenancies),
        "harvested_grams": harvest_grams,
        "inspections_failed": inspections_failed,
        "water_used_litres": store.sum_field(
            "allotment_water_readings", "used_litres", {"plot_id": plot_id, "status": "recorded"}
        ),
        "crops": len(CROPS),
    }


def allotment_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Plots, tenancies, harvests, and water over a window."""
    window = store.window(start, end)
    return {
        "plots_by_status": store.group_counts("allotment_plots", "status", choices=PLOT_STATUSES),
        "tenancies_started": window.count("allotment_tenancies", "starts_at"),
        "rent_cents_year": store.sum_field(
            "allotment_tenancies", "rent_cents_year", {"status": ("active", "notice")}
        ),
        "plantings_sown": window.count("allotment_plantings", "sown_at"),
        "harvested_grams": store.sum_field(
            "allotment_plantings", "harvested_grams", {"status": "harvested"}
        ),
        "inspections": window.count("allotment_inspections", "inspected_at", status="recorded"),
        "inspections_failed": window.count(
            "allotment_inspections", "inspected_at", status="recorded", result="fail"
        ),
        "water_used_litres": window.total(
            "allotment_water_readings", "used_litres", "read_at", status="recorded"
        ),
        "tenants_active": store.count("allotment_tenants", {"status": "active"}),
    }


def quote_allotment(area_m2: int, water_connected: bool, crop: str, bed_length_cm: int) -> Record:
    """Rent, plants, and expected yield for a plot shape."""
    return {
        "annual_rent_cents": annual_rent_cents(area_m2, water_connected),
        "plants_in_bed": plants_for_bed(crop, bed_length_cm, 1),
        "expected_yield_grams": expected_yield_grams(crop, area_m2),
    }
