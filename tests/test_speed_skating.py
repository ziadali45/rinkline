"""Speed skating: laps, splits, personal bests, and pairs.
Speed-skating tests, split verbatim from the grouped programme file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import speed_skating
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def test_speed_skating_laps_speed_and_split_refusals(store: Store, sheet: Record) -> None:
    assert [speed_skating.laps_for(d) for d in (500, 1000, 1500, 3000, 5000, 10000)] == [
        2,
        3,
        4,
        8,
        13,
        25,
    ]
    with pytest.raises(ValidationError, match="distance_m must be one of"):
        speed_skating.laps_for(750)
    # 500 m in 70 s is 25.7 km/h, reported in tenths.
    assert speed_skating.speed_tenths_kmh(500, 70_000) == 257
    skater = store.create(
        "transponders",
        {"code": "TP-1", "kind": "ankle", "athlete_name": "Ann Fast", "battery_pct": 15},
    )
    race = store.create(
        "speed_races",
        {"sheet_id": sheet["id"], "distance_m": 1000, "starts_at": "2027-01-10T10:00:00Z"},
    )
    rid, tid = int(race["id"]), int(skater["id"])
    with pytest.raises(ValidationError, match="split_ms must be 20000-90000"):
        speed_skating.record_lap(store, rid, tid, 1, 19_999, "2027-01-10T10:01:00Z")
    with pytest.raises(ValidationError, match="lap_number must be 1-3"):
        speed_skating.record_lap(store, rid, tid, 4, 30_000, "2027-01-10T10:01:00Z")
    speed_skating.record_lap(store, rid, tid, 1, 30_000, "2027-01-10T10:01:00Z")
    assert store.get("speed_races", rid)["status"] == "running"
    with pytest.raises(ConflictError, match="already recorded"):
        speed_skating.record_lap(store, rid, tid, 1, 29_000, "2027-01-10T10:02:00Z")
    with pytest.raises(ConflictError, match="result needs 3 laps, 1 recorded"):
        speed_skating.race_result(store, rid, tid)
    speed_skating.record_lap(store, rid, tid, 2, 28_000, "2027-01-10T10:02:00Z")
    speed_skating.record_lap(store, rid, tid, 3, 29_000, "2027-01-10T10:03:00Z")
    result = speed_skating.race_result(store, rid, tid)
    assert result["total_ms"] == 87_000
    assert result["fastest_lap_ms"] == 28_000
    assert result["speed_tenths_kmh"] == 413
    assert [row["code"] for row in speed_skating.low_battery(store, 20)] == ["TP-1"]
    assert speed_skating.low_battery(store, 14) == []
    with pytest.raises(ValidationError, match="floor_pct must be 0-100"):
        speed_skating.low_battery(store, 101)


def test_speed_skating_personal_best_pairs_odd_field_alone(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    totals = {"Ann Fast": 70_000, "Bea Quick": 72_000, "Cat Slow": 74_000}
    ids = {}
    for index, (name, total) in enumerate(totals.items(), start=1):
        skater = store.create(
            "transponders",
            {"code": f"TP-{index}", "kind": "ankle", "athlete_name": name, "battery_pct": 90},
        )
        ids[name] = int(skater["id"])
        race = store.create(
            "speed_races",
            {
                "sheet_id": sheet["id"],
                "distance_m": 500,
                "starts_at": f"2027-01-1{index}T10:00:00Z",
            },
        )
        half = total // 2
        speed_skating.record_lap(store, int(race["id"]), ids[name], 1, half, "2027-01-10T10:01:00Z")
        speed_skating.record_lap(
            store, int(race["id"]), ids[name], 2, total - half, "2027-01-10T10:02:00Z"
        )
    best = speed_skating.personal_best(store, ids["Bea Quick"], 500)
    assert best["total_ms"] == 72_000
    with pytest.raises(ConflictError, match="no complete 1000 m result"):
        speed_skating.personal_best(store, ids["Bea Quick"], 1000)
    seeded = speed_skating.seed_pairs(store, 500)
    assert seeded["pairs"] == [{"pair": 1, "inner": "Ann Fast", "outer": "Bea Quick"}]
    assert seeded["skating_alone"] == "Cat Slow"
    summary = speed_skating.speed_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert summary["races"] == 3
    assert summary["laps_recorded"] == 6
    assert summary["transponders_active"] == 3
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "speedskating result")
    require_permission(ctx_factory("operator").actor, "speedskating lap")
    require_permission(ctx_factory("viewer").actor, "speedskating quote")
