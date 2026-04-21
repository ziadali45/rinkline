"""Croquet services: turns in sequence, bisques, finishing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import croquet_club as croquet
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
WINDOW = (datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC))
START = "2027-01-10T11:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int]:
    lawn = croquet.add_lawn(store, "LAWN-1", "North lawn", "club")
    one = croquet.add_player(store, "CR-1", "Hoop Hana", "hana@example.org", 12)
    two = croquet.add_player(store, "CR-2", "Peg Pete", "pete@example.org", 4)
    match = croquet.schedule_match(
        store, int(lawn["id"]), int(one["id"]), int(two["id"]), "member", START
    )
    assert (match["bisques_one"], match["bisques_two"]) == (8, 0)
    assert match["fee_cents"] == 700
    croquet.start_match(store, int(match["id"]))
    return int(match["id"]), int(lawn["id"]), int(one["id"]), int(two["id"])


def test_turn_sequence_hoops_and_bisque_extra_turn(store: Store) -> None:
    match_id, _lawn, one, two = _match(store)
    first = croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:05:00Z")
    assert (first["hoop_label"], first["hoops"], first["next_hoop"]) == ("1", 1, "2")
    # A roquet obliges the croquet stroke from the same player.
    croquet.record_turn(store, match_id, one, "roquet", True, "2027-01-10T10:06:00Z")
    with pytest.raises(ValidationError, match="must be one of croquet"):
        croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:07:00Z")
    croquet.record_turn(store, match_id, one, "croquet", True, "2027-01-10T10:08:00Z")
    croquet.record_turn(store, match_id, one, "miss", False, "2027-01-10T10:09:00Z")
    # The turn passes; Hana cannot simply play again.
    with pytest.raises(ConflictError, match="turn passes"):
        croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:10:00Z")
    # A bisque buys exactly one extra turn.
    taken = croquet.take_bisque(store, match_id, one, "2027-01-10T10:11:00Z")
    assert taken["bisques_remaining"] == 7
    second = croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:12:00Z")
    assert second["hoop_label"] == "2"
    croquet.record_turn(store, match_id, one, "miss", False, "2027-01-10T10:13:00Z")
    with pytest.raises(ConflictError, match="turn passes"):
        croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:14:00Z")
    # Pete has no bisques to spend.
    with pytest.raises(ConflictError, match="no bisques remain"):
        croquet.take_bisque(store, match_id, two, "2027-01-10T10:15:00Z")
    croquet.record_turn(store, match_id, two, "hoop", True, "2027-01-10T10:16:00Z")
    position = croquet.player_position(store, one)
    assert position["hoops"] == 2
    assert position["roquets"] == 1
    assert position["bisques_taken"] == 1


def test_finish_golden_hoop_index_and_cancel(store: Store) -> None:
    match_id, lawn_id, one, two = _match(store)
    croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:05:00Z")
    croquet.record_turn(store, match_id, one, "miss", False, "2027-01-10T10:06:00Z")
    croquet.record_turn(store, match_id, two, "hoop", True, "2027-01-10T10:07:00Z")
    # Level at one hoop each: the golden hoop must be named.
    with pytest.raises(ValidationError, match="golden-hoop"):
        croquet.finish_match(store, match_id)
    done = croquet.finish_match(store, match_id, golden_hoop_winner_id=two)
    assert done["winner_id"] == two
    assert done["index_delta"] == 12  # loser spent no bisques
    assert store.get("croquet_players", two)["index_points"] == 1_012
    assert store.get("croquet_players", one)["index_points"] == 988
    lawn = croquet.lawn_position(store, lawn_id)
    assert lawn["matches_finished"] == 1
    assert lawn["hoops_scored"] == 2
    assert lawn["wear_basis_points"] == 55
    other = croquet.schedule_match(store, lawn_id, one, two, "guest", "2027-01-20T10:00:00Z")
    cancelled = croquet.cancel_match(store, int(other["id"]), "2027-01-17T10:00:00Z")
    assert cancelled["refund_cents"] == 882  # 980 at the 90% tier


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    match_id, _lawn, one, _two = _match(store)
    croquet.record_turn(store, match_id, one, "hoop", True, "2027-01-10T10:05:00Z")
    summary = croquet.croquet_summary(store, *WINDOW)
    assert summary["matches"] == 1
    assert summary["hoops"] == 1
    assert summary["lawns_by_surface"]["club"] == 1
    require_permission(ctx_factory("viewer").actor, "croquet quote")
    require_permission(ctx_factory("operator").actor, "croquet turn")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "croquet players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["croquet quote"].handler(
        ctx_factory("viewer"),
        {
            "surface": "fine",
            "member_kind": "member",
            "handicap_one": "12",
            "handicap_two": "4",
        },
    )
    assert quote["bisques_one"] == 8
