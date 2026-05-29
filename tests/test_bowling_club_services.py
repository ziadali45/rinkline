"""Bowling services: pending frames settle, games close, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import bowling_club as bowl
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T19:00:00Z"
CLASSIC_FIRST = (10, 7, 9, 10, 0, 8, 0, 10, 10, 10)
CLASSIC_SECOND = (0, 3, 0, 0, 8, 2, 6, 0, 0, 8)
CLASSIC_THIRD = (0, 0, 0, 0, 0, 0, 0, 0, 0, 1)
CLASSIC = tuple(zip(CLASSIC_FIRST, CLASSIC_SECOND, CLASSIC_THIRD, strict=True))


def _game(store: Store) -> tuple[int, int]:
    lane = bowl.add_lane(store, "LANE-1", "Lane one", "house")
    bowler = bowl.add_bowler(store, "BWL-1", "Strike Sara", "sara@example.org", 170)
    league = bowl.add_league(store, "LG-1", "Winter league", "2027-01-05T19:00:00Z")
    game = bowl.schedule_game(
        store, int(lane["id"]), int(bowler["id"]), int(league["id"]), START, "member"
    )
    assert game["handicap_pins"] == 45
    assert game["fee_cents"] == 700
    bowl.start_game(store, int(game["id"]))
    return int(game["id"]), int(bowler["id"])


def test_pending_strike_settles_when_balls_arrive(store: Store) -> None:
    game_id, _bowler_id = _game(store)
    first = bowl.record_frame(store, game_id, 10, 0, 0, "2027-01-17T19:05:00Z")
    assert first["cumulative_score"] == 0  # pending, not yet scored
    assert first["settled_frames"] == 0
    second = bowl.record_frame(store, game_id, 7, 3, 0, "2027-01-17T19:10:00Z")
    assert second["settled_frames"] == 1  # the strike settles at 20
    stored = store.list("bowl_frames", where={"game_id": game_id}, order="frame_number")
    assert [row["cumulative_score"] for row in stored] == [20, 0]
    with pytest.raises(ValidationError, match="share one rack"):
        bowl.record_frame(store, game_id, 7, 4, 0, "2027-01-17T19:15:00Z")


def test_tenth_frame_closes_game_with_handicap(store: Store) -> None:
    game_id, bowler_id = _game(store)
    closing = None
    for number, (first, second, third) in enumerate(CLASSIC, start=1):
        closing = bowl.record_frame(
            store, game_id, first, second, third, f"2027-01-17T19:{number:02d}:00Z"
        )
    assert closing is not None
    assert closing["game_closed"] == 1
    assert closing["total_pins"] == 167
    assert closing["total_with_handicap"] == 212
    game = store.get("bowl_games", game_id)
    assert (game["status"], game["total_pins"]) == ("finished", 167)
    with pytest.raises(ConflictError, match="finished"):
        bowl.record_frame(store, game_id, 0, 0, 0, "2027-01-17T20:00:00Z")
    position = bowl.bowler_position(store, bowler_id)
    assert position["best_total_pins"] == 167
    assert position["average_total_pins"] == 167
    assert position["strikes"] == 5
    card = bowl.game_position(store, game_id)
    assert card["cumulative_scores"][-1] == 167
    assert card["settled_frames"] == 10


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    shoes = bowl.add_shoes(store, "SHOE-1", 425)
    assert shoes["size_tenths"] == 425
    lane = bowl.add_lane(store, "LANE-9", "Lane nine", "sport")
    bowler = bowl.add_bowler(store, "BWL-9", "Spare Sam", "sam@example.org", 220)
    league = bowl.add_league(store, "LG-9", "Spring league", "2027-01-06T19:00:00Z")
    game = bowl.schedule_game(
        store, int(lane["id"]), int(bowler["id"]), int(league["id"]), START, "guest"
    )
    assert game["handicap_pins"] == 0
    cancelled = bowl.cancel_game(store, int(game["id"]), "2027-01-09T19:00:00Z")
    assert cancelled["refund_cents"] == 990
    summary = bowl.bowling_summary(store, JAN, FEB)
    assert summary["games"] == 1
    assert summary["lanes_by_pattern"]["sport"] == 1
    series = bowl.series_position(store, int(bowler["id"]))
    assert (series["games_in_series"], series["series_complete"]) == (0, 0)
    league_pos = bowl.league_position(store, int(league["id"]))
    assert (league_pos["games"], league_pos["frames"]) == (1, 0)
    lane_pos = bowl.lane_position(store, int(lane["id"]))
    assert (lane_pos["games"], lane_pos["pins"]) == (1, 0)
    require_permission(ctx_factory("viewer").actor, "bowling quote")
    require_permission(ctx_factory("operator").actor, "bowling frame")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "bowling bowlers")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["bowling quote"].handler(
        ctx_factory("viewer"),
        {"average_pins": "170", "member_kind": "member", "scratch_total": "167"},
    )
    assert quote["total_with_handicap"] == 212
