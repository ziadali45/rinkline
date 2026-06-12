"""Golf services: cards close rounds, points follow the index."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import golf_club as golf
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-18T09:00:00Z"


def _round(store: Store, card_holes: int = 9) -> tuple[int, int]:
    course = golf.add_course(store, "CRS-1", "Rinkside nine", 9, 36, 113)
    for number in range(1, card_holes + 1):
        golf.add_hole(store, int(course["id"]), number, 4, number, 320, "yellow")
    player = golf.add_player(store, "PLR-1", "Steady Jo", "jo@example.org", 180)
    round_row = golf.schedule_round(store, int(course["id"]), int(player["id"]), START, "member")
    assert round_row["playing_handicap"] == 17
    assert round_row["fee_cents"] == 2_500
    return int(round_row["id"]), int(player["id"])


def test_card_closes_round_with_stableford_total(store: Store) -> None:
    round_id, player_id = _round(store)
    golf.start_round(store, round_id)
    closing = None
    for number in range(1, 10):
        closing = golf.record_score(store, round_id, 5, 2, f"2027-01-17T{9 + number:02d}:00:00Z")
    assert closing is not None
    # Seventeen shots over nine holes: two on stroke indexes
    # one to eight, one on the ninth, so five strokes a hole
    # scores three points eight times and two on the last.
    assert closing["round_closed"] == 1
    assert closing["gross_strokes"] == 45
    assert closing["stableford_points"] == 26
    assert store.get("golf_rounds", round_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        golf.record_score(store, round_id, 4, 2, "2027-01-17T19:00:00Z")
    position = golf.player_position(store, player_id)
    assert (position["rounds_finished"], position["best_stableford"]) == (1, 26)
    assert position["holes_carded"] == 9
    card = golf.round_position(store, round_id)
    assert (card["holes_carded"], card["putts"], card["blobs"]) == (9, 18, 0)


def test_uncarded_course_and_duplicate_hole_refused(store: Store) -> None:
    round_id, _player_id = _round(store, card_holes=8)
    with pytest.raises(ConflictError, match="8 of 9 holes carded"):
        golf.start_round(store, round_id)
    course = store.list("golf_courses")[0]
    with pytest.raises(ConflictError, match="already carded"):
        golf.add_hole(store, int(course["id"]), 1, 4, 9, 300, "white")
    with pytest.raises(ConflictError, match="stroke index 1 is already taken"):
        golf.add_hole(store, int(course["id"]), 9, 4, 1, 300, "white")


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    cart = golf.add_cart(store, "CRT-1", 2, 88)
    assert cart["battery_percent"] == 88
    round_id, _player_id = _round(store)
    cancelled = golf.cancel_round(store, round_id, "2027-01-09T09:00:00Z")
    assert cancelled["refund_cents"] == 2_250
    summary = golf.golf_summary(store, JAN, FEB)
    assert summary["rounds"] == 1
    assert summary["holes_carded"] == 9
    assert summary["fees_cents"] == 0
    with pytest.raises(ValidationError, match="9 or 18"):
        golf.add_course(store, "CRS-9", "Twelve holes", 12, 48, 113)
    require_permission(ctx_factory("viewer").actor, "golf quote")
    require_permission(ctx_factory("operator").actor, "golf score")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "golf players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["golf quote"].handler(
        ctx_factory("viewer"),
        {"handicap_tenths": "124", "slope": "130", "member_kind": "member"},
    )
    assert quote["playing_handicap"] == 14
