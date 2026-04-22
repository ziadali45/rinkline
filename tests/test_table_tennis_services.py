"""Table tennis services: games, deciding game, bats, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import table_tennis as pong
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T12:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int]:
    table = pong.add_table(store, "TT-1", "Hall table", 25)
    assert table["net_height_tenths_mm"] == 1_525
    one = pong.add_player(store, "TP-1", "Loop Lena", "lena@example.org", 1_800, "shakehand")
    two = pong.add_player(store, "TP-2", "Chop Chad", "chad@example.org", 1_950, "chopper")
    match = pong.schedule_match(
        store, int(table["id"]), int(one["id"]), int(two["id"]), "member", 5, START
    )
    assert match["fee_cents"] == 550
    pong.start_match(store, int(match["id"]))
    return int(match["id"]), int(table["id"]), int(one["id"]), int(two["id"])


def test_games_close_match_and_move_ratings(store: Store) -> None:
    match_id, table_id, one, two = _match(store)
    with pytest.raises(ValidationError, match="not a finished game"):
        pong.record_game(store, match_id, 12, 9, 8, "2027-01-10T10:10:00Z")
    first = pong.record_game(store, match_id, 11, 9, 8, "2027-01-10T10:10:00Z")
    assert (first["game_number"], first["games_one"], first["match_winner_id"]) == (1, 1, 0)
    pong.record_game(store, match_id, 8, 11, 9, "2027-01-10T10:20:00Z")
    # A long deuce game, expedite flagged from the minutes.
    deuce = pong.record_game(store, match_id, 14, 12, 12, "2027-01-10T10:35:00Z")
    assert deuce["expedite"] == 0  # 26 points: past the ceiling
    deciding = pong.record_game(store, match_id, 11, 7, 7, "2027-01-10T10:45:00Z")
    assert deciding["match_winner_id"] == one
    assert deciding["rating_delta"] == 13  # loser stood 150 above
    assert store.get("tt_players", one)["rating"] == 1_813
    assert store.get("tt_players", two)["rating"] == 1_937
    match = store.get("tt_matches", match_id)
    assert (match["status"], match["games_one"], match["games_two"]) == ("finished", 3, 1)
    with pytest.raises(ConflictError, match="is finished"):
        pong.record_game(store, match_id, 11, 5, 6, "2027-01-10T10:55:00Z")
    position = pong.player_position(store, one)
    assert position["wins"] == 1
    assert position["games_won"] == 3
    assert position["points_won"] == 11 + 8 + 14 + 11
    table = pong.table_position(store, table_id)
    assert (table["matches_finished"], table["games"]) == (1, 4)


def test_bat_legality_and_cancel_refund(store: Store) -> None:
    bat = pong.add_bat(store, "BAT-1", "Loop Lena", "inverted", "black", "red", 40, 5)
    assert bat["status"] == "in_bag"
    with pytest.raises(ValidationError, match="colours must differ"):
        pong.add_bat(store, "BAT-2", "Loop Lena", "inverted", "black", "black", 30, 5)
    with pytest.raises(ValidationError, match="must be black"):
        pong.add_bat(store, "BAT-3", "Loop Lena", "inverted", "red", "blue", 30, 5)
    with pytest.raises(ValidationError, match="four-millimetre"):
        pong.add_bat(store, "BAT-4", "Loop Lena", "inverted", "black", "red", 41, 5)
    match_id, _table, _one, _two = _match(store)
    cancelled = pong.cancel_match(store, match_id, "2027-01-07T10:00:00Z")
    assert cancelled["refund_cents"] == 440  # 550 at the 80% tier


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    match_id, _table, _one, _two = _match(store)
    pong.record_game(store, match_id, 11, 9, 8, "2027-01-10T10:10:00Z")
    summary = pong.table_tennis_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["games"] == 1
    assert summary["players_by_style"]["chopper"] == 1
    require_permission(ctx_factory("viewer").actor, "tabletennis quote")
    require_permission(ctx_factory("operator").actor, "tabletennis game")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "tabletennis players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["tabletennis quote"].handler(
        ctx_factory("viewer"),
        {"best_of": "5", "member_kind": "member", "points_one": "10", "points_two": "10"},
    )
    assert quote["next_server"] == 1
