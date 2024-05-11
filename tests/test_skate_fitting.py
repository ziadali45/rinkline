"""Skate fitting: measured size, width-ratio model, follow-up."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import skate_fitting
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def fit(
    ctx: Ctx,
    length: str = "270",
    width: str = "105",
    arch: str = "medium",
    fitted_at: str = "2027-01-10T10:00:00Z",
) -> Record:
    return skate_fitting.record_fitting(
        ctx("operator"),
        {
            "customer_name": "Sam Skater",
            "foot_length_mm": length,
            "foot_width_mm": width,
            "arch": arch,
            "fitted_at": fitted_at,
        },
    )


def test_model_from_width_ratio_and_arch() -> None:
    assert skate_fitting.recommended_model(270, 95, "medium") == "narrow last"
    assert skate_fitting.recommended_model(270, 105, "medium") == "regular last"
    assert skate_fitting.recommended_model(270, 120, "medium") == "wide last"
    assert skate_fitting.recommended_model(270, 105, "high") == "regular last with high-arch insole"
    assert skate_fitting.recommended_model(270, 120, "low") == "wide last with low-arch insole"
    with pytest.raises(ValidationError, match="arch must be one of"):
        skate_fitting.recommended_model(270, 105, "flat")


def test_fitting_computes_size_model_and_follow_up(ctx_factory: Ctx) -> None:
    entry = fit(ctx_factory)
    assert entry["recommended_size_eu"] == 42.0
    assert entry["recommended_model"] == "regular last"
    assert entry["fitter_name"] == "operator-one"
    assert entry["follow_up_at"] == "2027-02-09T10:00:00Z"
    assert entry["width_ratio"] == 0.3889
    assert entry["status"] == "recorded"


def test_transposed_measurements_refused(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="must be less than"):
        fit(ctx_factory, length="160", width="160")
    with pytest.raises(ValidationError, match="foot_length_mm must be >= 150"):
        fit(ctx_factory, length="140", width="90")


def test_follow_up_records_outcome_once(ctx_factory: Ctx) -> None:
    entry = fit(ctx_factory)
    with pytest.raises(ValidationError, match="outcome must be one of"):
        skate_fitting.fitting_follow_up(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "outcome": "maybe", "at": "2027-02-01T10:00:00Z"},
        )
    done = skate_fitting.fitting_follow_up(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "outcome": "purchased", "at": "2027-02-01T10:00:00Z"},
    )
    assert done["status"] == "purchased"
    with pytest.raises(ConflictError, match="is purchased"):
        skate_fitting.fitting_follow_up(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "outcome": "adjusted", "at": "2027-02-02T10:00:00Z"},
        )


def test_due_list_and_history(ctx_factory: Ctx) -> None:
    entry = fit(ctx_factory)
    assert skate_fitting.fittings_due(ctx_factory("operator"), {"at": "2027-02-01T10:00:00Z"}) == []
    due = skate_fitting.fittings_due(ctx_factory("operator"), {"at": "2027-02-15T10:00:00Z"})
    assert [row["id"] for row in due] == [entry["id"]]
    assert due[0]["days_overdue"] == 6
    history = skate_fitting.fitting_history(
        ctx_factory("operator"), {"customer_name": "sam skater"}
    )
    assert [row["id"] for row in history] == [entry["id"]]
    assert skate_fitting.fitting_history(ctx_factory("operator"), {"customer_name": "Nobody"}) == []


def test_summary_conversion_exact(ctx_factory: Ctx) -> None:
    first = fit(ctx_factory)
    second = fit(ctx_factory, fitted_at="2027-01-12T10:00:00Z")
    fit(ctx_factory, fitted_at="2027-01-13T10:00:00Z")
    skate_fitting.fitting_follow_up(
        ctx_factory("operator"),
        {"id": str(first["id"]), "outcome": "purchased", "at": "2027-02-01T10:00:00Z"},
    )
    skate_fitting.fitting_follow_up(
        ctx_factory("operator"),
        {"id": str(second["id"]), "outcome": "no_purchase", "at": "2027-02-01T10:00:00Z"},
    )
    summary = skate_fitting.fitting_summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["fittings"] == 3
    assert summary["by_status"] == {"purchased": 1, "no_purchase": 1, "recorded": 1}
    assert summary["conversion_rate"] == 0.5
    assert summary["average_foot_length_mm"] == 270.0
    assert not Actor(id=1, name="vic", role="viewer").can("fittings list")
    assert Actor(id=2, name="mia", role="manager").can("fittings summary")
