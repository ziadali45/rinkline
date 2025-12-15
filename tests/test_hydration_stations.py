"""Per-slice tests for hydration_stations, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import hydration_stations
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_hydration_flush_and_filter_boundaries() -> None:
    assert hydration_stations.flush_passes(2, 250) is True
    assert hydration_stations.flush_passes(2, 251) is False
    assert hydration_stations.flush_passes(1, 100) is False
    assert hydration_stations.filter_due(5000, 5000) is True
    assert hydration_stations.filter_due(4999, 5000) is False


def test_hydration_meter_filter_due_flush_and_change(ctx_factory: Ctx, store: Store) -> None:
    station = hydration_stations.register_station(
        store, "HYD-1", "bottle_refill", "concourse", 5000
    )
    sid = int(station["id"])
    first = hydration_stations.record_reading(
        store, sid, "2027-01-10T09:00:00Z", 3200, "operator-one"
    )
    assert first["dispensed_litres"] == 3200
    assert first["litres_since_filter"] == 3200
    with pytest.raises(ConflictError, match="meters do not run backwards"):
        hydration_stations.record_reading(store, sid, "2027-01-11T09:00:00Z", 3100, "operator-one")
    due = hydration_stations.record_reading(
        store, sid, "2027-01-17T09:00:00Z", 5000, "operator-one"
    )
    assert due["dispensed_litres"] == 1800
    assert store.get("hydration_stations", sid)["status"] == "filter_due"
    position = hydration_stations.station_position(store, sid)
    assert position["filter_litres_left"] == 0
    warm = hydration_stations.flush_station(
        store, sid, "2027-01-17T10:00:00Z", 3, 280, "operator-one"
    )
    assert warm["passed"] == 0
    assert warm["station_status"] == "out_of_service"
    # A passing flush returns it to filter-due, not straight to service.
    flushed = hydration_stations.flush_station(
        store, sid, "2027-01-17T11:00:00Z", 3, 180, "operator-one"
    )
    assert flushed["station_status"] == "filter_due"
    hydration_stations.change_filter(
        store, sid, "2027-01-18T09:00:00Z", "carbon_block", 6500, "operator-one"
    )
    assert store.get("hydration_stations", sid)["status"] == "in_service"
    assert hydration_stations.station_position(store, sid)["litres_since_filter"] == 0
    summary = hydration_stations.hydration_summary(store, JAN, FEB)
    assert summary["litres_dispensed"] == 5000
    assert summary["flushes_failed"] == 1
    assert summary["filter_cost_cents"] == 6500
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "hydration filter-change")
    require_permission(ctx_factory("viewer").actor, "hydration position")
