"""Pest control: activity scores, station readings, treatment.

Basis points, grams, and bait percent are asserted exactly; a
station read twice on one visit must be refused, not averaged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import pest_control as pests
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def station(ctx: Ctx, code: str = "PS-1", area: str = "kitchen") -> Record:
    return pests.add_station(
        ctx("manager"),
        {"code": code, "area": area, "location": "under counter", "target_pest": "mouse"},
    )


def visit(ctx: Ctx, **over: str) -> Record:
    values = {
        "visited_at": "2027-03-01T08:00:00Z",
        "technician": "pest co",
        "stations_checked": "40",
        "stations_with_take": "1",
        "take_grams": "5",
        "station_codes": "PS-1",
    }
    values.update(over)
    result: Record = pests.visit(ctx("operator"), values)
    return result


def test_activity_and_due_arithmetic_exact() -> None:
    assert pests.activity_bps(3, 40) == 750
    assert pests.activity_bps(0, 40) == 0
    assert pests.activity_bps(40, 40) == 10_000
    assert pests.check_due("2027-01-01T00:00:00Z", "kitchen") == "2027-01-29T00:00:00Z"
    assert pests.check_due("2027-01-01T00:00:00Z", "roof") == "2027-02-26T00:00:00Z"
    assert pests.bait_needs_refill(25) is True
    assert pests.bait_needs_refill(26) is False
    with pytest.raises(ValidationError, match="at least one station"):
        pests.activity_bps(0, 0)
    with pytest.raises(ValidationError, match="cannot pass"):
        pests.activity_bps(41, 40)


def test_visit_treatment_threshold(ctx_factory: Ctx) -> None:
    station(ctx_factory)
    quiet = visit(ctx_factory)
    assert quiet["activity_bps"] == 250
    assert quiet["treatment_justified"] is False
    with pytest.raises(ConflictError, match="justification required"):
        pests.treat(
            ctx_factory("manager"),
            {
                "visit_id": str(quiet["id"]),
                "treated_at": "2027-03-01T09:00:00Z",
                "method": "baiting",
            },
        )
    treated = pests.treat(
        ctx_factory("manager"),
        {
            "visit_id": str(quiet["id"]),
            "treated_at": "2027-03-01T09:00:00Z",
            "method": "baiting",
            "justification": "droppings in dry store",
            "cost_cents": "12000",
        },
    )
    assert treated["cost_cents"] == 12000
    busy = visit(
        ctx_factory,
        visited_at="2027-03-29T08:00:00Z",
        stations_with_take="8",
        take_grams="60",
    )
    assert busy["activity_bps"] == 2000
    assert busy["treatment_justified"] is True


def test_station_reading_restarts_clock_and_refuses_duplicate(
    ctx_factory: Ctx, store: Store
) -> None:
    row = station(ctx_factory)
    seen = visit(ctx_factory)
    entry = pests.station_reading(
        ctx_factory("operator"),
        {
            "station_id": str(row["id"]),
            "visit_id": str(seen["id"]),
            "read_at": "2027-03-01T08:30:00Z",
            "take_grams": "12",
            "bait_remaining_pct": "20",
        },
    )
    assert entry["has_take"] is True
    assert entry["needs_refill"] is True
    assert store.get("pest_stations", int(row["id"]))["last_checked_at"] == ("2027-03-01T08:30:00Z")
    with pytest.raises(ConflictError, match="already read"):
        pests.station_reading(
            ctx_factory("operator"),
            {
                "station_id": str(row["id"]),
                "visit_id": str(seen["id"]),
                "read_at": "2027-03-01T08:45:00Z",
                "take_grams": "1",
                "bait_remaining_pct": "19",
            },
        )


def test_proofing_overdue_and_summary(ctx_factory: Ctx, store: Store) -> None:
    station(ctx_factory, code="PS-2", area="cafe")
    overdue = pests.overdue_stations(store, datetime(2027, 3, 1, tzinfo=UTC))
    assert overdue[0]["code"] == "PS-2"
    assert overdue[0]["days_overdue"] is None
    defect = pests.proofing(
        ctx_factory("operator"),
        {"area": "kitchen", "defect": "gap under rear door", "found_at": "2027-03-01T08:00:00Z"},
    )
    assert defect["deadline_at"] == "2027-03-31T08:00:00Z"
    report = pests.pest_summary(
        store, datetime(2027, 3, 1, tzinfo=UTC), datetime(2027, 5, 1, tzinfo=UTC)
    )
    assert report["open_proofing"] == 1
    assert report["proofing_overdue"] == 1
    assert report["stations_by_area"]["cafe"] == 1
    assert report["stations_by_area"]["kitchen"] == 0
    closed = pests.close_proofing(
        ctx_factory("manager"),
        {"id": str(defect["id"]), "fix": "brush strip fitted", "at": "2027-03-20T09:00:00Z"},
    )
    assert closed["status"] == "closed"
    assert closed["fix"] == "brush strip fitted"


def test_sensitive_pest_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("pests stations", "pests readings", "pests treat", "pests summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("operator").actor, "pests station-reading")
    require_permission(ctx_factory("viewer").actor, "pests overdue")
