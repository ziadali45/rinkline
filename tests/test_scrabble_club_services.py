"""Scrabble services: games, challenges, finishing, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import scrabble_club as scrabble
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T09:45:00Z"


def _players(store: Store) -> tuple[int, int]:
    one = scrabble.add_player(store, "SC-1", "Word Wren", "wren@example.org", 1_600)
    two = scrabble.add_player(store, "SC-2", "Tile Tess", "tess@example.org", 1_400)
    assert one["division"] == "a"
    return int(one["id"]), int(two["id"])


def _game(store: Store) -> tuple[int, int, int]:
    one, two = _players(store)
    game = scrabble.schedule_game(store, one, two, "a", "member", START)
    assert game["fee_cents"] == 650
    scrabble.start_game(store, int(game["id"]))
    return int(game["id"]), one, two


def test_play_challenge_and_finish_moves_scores_and_ratings(store: Store) -> None:
    game_id, one, two = _game(store)
    play = scrabble.record_play(
        store, game_id, one, "QUIZ", "", "3111", 2, 4, "2027-01-10T10:05:00Z"
    )
    assert play["score_points"] == 84
    assert play["game_score"] == 84
    # A refused challenge costs the challenger five points.
    ruling = scrabble.challenge_play(store, int(play["id"]), two, False, "2027-01-10T10:06:00Z")
    assert ruling["penalty_points"] == 5
    with pytest.raises(ConflictError, match="already carries a ruling"):
        scrabble.challenge_play(store, int(play["id"]), two, True, "2027-01-10T10:07:00Z")
    bingo = scrabble.record_play(
        store, game_id, two, "TRAINED", "", "1111111", 1, 7, "2027-01-10T10:10:00Z"
    )
    assert bingo["bingo"] == 1
    assert bingo["game_score"] == 53  # -5 penalty, then 58
    # An upheld challenge takes the play and its points away.
    phoney = scrabble.record_play(
        store, game_id, one, "ZAX", "", "111", 1, 3, "2027-01-10T10:15:00Z"
    )
    scrabble.challenge_play(store, int(phoney["id"]), two, True, "2027-01-10T10:16:00Z")
    game = store.get("scrabble_games", game_id)
    assert (game["score_one"], game["score_two"]) == (84, 53)
    # Finish: Wren empties the rack and gains Tess's Q; Tess also
    # runs 61 seconds over, two started minutes of penalty.
    done = scrabble.finish_game(store, game_id, "", "Q", 0, 61)
    assert done["score_one"] == 94
    assert done["score_two"] == 23  # 53 - 10 rack - 20 clock
    assert done["winner_id"] == one
    assert done["margin"] == 71
    assert done["rating_delta"] == 18  # 16 + 71//25, no upset
    assert store.get("scrabble_players", one)["rating"] == 1_618
    assert store.get("scrabble_players", two)["rating"] == 1_382
    position = scrabble.player_position(store, two)
    assert position["bingos"] == 1
    assert position["best_play"] == "TRAINED"
    assert position["wins"] == 0


def test_game_refusals_and_cancel_refund(store: Store) -> None:
    one, two = _players(store)
    with pytest.raises(ValidationError, match="two different players"):
        scrabble.schedule_game(store, one, one, "a", "member", START)
    game = scrabble.schedule_game(store, one, two, "a", "member", START)
    with pytest.raises(ConflictError, match="is scheduled"):
        scrabble.record_play(
            store, int(game["id"]), one, "QI", "", "11", 1, 2, "2027-01-10T10:05:00Z"
        )
    cancelled = scrabble.cancel_game(store, int(game["id"]), "2027-01-05T10:00:00Z")
    assert cancelled["refund_cents"] == 585  # 650 at the 90% tier
    tile_set = scrabble.add_set(store, "SET-1", "tournament")
    assert tile_set["tiles_count"] == 100
    with pytest.raises(ValidationError, match="board_kind"):
        scrabble.add_set(store, "SET-2", "velvet")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    game_id, one, _two = _game(store)
    scrabble.record_play(store, game_id, one, "QI", "", "11", 1, 2, "2027-01-10T10:05:00Z")
    summary = scrabble.scrabble_summary(store, JAN, FEB)
    assert summary["games"] == 1
    assert summary["players_by_division"]["a"] == 2
    assert summary["fees_cents"] == 650
    require_permission(ctx_factory("viewer").actor, "scrabble quote")
    require_permission(ctx_factory("operator").actor, "scrabble play")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "scrabble players")
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["scrabble catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["divisions"] == ["open", "a", "b", "c"]
    quote = COMMANDS["scrabble quote"].handler(
        ctx_factory("viewer"),
        {"division": "a", "member_kind": "member", "word": "QI", "tiles_used": "2"},
    )
    assert quote["plain_score"] == 11
