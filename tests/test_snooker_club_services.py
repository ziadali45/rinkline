"""Snooker services: frames close matches, breaks update bests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import snooker_club as snk
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-18T19:00:00Z"


def _match(store: Store, target: int = 2) -> tuple[int, int, int]:
    table = snk.add_table(store, "TBL-1", "Match table", "green")
    player = snk.add_player(store, "PLR-1", "Century Jo", "jo@example.org", 10)
    opponent = snk.add_player(store, "PLR-2", "Safety Sam", "sam@example.org", 35)
    match = snk.schedule_match(
        store,
        int(table["id"]),
        int(player["id"]),
        int(opponent["id"]),
        START,
        "member",
        target,
    )
    assert match["handicap_start"] == 25
    assert match["fee_cents"] == 900
    snk.start_match(store, int(match["id"]))
    return int(match["id"]), int(player["id"]), int(opponent["id"])


def test_frames_close_match_at_target(store: Store) -> None:
    match_id, _player_id, _opponent_id = _match(store)
    first = snk.record_frame(store, match_id, 70, 40, 52, "2027-01-17T19:40:00Z")
    assert (first["frames_won"], first["match_closed"]) == (1, 0)
    with pytest.raises(ValidationError, match="re-spotted black"):
        snk.record_frame(store, match_id, 50, 50, 20, "2027-01-17T20:00:00Z")
    second = snk.record_frame(store, match_id, 30, 65, 40, "2027-01-17T20:30:00Z")
    assert (second["frames_won"], second["opponent_frames"]) == (1, 1)
    third = snk.record_frame(store, match_id, 80, 20, 64, "2027-01-17T21:00:00Z")
    assert third["match_closed"] == 1
    assert store.get("snk_matches", match_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        snk.record_frame(store, match_id, 70, 40, 10, "2027-01-17T21:30:00Z")
    position = snk.match_position(store, match_id)
    assert (position["frames_recorded"], position["highest_break"]) == (3, 64)


def test_break_century_updates_registered_best(store: Store) -> None:
    match_id, player_id, opponent_id = _match(store)
    colours = ",".join(["red", "black"] * 15)
    made = snk.record_break(store, match_id, player_id, colours, "2027-01-17T19:20:00Z")
    assert (made["points"], made["century"], made["new_best"]) == (120, 1, 1)
    assert store.get("snk_players", player_id)["best_break"] == 120
    small = snk.record_break(store, match_id, player_id, "red,blue,red", "2027-01-17T19:50:00Z")
    assert (small["points"], small["new_best"]) == (7, 0)
    with pytest.raises(ValidationError, match="expected a red"):
        snk.record_break(store, match_id, opponent_id, "black,red", "2027-01-17T20:00:00Z")
    outsider = snk.add_player(store, "PLR-9", "Watching Wes", "wes@example.org", 0)
    with pytest.raises(ValidationError, match="only the two match players"):
        snk.record_break(store, match_id, int(outsider["id"]), "red,black", "2027-01-17T20:05:00Z")
    position = snk.player_position(store, player_id)
    assert (position["breaks_recorded"], position["centuries"]) == (2, 1)
    assert position["break_points"] == 127


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    cue = snk.add_cue(store, "CUE-1", 520, 95)
    assert cue["weight_grams"] == 520
    table = snk.add_table(store, "TBL-9", "Side table", "blue")
    player = snk.add_player(store, "PLR-8", "Jo", "jo2@example.org", 0)
    opponent = snk.add_player(store, "PLR-7", "Sam", "sam2@example.org", 0)
    match = snk.schedule_match(
        store, int(table["id"]), int(player["id"]), int(opponent["id"]), START, "guest", 3
    )
    cancelled = snk.cancel_match(store, int(match["id"]), "2027-01-09T19:00:00Z")
    assert cancelled["refund_cents"] == 1_260
    summary = snk.snooker_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["tables_by_cloth"]["blue"] == 1
    assert summary["fees_cents"] == 0  # the only match was cancelled
    require_permission(ctx_factory("viewer").actor, "snooker quote")
    require_permission(ctx_factory("operator").actor, "snooker frame")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "snooker players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["snooker quote"].handler(
        ctx_factory("viewer"),
        {"player_handicap": "10", "opponent_handicap": "35", "member_kind": "member"},
    )
    assert quote["handicap_start"] == 25
