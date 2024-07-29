"""Utilities: exact cost, monotonic readings, anomaly flags."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import utilities
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def meter(ctx: Ctx, code: str = "ELEC1") -> Record:
    return utilities.add_meter(
        ctx("manager"),
        {
            "code": code,
            "kind": "electricity",
            "unit": "kWh",
            "multiplier": "10",
            "milli_cents_per_unit": "24500",
            "initial_reading": "1000",
            "installed_at": "2027-01-01T00:00:00Z",
        },
    )


def reading(ctx: Ctx, entry_meter: Record, at: str, value: str, estimated: str = "false") -> Record:
    return utilities.record(
        ctx("operator"),
        {
            "meter_id": str(entry_meter["id"]),
            "read_at": at,
            "reading_value": value,
            "estimated": estimated,
            "reader_name": "Rita Reader",
        },
    )


def test_cost_arithmetic_half_up() -> None:
    # 100 units x multiplier 10 x 24500 milli-cents = 24,500 cents.
    assert utilities.cost_cents(100, 10, 24_500) == 24_500
    assert utilities.cost_cents(1, 1, 1_500) == 2  # 1.5 cents rounds up
    assert utilities.cost_cents(1, 1, 1_499) == 1


def test_unit_must_match_kind(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="reads in kWh"):
        utilities.add_meter(
            ctx_factory("manager"),
            {
                "code": "BAD1",
                "kind": "electricity",
                "unit": "m3",
                "multiplier": "1",
                "milli_cents_per_unit": "100",
                "initial_reading": "0",
                "installed_at": "2027-01-01T00:00:00Z",
            },
        )


def test_consumption_cost_and_backwards_refusal(ctx_factory: Ctx) -> None:
    entry_meter = meter(ctx_factory)
    first = reading(ctx_factory, entry_meter, "2027-02-01T09:00:00Z", "1100")
    assert first["consumed_units"] == 1_000
    assert first["cost_cents"] == 24_500
    with pytest.raises(ValidationError, match="goes backwards"):
        reading(ctx_factory, entry_meter, "2027-03-01T09:00:00Z", "1050")
    with pytest.raises(ValidationError, match="later than the previous"):
        reading(ctx_factory, entry_meter, "2027-01-15T09:00:00Z", "1200")


def test_anomaly_flags_spike_but_estimates_do_not(ctx_factory: Ctx) -> None:
    entry_meter = meter(ctx_factory)
    reading(ctx_factory, entry_meter, "2027-02-01T09:00:00Z", "1100")  # 1000 units
    spike = reading(ctx_factory, entry_meter, "2027-03-01T09:00:00Z", "1300")  # 2000
    assert spike["anomaly"] == 1
    estimate = reading(ctx_factory, entry_meter, "2027-04-01T09:00:00Z", "1900", estimated="true")
    assert estimate["anomaly"] == 0


def test_void_only_latest_and_retire_with_final(ctx_factory: Ctx) -> None:
    entry_meter = meter(ctx_factory)
    first = reading(ctx_factory, entry_meter, "2027-02-01T09:00:00Z", "1100")
    second = reading(ctx_factory, entry_meter, "2027-03-01T09:00:00Z", "1200")
    with pytest.raises(ConflictError, match="only the latest"):
        utilities.void_reading(
            ctx_factory("manager"), {"id": str(first["id"]), "at": "2027-03-02T09:00:00Z"}
        )
    utilities.void_reading(
        ctx_factory("manager"), {"id": str(second["id"]), "at": "2027-03-02T09:00:00Z"}
    )
    retired = utilities.retire(
        ctx_factory("manager"),
        {"id": str(entry_meter["id"]), "at": "2027-03-05T09:00:00Z", "final_reading": "1150"},
    )
    assert retired["status"] == "retired"
    latest = utilities.latest(ctx_factory("viewer"), {"kind": "electricity"})
    assert latest[0]["last_reading"] == 1150


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry_meter = meter(ctx_factory)
    reading(ctx_factory, entry_meter, "2027-02-01T09:00:00Z", "1100")
    report = utilities.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["by_kind"]["electricity"]["consumed_units"] == 1_000
    assert report["total_cost_cents"] == 24_500
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "utilities retire")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "utilities record")
