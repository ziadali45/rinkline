"""Ice quality: derived results, automatic rework, latest per sheet."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ice_quality, resurfacing
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def check(
    ctx: Ctx,
    sheet: Record,
    smoothness: str = "88",
    cracks: str = "1",
    temp: str = "-45",
    checked_at: str = "2027-01-10T08:00:00Z",
) -> Record:
    return ice_quality.check_ice(
        ctx("operator"),
        {
            "sheet_id": str(sheet["id"]),
            "checked_at": checked_at,
            "smoothness_score": smoothness,
            "crack_count": cracks,
            "surface_temp_tenths_c": temp,
        },
    )


def test_result_thresholds_exact() -> None:
    assert ice_quality.result_for(75, 2, -20) == "pass"
    assert ice_quality.result_for(75, 2, -70) == "pass"
    assert ice_quality.result_for(74, 0, -45) == "advisory"
    assert ice_quality.result_for(90, 3, -45) == "advisory"
    assert ice_quality.result_for(90, 0, -15) == "advisory"
    assert ice_quality.result_for(49, 0, -45) == "fail"
    assert ice_quality.result_for(90, 11, -45) == "fail"
    assert ice_quality.result_for(90, 0, -9) == "fail"
    with pytest.raises(ValidationError, match="0-100"):
        ice_quality.result_for(101, 0, -45)


def test_passing_check_books_no_rework(ctx_factory: Ctx, sheet: Record) -> None:
    entry = check(ctx_factory, sheet)
    assert entry["result"] == "pass"
    assert entry["checker_name"] == "operator-one"
    assert entry["rework_plan_id"] is None


def test_failing_check_books_deep_cut_rework(ctx_factory: Ctx, sheet: Record, store: Store) -> None:
    entry = check(ctx_factory, sheet, smoothness="40", cracks="14")
    assert entry["result"] == "fail"
    assert entry["rework_planned_at"] == "2027-01-10T10:00:00Z"
    plan = store.get("resurfacing_schedules", int(entry["rework_plan_id"]))
    assert plan["reason"] == "deep_cut"
    assert plan["window_minutes"] == 45
    assert plan["status"] == "planned"
    assert f"check #{entry['id']}" in str(plan["notes"])


def test_rework_clash_is_reported_not_hidden(ctx_factory: Ctx, sheet: Record) -> None:
    resurfacing.plan_pass(
        ctx_factory("operator"),
        {
            "sheet_id": str(sheet["id"]),
            "planned_at": "2027-01-10T10:15:00Z",
            "window_minutes": "30",
            "reason": "routine",
        },
    )
    entry = check(ctx_factory, sheet, smoothness="30")
    assert entry["result"] == "fail"
    assert entry["rework_plan_id"] is None
    assert "already has plan" in str(entry["rework_blocked"])


def test_plan_link_must_match_sheet(ctx_factory: Ctx, sheet: Record, store: Store) -> None:
    other = store.create(
        "ice_sheets",
        {"name": "Practice rink", "length_m": 40, "width_m": 20, "current_thickness_mm": 35},
    )
    plan = resurfacing.plan_pass(
        ctx_factory("operator"),
        {"sheet_id": str(other["id"]), "planned_at": "2027-01-11T08:00:00Z"},
    )
    with pytest.raises(ValidationError, match="not #"):
        ice_quality.check_ice(
            ctx_factory("operator"),
            {
                "sheet_id": str(sheet["id"]),
                "plan_id": str(plan["id"]),
                "checked_at": "2027-01-11T09:00:00Z",
                "smoothness_score": "88",
                "surface_temp_tenths_c": "-45",
            },
        )


def test_latest_and_summary(ctx_factory: Ctx, sheet: Record) -> None:
    check(ctx_factory, sheet, smoothness="88")
    check(ctx_factory, sheet, smoothness="65", cracks="5", checked_at="2027-01-11T08:00:00Z")
    latest = ice_quality.latest_checks(ctx_factory("viewer"), {})
    assert len(latest) == 1
    assert latest[0]["result"] == "advisory"
    assert latest[0]["smoothness_score"] == 65
    assert "checker_name" not in latest[0]
    summary = ice_quality.quality_summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["checks"] == 2
    assert summary["by_result"] == {"pass": 1, "advisory": 1, "fail": 0}
    assert summary["pass_rate"] == 0.5
    assert summary["average_smoothness"] == 76.5
    assert summary["total_cracks"] == 6
    assert Actor(id=1, name="vic", role="viewer").can("ice-quality latest")
    assert not Actor(id=1, name="vic", role="viewer").can("ice-quality list")
