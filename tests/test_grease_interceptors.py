"""Grease interceptors: quarter-depth rule, manifests, surcharge.

A trap is due when fat passes a quarter of its working depth,
emptying is weighed and manifest-bound, and a discharge sample
over the consent limit surcharges by the milligram over.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import grease_interceptors as grease
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
JUN = datetime(2027, 6, 1, tzinfo=UTC)


def _trap(store: Store, label: str = "Kitchen trap") -> Record:
    return store.create(
        "grease_traps",
        {
            "label": label,
            "kind": "passive",
            "location": "main_kitchen",
            "capacity_litres": 500,
            "working_depth_mm": 800,
            "interval_days": 90,
            "price_per_kg_cents": 120,
            "contractor_email": "tanker@grease.example",
            "installed_at": "2027-01-01T09:00:00Z",
        },
    )


def test_fill_share_and_quarter_depth_line() -> None:
    assert grease.fill_basis_points(100, 800) == 1_250
    assert grease.fill_basis_points(200, 800) == 2_500
    assert grease.service_due(199, 800) is False
    assert grease.service_due(200, 800) is True
    assert grease.quote_fill(240, 800)["due"] is True
    with pytest.raises(ValidationError, match="cannot pass the working depth"):
        grease.fill_basis_points(801, 800)


def test_emptying_fee_floor_and_weight() -> None:
    assert grease.emptying_fee_cents(120, 200_000) == 24_000
    assert grease.emptying_fee_cents(120, 10_000) == 12_000
    assert grease.emptying_fee_cents(120, 100_001) == 12_001
    with pytest.raises(ValidationError, match="must be positive"):
        grease.emptying_fee_cents(120, 0)


def test_breach_surcharge_by_milligram_over() -> None:
    assert grease.breach_surcharge_cents(100) == 0
    assert grease.breach_surcharge_cents(80) == 0
    assert grease.breach_surcharge_cents(180) == 2_000
    with pytest.raises(ValidationError, match="must not be negative"):
        grease.breach_surcharge_cents(-1)


def test_reading_crossing_line_marks_trap_due(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    calm = grease.record_reading(store, tid, "2027-02-01T09:00:00Z", 120, "operator-one")
    assert calm["fill_basis_points"] == 1_500
    assert calm["due"] is False
    assert calm["trap_status"] == "in_service"
    due = grease.record_reading(store, tid, "2027-03-01T09:00:00Z", 220, "operator-one")
    assert due["fill_basis_points"] == 2_750
    assert due["due"] is True
    assert due["trap_status"] == "due"


def test_service_returns_trap_and_sets_next_due(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    grease.record_reading(store, tid, "2027-03-01T09:00:00Z", 220, "operator-one")
    service = grease.service_trap(store, tid, "2027-03-05T09:00:00Z", 200_000, "MAN-100")
    assert service["fee_cents"] == 24_000
    assert service["next_due_at"] == "2027-06-03T09:00:00Z"
    assert service["trap_status"] == "in_service"


def test_waste_over_capacity_and_reused_manifest_refused(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    with pytest.raises(ConflictError, match="passes the trap capacity"):
        grease.service_trap(store, tid, "2027-03-05T09:00:00Z", 500_001, "MAN-101")
    grease.service_trap(store, tid, "2027-03-05T09:00:00Z", 200_000, "MAN-100")
    other = _trap(store, "Cafe trap")
    with pytest.raises(ConflictError, match="already papers"):
        grease.service_trap(store, int(other["id"]), "2027-03-06T09:00:00Z", 50_000, "MAN-100")


def test_sample_breach_recorded_with_surcharge(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    clean = grease.record_sample(store, tid, "2027-02-01T09:00:00Z", 90, "LAB-1")
    assert clean["breach"] is False
    assert clean["surcharge_cents"] == 0
    dirty = grease.record_sample(store, tid, "2027-03-01T09:00:00Z", 260, "LAB-2")
    assert dirty["breach"] is True
    assert dirty["surcharge_cents"] == 4_000


def test_overdue_judged_at_stated_date(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    assert grease.overdue_traps(store, datetime(2027, 3, 15, tzinfo=UTC)) == []
    overdue = grease.overdue_traps(store, datetime(2027, 4, 15, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["trap_id"] == tid
    assert overdue[0]["days_overdue"] == 13
    grease.service_trap(store, tid, "2027-04-16T09:00:00Z", 100_000, "MAN-200")
    assert grease.overdue_traps(store, datetime(2027, 5, 1, tzinfo=UTC)) == []


def test_position_and_summary(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    grease.record_reading(store, tid, "2027-02-01T09:00:00Z", 220, "operator-one")
    grease.service_trap(store, tid, "2027-02-05T09:00:00Z", 200_000, "MAN-300")
    grease.record_sample(store, tid, "2027-02-10T09:00:00Z", 180, "LAB-9")
    position = grease.trap_position(store, tid)
    assert position["latest_fill_basis_points"] == 2_750
    assert position["waste_grams"] == 200_000
    assert position["fees_cents"] == 24_000
    assert position["breaches"] == 1
    assert position["surcharges_cents"] == 2_000
    summary = grease.grease_summary(store, JAN, JUN)
    assert summary["traps"] == 1
    assert summary["readings_due"] == 1
    assert summary["services"] == 1
    assert summary["surcharges_cents"] == 2_000


def test_grease_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "greasetraps quote")
    require_permission(ctx_factory("operator").actor, "greasetraps reading")
    for command in ("greasetraps traps", "greasetraps service", "greasetraps sample"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_sample_trend_mean_worst_and_breaches(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    empty = grease.sample_trend(store, tid)
    assert empty["samples"] == 0
    assert empty["latest_mg_per_litre"] is None
    grease.record_sample(store, tid, "2027-02-01T09:00:00Z", 180, "LAB-1")
    grease.record_sample(store, tid, "2027-03-01T09:00:00Z", 60, "LAB-2")
    trend = grease.sample_trend(store, tid)
    assert trend["samples"] == 2
    assert trend["latest_mg_per_litre"] == 60
    assert trend["worst_mg_per_litre"] == 180
    assert trend["mean_mg_per_litre_tenths"] == 1_200
    assert trend["breaches"] == 1


def test_location_position_settles_kitchen_blame(store: Store) -> None:
    trap = _trap(store)
    tid = int(trap["id"])
    grease.service_trap(store, tid, "2027-02-05T09:00:00Z", 200_000, "MAN-400")
    grease.record_sample(store, tid, "2027-02-10T09:00:00Z", 180, "LAB-10")
    position = grease.location_position(store, "main_kitchen")
    assert position["traps"] == 1
    assert position["waste_grams"] == 200_000
    assert position["breaches"] == 1
    assert position["surcharges_cents"] == 2_000
    with pytest.raises(ValidationError, match="unknown location"):
        grease.location_position(store, "roof")
