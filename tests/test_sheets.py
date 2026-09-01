"""Sheets slice: thickness band, shave limit, thin-ice flood rule."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import sheets
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def test_area_flood_and_quality_numbers(sheet: Record) -> None:
    assert sheets.sheet_area_m2(sheet) == 1800.0
    assert sheets.recommended_flood_litres(sheet) == 630.0  # 1800 * 0.35
    assert sheets.ice_quality(22.0) == "thin"
    assert sheets.ice_quality(35.0) == "good"
    assert sheets.ice_quality(55.0) == "heavy"


def test_thickness_band_enforced_at_creation(store: Store) -> None:
    for bad in (19.9, 60.1):
        with pytest.raises(ValidationError, match="current_thickness_mm"):
            store.create(
                "ice_sheets",
                {"name": f"Bad {bad}", "length_m": 60, "width_m": 30, "current_thickness_mm": bad},
            )


def test_resurface_happy_path_updates_sheet(
    ctx_factory: Callable[[str], Context], sheet: Record, store: Store
) -> None:
    log = sheets.resurface(
        ctx_factory("operator"),
        {
            "sheet_id": str(sheet["id"]),
            "thickness_before_mm": "34",
            "thickness_after_mm": "35.5",
            "water_litres": "500",
            "at": "2027-01-02T06:00:00Z",
        },
    )
    assert log["operator"] == "operator-one"
    after = store.get("ice_sheets", int(sheet["id"]))
    assert after["current_thickness_mm"] == 35.5
    assert after["last_resurfaced_at"] == "2027-01-02T06:00:00Z"


def test_shave_limit_is_three_mm(ctx_factory: Callable[[str], Context], sheet: Record) -> None:
    with pytest.raises(ValidationError, match="shave at most 3 mm"):
        sheets.resurface(
            ctx_factory("operator"),
            {
                "sheet_id": str(sheet["id"]),
                "thickness_before_mm": "40",
                "thickness_after_mm": "36.5",
                "water_litres": "500",
                "at": "2027-01-02T06:00:00Z",
            },
        )


def test_thin_ice_demands_full_flood(ctx_factory: Callable[[str], Context], sheet: Record) -> None:
    # 23 mm is thin: needs >= 630 litres on this sheet.
    with pytest.raises(ValidationError, match="at least 630 litres"):
        sheets.resurface(
            ctx_factory("operator"),
            {
                "sheet_id": str(sheet["id"]),
                "thickness_before_mm": "23",
                "thickness_after_mm": "26",
                "water_litres": "200",
                "at": "2027-01-02T06:00:00Z",
            },
        )
    log = sheets.resurface(
        ctx_factory("operator"),
        {
            "sheet_id": str(sheet["id"]),
            "thickness_before_mm": "23",
            "thickness_after_mm": "26",
            "water_litres": "630",
            "at": "2027-01-02T07:00:00Z",
        },
    )
    assert log["thickness_after_mm"] == 26.0


def test_closed_sheet_cannot_be_resurfaced(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    sheets.close_sheet(ctx_factory("manager"), {"id": str(sheet["id"])})
    with pytest.raises(ConflictError, match="is closed"):
        sheets.resurface(
            ctx_factory("operator"),
            {
                "sheet_id": str(sheet["id"]),
                "thickness_before_mm": "35",
                "thickness_after_mm": "35",
                "water_litres": "500",
                "at": "2027-01-02T06:00:00Z",
            },
        )
    reopened = sheets.reopen_sheet(ctx_factory("manager"), {"id": str(sheet["id"])})
    assert reopened["status"] == "active"


def test_show_sheet_reports_recommendation(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    shown = sheets.show_sheet(ctx_factory("viewer"), {"id": str(sheet["id"])})
    assert shown["recommended_flood_litres"] == 630.0
    assert shown["ice_quality"] == "good"
    assert shown["recent_resurfacing"] == []
