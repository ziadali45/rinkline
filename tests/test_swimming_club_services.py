"""Swimming services: seeding, results, disqualifications, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import swimming_club as swim
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T09:00:00Z"


def _gala(store: Store, lanes: int = 4) -> int:
    pool = swim.add_pool(store, "SW-1", "Main pool", 25, lanes)
    gala = swim.schedule_gala(store, "GALA-1", "Winter gala", int(pool["id"]), START)
    return int(gala["id"])


def _entry(store: Store, gala_id: int, index: int, entry_time_cs: int) -> tuple[int, int]:
    swimmer = swim.add_swimmer(
        store, f"SWF-{index}", f"Swimmer {index}", f"swimmer{index}@example.org", "seniors"
    )
    entry = swim.enter_event(
        store, gala_id, int(swimmer["id"]), "freestyle", 100, "member", entry_time_cs
    )
    assert entry["fee_cents"] == 450
    return int(entry["id"]), int(swimmer["id"])


def test_seeding_fastest_heat_last_no_time_behind(store: Store) -> None:
    gala_id = _gala(store, lanes=4)
    times = [6_500, 6_100, 6_300, 0, 6_200, 6_400]
    entries = [_entry(store, gala_id, index, time)[0] for index, time in enumerate(times, 1)]
    seeded = swim.seed_event(store, gala_id, "freestyle", 100)
    by_entry = {row["entry_id"]: (row["heat_number"], row["lane"]) for row in seeded["seeded"]}
    # Fastest (6100) heads the last heat in the middle lane.
    assert by_entry[entries[1]] == (2, 2)
    assert by_entry[entries[4]] == (2, 3)
    assert by_entry[entries[2]] == (2, 1)
    assert by_entry[entries[5]] == (2, 4)
    # The slowest timed swimmer and the no-time entry race first.
    assert by_entry[entries[0]] == (1, 2)
    assert by_entry[entries[3]] == (1, 3)
    with pytest.raises(ConflictError, match="already entered"):
        swimmer_id = store.get("swim_entries", entries[0])["swimmer_id"]
        swim.enter_event(store, gala_id, int(swimmer_id), "freestyle", 100, "member", 6_000)


def test_result_splits_points_qualifying_and_dq(store: Store) -> None:
    gala_id = _gala(store)
    entry_id, swimmer_id = _entry(store, gala_id, 1, 6_300)
    other_id, _other = _entry(store, gala_id, 2, 6_400)
    swim.seed_event(store, gala_id, "freestyle", 100)
    # Results wait for the gala to start.
    with pytest.raises(ConflictError, match="is scheduled"):
        swim.record_result(store, entry_id, 1, "3010,3120", 0, "", "2027-01-17T09:05:00Z")
    swim.start_gala(store, gala_id)
    result = swim.record_result(store, entry_id, 1, "3010,3120", 0, "", "2027-01-17T09:05:00Z")
    assert result["total_cs"] == 6_130
    assert result["points"] == 9
    assert result["qualified"] == 1  # inside the 6200 standard
    assert result["improvement_cs"] == 170
    assert store.get("swim_entries", entry_id)["status"] == "finished"
    with pytest.raises(ValidationError, match="needs its reason"):
        swim.record_result(store, other_id, 2, "3200,3300", 1, "", "2027-01-17T09:06:00Z")
    dq = swim.record_result(
        store, other_id, 2, "3200,3300", 1, "false start", "2027-01-17T09:06:00Z"
    )
    assert dq["points"] == 0
    assert dq["qualified"] == 0
    position = swim.swimmer_position(store, swimmer_id)
    assert (position["wins"], position["points"], position["disqualifications"]) == (1, 9, 0)
    gala = swim.gala_position(store, gala_id)
    assert (gala["entries_finished"], gala["results"], gala["points"]) == (2, 2, 9)
    finished = swim.finish_gala(store, gala_id)
    assert finished["status"] == "finished"


def test_withdrawal_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    gala_id = _gala(store)
    entry_id, _swimmer_id = _entry(store, gala_id, 1, 6_300)
    withdrawn = swim.withdraw_entry(store, entry_id, "2027-01-11T09:00:00Z")
    assert withdrawn["refund_cents"] == 360  # 450 at the 80% tier
    second_id, _second = _entry(store, gala_id, 2, 6_100)
    swim.seed_event(store, gala_id, "freestyle", 100)
    swim.start_gala(store, gala_id)
    swim.record_result(store, second_id, 1, "3000,3100", 0, "", "2027-01-17T09:05:00Z")
    summary = swim.swimming_summary(store, JAN, FEB)
    assert summary["galas"] == 1
    assert summary["results"] == 1
    assert summary["entries_by_stroke"]["freestyle"] == 2
    require_permission(ctx_factory("viewer").actor, "swimming quote")
    require_permission(ctx_factory("operator").actor, "swimming result")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "swimming swimmers")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["swimming quote"].handler(
        ctx_factory("viewer"),
        {"stroke": "freestyle", "distance_m": "100", "member_kind": "member", "lanes": "8"},
    )
    assert quote["fastest_lane"] == 4
