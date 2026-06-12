"""Pickleball services: rally rotation, games close matches."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import pickleball_club as pkl
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-18T10:00:00Z"


def _match(store: Store, match_format: str = "doubles") -> tuple[int, int]:
    court = pkl.add_court(store, "CRT-1", "Court one", "acrylic")
    player = pkl.add_player(store, "PLR-1", "Dinking Jo", "jo@example.org", 350)
    opponent = pkl.add_player(store, "PLR-2", "Driving Sam", "sam@example.org", 420)
    match = pkl.schedule_match(
        store,
        int(court["id"]),
        int(player["id"]),
        int(opponent["id"]),
        START,
        match_format,
        11,
        "member",
    )
    assert match["fee_cents"] == 600
    pkl.start_match(store, int(match["id"]))
    return int(match["id"]), int(player["id"])


def test_rally_rotation_side_out_scoring(store: Store) -> None:
    match_id, _player_id = _match(store)
    first = pkl.record_rally(store, match_id, "us", "2027-01-17T10:01:00Z")
    assert (first["points"], first["next_serving_side"], first["next_server_number"]) == (
        1,
        "us",
        1,
    )
    second = pkl.record_rally(store, match_id, "them", "2027-01-17T10:02:00Z")
    # Losing as first server: partner serves, no point changes hands.
    assert (second["points"], second["opponent_points"]) == (1, 0)
    assert (second["next_serving_side"], second["next_server_number"]) == ("us", 2)
    third = pkl.record_rally(store, match_id, "them", "2027-01-17T10:03:00Z")
    assert (third["next_serving_side"], third["next_server_number"]) == ("them", 1)
    fourth = pkl.record_rally(store, match_id, "them", "2027-01-17T10:04:00Z")
    assert (fourth["points"], fourth["opponent_points"]) == (1, 1)
    assert fourth["score_call"] == "1-1-1"
    position = pkl.match_position(store, match_id)
    assert (position["rallies_recorded"], position["points"]) == (4, 1)


def test_games_close_match_and_unfinished_refused(store: Store) -> None:
    match_id, player_id = _match(store, "singles")
    with pytest.raises(ValidationError, match="not a finished game"):
        pkl.record_game(store, match_id, 11, 10, "2027-01-17T10:30:00Z")
    first = pkl.record_game(store, match_id, 11, 7, "2027-01-17T10:35:00Z")
    assert (first["games_won"], first["match_closed"]) == (1, 0)
    second = pkl.record_game(store, match_id, 9, 11, "2027-01-17T11:00:00Z")
    assert (second["games_won"], second["opponent_games"]) == (1, 1)
    third = pkl.record_game(store, match_id, 12, 10, "2027-01-17T11:25:00Z")
    assert third["match_closed"] == 1
    assert store.get("pkl_matches", match_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        pkl.record_game(store, match_id, 11, 0, "2027-01-17T11:40:00Z")
    position = pkl.player_position(store, player_id)
    assert (position["rating_band"], position["matches_finished"]) == ("intermediate", 1)


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    paddle = pkl.add_paddle(store, "PDL-1", 240, 120)
    assert paddle["weight_grams"] == 240
    court = pkl.add_court(store, "CRT-9", "Court nine", "wood")
    player = pkl.add_player(store, "PLR-8", "Jo", "jo2@example.org", 300)
    opponent = pkl.add_player(store, "PLR-7", "Sam", "sam2@example.org", 300)
    match = pkl.schedule_match(
        store,
        int(court["id"]),
        int(player["id"]),
        int(opponent["id"]),
        START,
        "singles",
        15,
        "guest",
    )
    cancelled = pkl.cancel_match(store, int(match["id"]), "2027-01-09T10:00:00Z")
    assert cancelled["refund_cents"] == 855
    summary = pkl.pickleball_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["courts_by_surface"]["wood"] == 1
    assert summary["matches_by_format"]["singles"] == 1
    require_permission(ctx_factory("viewer").actor, "pickleball quote")
    require_permission(ctx_factory("operator").actor, "pickleball rally")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "pickleball players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["pickleball quote"].handler(
        ctx_factory("viewer"),
        {"target_points": "11", "member_kind": "member", "rating_hundredths": "350"},
    )
    assert quote["cap_points"] == 15
