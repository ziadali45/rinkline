"""Cricket services: wides re-bowled, tenth wicket closes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import cricket_club as cri
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T11:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int]:
    pitch = cri.add_pitch(store, "PCH-1", "Main square", "grass")
    team = cri.add_team(store, "TM-1", "Rinkside", "Jo")
    bowler = cri.add_player(store, "PLR-1", "Quick Jo", "jo@example.org", "bowler")
    second = cri.add_player(store, "PLR-2", "Spin Sam", "sam@example.org", "bowler")
    batter = cri.add_player(store, "PLR-3", "Opener Wes", "wes@example.org", "batter")
    match = cri.schedule_match(
        store, int(pitch["id"]), int(team["id"]), "Visitors", START, 5, "member"
    )
    assert match["fee_cents"] == 1_100
    cri.start_match(store, int(match["id"]))
    return int(match["id"]), int(bowler["id"]), int(second["id"]), int(batter["id"])


def _ball(
    store: Store,
    match_id: int,
    bowler: int,
    batter: int,
    minute: int,
    runs_off_bat: int = 0,
    extras_kind: str = "none",
    extra_runs: int = 0,
    wicket: int = 0,
) -> dict[str, object]:
    return cri.record_ball(
        store,
        match_id,
        bowler,
        batter,
        runs_off_bat,
        extras_kind,
        extra_runs,
        wicket,
        f"2027-01-17T11:{minute:02d}:00Z",
    )


def test_wide_is_rebowled_at_same_ball_number(store: Store) -> None:
    match_id, bowler, _second, batter = _match(store)
    wide = _ball(store, match_id, bowler, batter, 1, extras_kind="wide", extra_runs=1)
    assert (wide["over_number"], wide["ball_in_over"], wide["runs"]) == (1, 1, 1)
    assert wide["overs"] == "0.0"  # no legal ball yet
    four = _ball(store, match_id, bowler, batter, 2, runs_off_bat=4)
    assert (four["over_number"], four["ball_in_over"], four["runs"]) == (1, 1, 5)
    assert four["overs"] == "0.1"
    assert four["run_rate_hundredths"] == 3_000
    with pytest.raises(ValidationError, match="wide cannot"):
        _ball(store, match_id, bowler, batter, 3, runs_off_bat=1, extras_kind="wide", extra_runs=1)
    position = cri.match_position(store, match_id)
    assert (position["wides"], position["boundaries"], position["deliveries"]) == (1, 1, 2)


def test_tenth_wicket_closes_and_bowlers_alternate(store: Store) -> None:
    match_id, bowler, second, batter = _match(store)
    minute = 0
    for _ in range(6):
        minute += 1
        _ball(store, match_id, bowler, batter, minute, wicket=1)
    with pytest.raises(ValidationError, match="consecutive overs"):
        _ball(store, match_id, bowler, batter, 10, wicket=1)
    closing = None
    for _ in range(4):
        minute += 1
        closing = _ball(store, match_id, second, batter, minute, wicket=1)
    assert closing is not None
    assert closing["innings_closed"] == 1
    assert (closing["wickets"], closing["overs"]) == (10, "1.4")
    assert store.get("cri_matches", match_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        _ball(store, match_id, second, batter, 20)
    bowler_card = cri.player_position(store, bowler)
    assert (bowler_card["wickets_taken"], bowler_card["legal_balls_bowled"]) == (6, 6)


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    kit = cri.add_kit_bag(store, "KIT-1", 4, 4)
    assert kit["helmets"] == 4
    pitch = cri.add_pitch(store, "PCH-9", "Artificial strip", "artificial")
    team = cri.add_team(store, "TM-9", "Seconds", "Sam")
    match = cri.schedule_match(
        store, int(pitch["id"]), int(team["id"]), "Visitors", START, 20, "guest"
    )
    cancelled = cri.cancel_match(store, int(match["id"]), "2027-01-13T11:00:00Z")
    assert cancelled["refund_cents"] == 850
    summary = cri.cricket_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["pitches_by_surface"]["artificial"] == 1
    assert summary["players_by_role"]["bowler"] == 0
    require_permission(ctx_factory("viewer").actor, "cricket quote")
    require_permission(ctx_factory("operator").actor, "cricket ball")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "cricket players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["cricket quote"].handler(
        ctx_factory("viewer"),
        {"overs_limit": "20", "member_kind": "member", "target_runs": "151"},
    )
    assert quote["bowler_over_limit"] == 4
