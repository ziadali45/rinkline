"""Squash services: games, deciding game, appeals, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import squash_club as squash
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
START = "2027-01-10T12:00:00Z"
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _match(store: Store) -> tuple[int, int, int, int]:
    court = squash.add_court(store, "SQ-1", "Glass court", "singles")
    assert (court["tin_height_mm"], court["width_mm"]) == (480, 6_400)
    one = squash.add_player(store, "SP-1", "Drive Dana", "dana@example.org", 1_800, "a_grade")
    two = squash.add_player(store, "SP-2", "Boast Ben", "ben@example.org", 1_950, "premier")
    match = squash.schedule_match(
        store, int(court["id"]), int(one["id"]), int(two["id"]), "member", 5, START
    )
    assert match["fee_cents"] == 1_100
    squash.start_match(store, int(match["id"]))
    return int(match["id"]), int(court["id"]), int(one["id"]), int(two["id"])


def test_games_close_match_and_move_ratings(store: Store) -> None:
    match_id, court_id, one, two = _match(store)
    with pytest.raises(ValidationError, match="not a finished game"):
        squash.record_game(store, match_id, 12, 9, 9, "2027-01-10T12:10:00Z")
    first = squash.record_game(store, match_id, 11, 9, 9, "2027-01-10T12:10:00Z")
    assert (first["game_number"], first["games_one"], first["match_winner_id"]) == (1, 1, 0)
    squash.record_game(store, match_id, 8, 11, 10, "2027-01-10T12:22:00Z")
    # A long ten-all game still closes on the two-point margin.
    deuce = squash.record_game(store, match_id, 14, 12, 15, "2027-01-10T12:40:00Z")
    assert deuce["games_one"] == 2
    deciding = squash.record_game(store, match_id, 11, 7, 8, "2027-01-10T12:52:00Z")
    assert deciding["match_winner_id"] == one
    assert deciding["rating_delta"] == 12  # loser stood 150 above
    assert store.get("squash_players", one)["rating"] == 1_812
    assert store.get("squash_players", two)["rating"] == 1_938
    match = store.get("squash_matches", match_id)
    assert (match["status"], match["games_one"], match["games_two"]) == ("finished", 3, 1)
    with pytest.raises(ConflictError, match="is finished"):
        squash.record_game(store, match_id, 11, 5, 6, "2027-01-10T13:05:00Z")
    position = squash.player_position(store, one)
    assert position["wins"] == 1
    assert position["games_won"] == 3
    assert position["points_won"] == 11 + 8 + 14 + 11
    court = squash.court_position(store, court_id)
    assert (court["matches_finished"], court["games"], court["fees_cents"]) == (1, 4, 1_100)


def test_appeals_racket_legality_and_cancel_refund(store: Store) -> None:
    racket = squash.add_racket(store, "RK-1", "Drive Dana", 500, 686, 27)
    assert racket["status"] == "in_bag"
    with pytest.raises(ValidationError, match="500 sq cm"):
        squash.add_racket(store, "RK-2", "Drive Dana", 501, 680, 27)
    with pytest.raises(ValidationError, match="686 mm"):
        squash.add_racket(store, "RK-3", "Drive Dana", 480, 687, 27)
    match_id, _court, one, two = _match(store)
    stroke = squash.record_appeal(store, match_id, one, "stroke", 9, 9, "2027-01-10T12:09:00Z")
    assert stroke["point_delta"] == 1
    let = squash.record_appeal(store, match_id, two, "let", 9, 10, "2027-01-10T12:10:00Z")
    assert let["point_delta"] == 0
    no_let = squash.record_appeal(store, match_id, one, "no_let", 10, 10, "2027-01-10T12:11:00Z")
    assert no_let["point_delta"] == -1
    with pytest.raises(ValidationError, match="not playing"):
        squash.record_appeal(store, match_id, 999_999, "let", 0, 0, "2027-01-10T12:12:00Z")
    position = squash.player_position(store, one)
    assert position["appeals_by_kind"] == {"let": 0, "stroke": 1, "no_let": 1}
    assert position["appeal_points"] == 0
    cancelled = squash.cancel_match(store, match_id, "2027-01-07T12:00:00Z")
    assert cancelled["refund_cents"] == 990  # 72 hours out: the 90% tier
    with pytest.raises(ConflictError, match="is cancelled"):
        squash.record_appeal(store, match_id, one, "let", 0, 0, "2027-01-10T12:13:00Z")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    match_id, _court, one, _two = _match(store)
    squash.record_game(store, match_id, 11, 9, 9, "2027-01-10T12:10:00Z")
    squash.record_appeal(store, match_id, one, "stroke", 10, 9, "2027-01-10T12:09:00Z")
    summary = squash.squash_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["games"] == 1
    assert summary["courts_by_kind"] == {"singles": 1, "doubles": 0}
    assert summary["appeals_by_kind"]["stroke"] == 1
    require_permission(ctx_factory("viewer").actor, "squash quote")
    require_permission(ctx_factory("operator").actor, "squash game")
    require_permission(ctx_factory("operator").actor, "squash appeal")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "squash players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["squash quote"].handler(
        ctx_factory("viewer"),
        {"court_kind": "singles", "best_of": "5", "member_kind": "member", "points_won": "0"},
    )
    assert quote["tin_height_mm"] == 480
