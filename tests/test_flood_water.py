"""Flood water: verdict bands and batch freshness rules."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import flood_water
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_flood_water_verdict_bands_and_production_time() -> None:
    assert flood_water.water_verdict(50, 100, 5) == "clear"
    assert flood_water.water_verdict(51, 100, 5) == "caution"
    assert flood_water.water_verdict(50, 300, 5) == "caution"
    assert flood_water.water_verdict(50, 100, 21) == "reject"
    assert flood_water.water_verdict(151, 100, 5) == "reject"
    with pytest.raises(ValidationError, match="must not be negative"):
        flood_water.water_verdict(-1, 100, 5)
    # Ceiling tenths: 1001 litres at 500/h needs 21 tenths, not 20.
    assert flood_water.production_hours_tenths(1000, 500) == 20
    assert flood_water.production_hours_tenths(1001, 500) == 21
    assert flood_water.batch_expiry("2027-01-10T06:00:00Z") == "2027-01-13T06:00:00Z"
    quote = flood_water.quote_production(1001, 500)
    assert quote["production_hours_tenths"] == 21
    assert quote["batch_keep_hours"] == 72


def test_flood_water_batch_needs_fresh_non_reject_test(ctx_factory: Ctx, store: Store) -> None:
    unit = store.create(
        "water_units",
        {
            "code": "RO-1",
            "kind": "reverse_osmosis",
            "capacity_litres_per_hour": 500,
            "installed_at": "2026-06-01T09:00:00Z",
        },
    )
    uid = int(unit["id"])
    with pytest.raises(ConflictError, match="no purity test"):
        flood_water.produce_batch(store, uid, "2027-01-10T06:00:00Z", 800)
    reject = flood_water.record_test(store, uid, "2027-01-09T06:00:00Z", 200, 90, 4)
    assert reject["verdict"] == "reject"
    with pytest.raises(ConflictError, match="latest test is a reject"):
        flood_water.produce_batch(store, uid, "2027-01-10T06:00:00Z", 800)
    clear = flood_water.record_test(store, uid, "2027-01-10T05:00:00Z", 40, 90, 4)
    assert clear["verdict"] == "clear"
    # Eight days after the clear test it is too old to produce from.
    with pytest.raises(ConflictError, match="8 days old"):
        flood_water.produce_batch(store, uid, "2027-01-18T06:00:00Z", 800)
    batch = flood_water.produce_batch(store, uid, "2027-01-17T05:00:00Z", 800)
    assert batch["expires_at"] == "2027-01-20T05:00:00Z"
    assert batch["status"] == "stored"
    with pytest.raises(ValidationError, match="cannot precede"):
        flood_water.use_batch(store, int(batch["id"]), "2027-01-17T04:00:00Z")
    with pytest.raises(ConflictError, match="may not flood ice"):
        flood_water.use_batch(store, int(batch["id"]), "2027-01-20T05:00:01Z")
    used = flood_water.use_batch(store, int(batch["id"]), "2027-01-20T05:00:00Z")
    assert used["status"] == "used"
    # Exactly seven days after the test is still fresh enough.
    stale = flood_water.produce_batch(store, uid, "2027-01-17T05:00:00Z", 300)
    position = flood_water.stock_position(store, datetime(2027, 1, 21, tzinfo=UTC))
    assert position["batches_stored"] == 1
    assert position["litres_fresh"] == 0
    assert position["litres_expired_unmarked"] == 300
    assert position["units_active"] == 1
    summary = flood_water.flood_summary(store, JAN, FEB)
    assert summary["tests"] == 2
    assert summary["by_verdict"] == {"clear": 1, "caution": 0, "reject": 1}
    assert summary["reject_rate_bps"] == 5000
    assert summary["litres_produced"] == 1100
    assert summary["litres_used"] == 800
    assert stale["status"] == "stored"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "floodwater summary")
    require_permission(ctx_factory("operator").actor, "floodwater produce")
    require_permission(ctx_factory("viewer").actor, "floodwater quote")
