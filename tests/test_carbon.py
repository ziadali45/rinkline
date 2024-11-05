"""Carbon: exact grams, scopes, offsets, and intensity.

Grams, kilograms, basis points, and cents are asserted exactly;
a stored gram figure that disagrees with its factor is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import carbon
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def factor(ctx: Ctx, code: str = "ELEC-2027") -> Record:
    return carbon.add_factor(
        ctx("manager"),
        {
            "code": code,
            "scope": "scope_2",
            "source": "electricity",
            "unit": "kwh",
            "grams_co2e_per_unit": "207",
            "valid_from": "2027-01-01T00:00:00Z",
        },
    )


def entry(ctx: Ctx, factor_id: int, quantity: str = "10000") -> Record:
    return carbon.record(
        ctx("operator"),
        {
            "factor_id": str(factor_id),
            "period_start": "2027-01-01T00:00:00Z",
            "period_end": "2027-02-01T00:00:00Z",
            "quantity": quantity,
        },
    )


def test_carbon_arithmetic_exact() -> None:
    assert carbon.co2e_grams(10_000, 207) == 2_070_000
    assert carbon.co2e_grams(0, 207) == 0
    assert carbon.net_grams(2_070_000, 500) == 1_570_000
    assert carbon.net_grams(1000, 2) == -1000
    assert carbon.intensity_grams_per_admission(2_070_000, 3000) == 690
    assert carbon.offset_coverage_bps(2_000_000, 500) == 2500
    assert carbon.offset_coverage_bps(0, 500) == 0
    with pytest.raises(ValidationError, match="at least 1"):
        carbon.intensity_grams_per_admission(100, 0)


def test_entry_grams_computed_from_factor(ctx_factory: Ctx) -> None:
    row = factor(ctx_factory)
    recorded = entry(ctx_factory, int(row["id"]))
    assert recorded["grams_co2e"] == 2_070_000
    assert recorded["kg_co2e"] == 2070
    assert recorded["scope"] == "scope_2"


def test_forged_grams_and_retired_factor_refused(ctx_factory: Ctx, store: Store) -> None:
    row = factor(ctx_factory)
    with pytest.raises(ValidationError, match="grams_co2e must be the computed 2070000"):
        store.create(
            "emission_entries",
            {
                "factor_id": row["id"],
                "period_start": "2027-01-01T00:00:00Z",
                "period_end": "2027-02-01T00:00:00Z",
                "quantity": 10_000,
                "grams_co2e": 1,
            },
        )
    carbon.retire_factor(
        ctx_factory("manager"), {"id": str(row["id"]), "at": "2027-02-02T09:00:00Z"}
    )
    with pytest.raises(ConflictError, match="is retired"):
        entry(ctx_factory, int(row["id"]))


def test_entry_period_must_run_forward(ctx_factory: Ctx) -> None:
    row = factor(ctx_factory)
    with pytest.raises(ValidationError, match="period_end must be after"):
        carbon.record(
            ctx_factory("operator"),
            {
                "factor_id": str(row["id"]),
                "period_start": "2027-02-01T00:00:00Z",
                "period_end": "2027-01-01T00:00:00Z",
                "quantity": "10",
            },
        )


def test_summary_by_scope_offsets_and_intensity(ctx_factory: Ctx, store: Store) -> None:
    electricity = factor(ctx_factory)
    entry(ctx_factory, int(electricity["id"]))
    gas = carbon.add_factor(
        ctx_factory("manager"),
        {
            "code": "GAS-2027",
            "scope": "scope_1",
            "source": "natural_gas",
            "unit": "kwh",
            "grams_co2e_per_unit": "183",
            "valid_from": "2027-01-01T00:00:00Z",
        },
    )
    entry(ctx_factory, int(gas["id"]), quantity="5000")
    carbon.add_offset(
        ctx_factory("manager"),
        {
            "provider": "woodland trust",
            "certificate_ref": "CERT-1",
            "kg": "1000",
            "cost_cents": "25000",
            "retired_at": "2027-01-15T09:00:00Z",
        },
    )
    report = carbon.carbon_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC), 3000
    )
    assert report["gross_grams_co2e"] == 2_070_000 + 915_000
    assert report["by_scope_grams"]["scope_1"] == 915_000
    assert report["by_scope_grams"]["scope_2"] == 2_070_000
    assert report["by_scope_grams"]["scope_3"] == 0
    assert report["offset_kg"] == 1000
    assert report["net_grams_co2e"] == 1_985_000
    assert report["intensity_grams_per_admission"] == 995
    assert report["offset_cost_cents"] == 25000


def test_sensitive_carbon_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("carbon entries", "carbon offsets", "carbon summary", "carbon factor-add"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "carbon factors")
    require_permission(ctx_factory("operator").actor, "carbon record")
