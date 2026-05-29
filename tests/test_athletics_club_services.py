"""Athletics services: results, wind, disqualification, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import athletics_club as ath
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T09:30:00Z"


def _meet(store: Store) -> tuple[int, int]:
    track = ath.add_track(store, "TRK-1", "North track", 8, "synthetic")
    athlete = ath.add_athlete(store, "ATH-1", "Swift Sue", "sue@example.org", "senior")
    meet = ath.schedule_meet(store, "MEET-1", "Winter meet", int(track["id"]), START)
    ath.start_meet(store, int(meet["id"]))
    return int(meet["id"]), int(athlete["id"])


def test_sprint_result_points_and_wind_flag(store: Store) -> None:
    meet_id, athlete_id = _meet(store)
    entry = ath.enter_event(store, meet_id, athlete_id, "sprint_100", "member")
    assert entry["fee_cents"] == 900
    start = ath.record_start(store, int(entry["id"]), 145, "2027-01-17T10:05:00Z")
    assert start["entry_disqualified"] == 0
    result = ath.record_result(store, int(entry["id"]), 1_250, 25, "2027-01-17T10:05:01Z")
    assert result["points"] == 1_000
    assert result["wind_legal"] == 0  # 2.5 m/s following wind
    assert result["entry_closed"] == 1
    stored = store.get("ath_entries", int(entry["id"]))
    assert (stored["status"], stored["best_mark"], stored["points"]) == (
        "finished",
        1_250,
        1_000,
    )
    with pytest.raises(ConflictError, match="already entered"):
        ath.enter_event(store, meet_id, athlete_id, "sprint_100", "member")


def test_false_start_disqualifies_and_blocks_result(store: Store) -> None:
    meet_id, athlete_id = _meet(store)
    entry = ath.enter_event(store, meet_id, athlete_id, "sprint_200", "guest")
    start = ath.record_start(store, int(entry["id"]), 85, "2027-01-17T11:00:00Z")
    assert start["false_start"] == 1
    assert start["entry_disqualified"] == 1
    assert store.get("ath_entries", int(entry["id"]))["status"] == "disqualified"
    with pytest.raises(ConflictError, match="disqualified"):
        ath.record_result(store, int(entry["id"]), 2_800, 0, "2027-01-17T11:00:01Z")
    position = ath.athlete_position(store, athlete_id)
    assert position["disqualifications"] == 1


def test_field_attempts_keep_best_mark_and_close_on_third(store: Store) -> None:
    meet_id, athlete_id = _meet(store)
    entry = ath.enter_event(store, meet_id, athlete_id, "long_jump", "member")
    entry_id = int(entry["id"])
    with pytest.raises(ValidationError, match="starter"):
        ath.record_start(store, entry_id, 150, "2027-01-17T12:00:00Z")
    first = ath.record_result(store, entry_id, 6_200, 10, "2027-01-17T12:05:00Z")
    assert (first["best_mark"], first["entry_closed"]) == (6_200, 0)
    second = ath.record_result(store, entry_id, 6_500, 30, "2027-01-17T12:15:00Z")
    assert (second["best_mark"], second["entry_points"]) == (6_500, 500)
    third = ath.record_result(store, entry_id, 6_400, 0, "2027-01-17T12:25:00Z")
    assert third["entry_closed"] == 1
    assert third["best_mark"] == 6_500  # the shorter jump does not replace it
    position = ath.athlete_position(store, athlete_id)
    assert (position["points"], position["wind_assisted"]) == (500, 1)
    meet = ath.meet_position(store, meet_id)
    assert meet["entries_by_event"]["long_jump"] == 1
    assert ath.finish_meet(store, meet_id)["status"] == "finished"


def test_withdrawal_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    meet_id, athlete_id = _meet(store)
    entry = ath.enter_event(store, meet_id, athlete_id, "shot_put", "junior")
    withdrawn = ath.withdraw_entry(store, int(entry["id"]), "2027-01-09T10:00:00Z")
    assert withdrawn["refund_cents"] == 450
    summary = ath.athletics_summary(store, JAN, FEB)
    assert summary["meets"] == 1
    assert summary["entries_by_event"]["shot_put"] == 1
    qualifying = ath.qualifying_position(store, meet_id, "senior")
    assert (qualifying["qualifying_points"], qualifying["qualifiers"]) == (800, 0)
    track_id = int(store.get("ath_meets", meet_id)["track_id"])
    track = ath.track_position(store, track_id)
    assert (track["meets"], track["entries_finished"]) == (1, 0)
    event_pos = ath.event_position(store, "shot_put")
    assert (event_pos["entries"], event_pos["best_mark"]) == (1, 0)
    require_permission(ctx_factory("viewer").actor, "athletics quote")
    require_permission(ctx_factory("operator").actor, "athletics result")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "athletics athletes")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["athletics quote"].handler(
        ctx_factory("viewer"),
        {
            "event_kind": "long_jump",
            "member_kind": "member",
            "mark": "6500",
            "wind_tenths": "15",
        },
    )
    assert quote["points"] == 500
