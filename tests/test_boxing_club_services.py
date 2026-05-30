"""Boxing services: medical gates, cards, decisions, stoppages."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import boxing_club as box
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T20:00:00Z"


def _corners(store: Store) -> tuple[int, int, int]:
    ring = box.add_ring(store, "RING-1", "Main ring", 610)
    red = box.add_boxer(store, "BOX-1", "Red Rita", "rita@example.org", 70_400)
    blue = box.add_boxer(store, "BOX-2", "Blue Bea", "bea@example.org", 70_900)
    assert red["weight_class"] == blue["weight_class"] == "71kg"
    for boxer in (red, blue):
        box.record_medical(store, int(boxer["id"]), "2027-01-10T09:00:00Z", 1, 0)
    return int(ring["id"]), int(red["id"]), int(blue["id"])


def test_medical_and_class_gates_block_matching(store: Store) -> None:
    ring_id, red_id, blue_id = _corners(store)
    heavy = box.add_boxer(store, "BOX-3", "Heavy Hana", "hana@example.org", 95_000)
    box.record_medical(store, int(heavy["id"]), "2027-01-10T09:00:00Z", 1, 0)
    with pytest.raises(ValidationError, match="share a class"):
        box.schedule_bout(store, ring_id, red_id, int(heavy["id"]), 3, START, "member")
    unexamined = box.add_boxer(store, "BOX-4", "New Nadia", "nadia@example.org", 70_100)
    with pytest.raises(ConflictError, match="no medical"):
        box.schedule_bout(store, ring_id, red_id, int(unexamined["id"]), 3, START, "member")
    # A thirty-day suspension from 10 January bars a 17 January bout.
    box.record_medical(store, blue_id, "2027-01-10T10:00:00Z", 1, 30)
    with pytest.raises(ConflictError, match="medical suspension"):
        box.schedule_bout(store, ring_id, red_id, blue_id, 3, START, "member")
    later = box.schedule_bout(store, ring_id, red_id, blue_id, 3, "2027-02-15T20:00:00Z", "member")
    assert later["fee_cents"] == 1_200


def test_cards_decide_on_points_after_final_round(store: Store) -> None:
    ring_id, red_id, blue_id = _corners(store)
    bout = box.schedule_bout(store, ring_id, red_id, blue_id, 3, START, "member")
    bout_id = int(bout["id"])
    box.start_bout(store, bout_id)
    with pytest.raises(ValidationError, match="ten-point must"):
        box.score_round(store, bout_id, 10, 9, 1, 0, "2027-01-17T20:03:00Z")
    box.score_round(store, bout_id, 10, 8, 1, 0, "2027-01-17T20:03:00Z")
    box.score_round(store, bout_id, 9, 10, 0, 0, "2027-01-17T20:07:00Z")
    closing = box.score_round(store, bout_id, 10, 9, 0, 0, "2027-01-17T20:11:00Z")
    assert closing["bout_closed"] == 1
    assert (closing["red_total"], closing["blue_total"]) == (29, 27)
    assert closing["method"] == "points"
    assert closing["winner_id"] == red_id
    position = box.boxer_position(store, red_id)
    assert (position["wins"], position["bouts_finished"]) == (1, 1)
    card = box.bout_position(store, bout_id)
    assert (card["knockdowns"], card["leader"]) == (1, "red")


def test_level_card_draws_and_stoppage_names_a_corner(store: Store) -> None:
    ring_id, red_id, blue_id = _corners(store)
    bout = box.schedule_bout(store, ring_id, red_id, blue_id, 3, START, "guest")
    bout_id = int(bout["id"])
    box.start_bout(store, bout_id)
    box.score_round(store, bout_id, 10, 9, 0, 0, "2027-01-17T20:03:00Z")
    box.score_round(store, bout_id, 9, 10, 0, 0, "2027-01-17T20:07:00Z")
    closing = box.score_round(store, bout_id, 10, 10, 0, 0, "2027-01-17T20:11:00Z")
    assert (closing["method"], closing["winner_id"]) == ("draw", 0)
    second = box.schedule_bout(store, ring_id, red_id, blue_id, 6, START, "member")
    box.start_bout(store, int(second["id"]))
    with pytest.raises(ValidationError, match="two corners"):
        box.stop_bout(store, int(second["id"]), 999_999, "ko")
    stopped = box.stop_bout(store, int(second["id"]), blue_id, "tko")
    assert (stopped["status"], stopped["winner_id"], stopped["method"]) == (
        "finished",
        blue_id,
        "tko",
    )
    assert box.boxer_position(store, blue_id)["stoppage_wins"] == 1


def test_gloves_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    gloves = box.add_gloves(store, "GLV-1", 12)
    assert gloves["weight_ounces"] == 12
    with pytest.raises(ValidationError, match="weight_ounces"):
        box.add_gloves(store, "GLV-2", 11)
    ring_id, red_id, blue_id = _corners(store)
    bout = box.schedule_bout(store, ring_id, red_id, blue_id, 3, START, "member")
    cancelled = box.cancel_bout(store, int(bout["id"]), "2027-01-09T20:00:00Z")
    assert cancelled["refund_cents"] == 1_080
    summary = box.boxing_summary(store, JAN, FEB)
    assert summary["bouts"] == 1
    assert summary["boxers_by_class"]["71kg"] == 2
    class_pos = box.class_position(store, "71kg")
    assert (class_pos["boxers"], class_pos["title_eligible"]) == (2, 0)
    ring_pos = box.ring_position(store, ring_id)
    assert (ring_pos["bouts"], ring_pos["rounds"]) == (1, 0)
    medical_pos = box.medical_position(store, red_id)
    assert (medical_pos["cleared"], medical_pos["suspension_days"]) == (1, 0)
    require_permission(ctx_factory("viewer").actor, "boxing quote")
    require_permission(ctx_factory("operator").actor, "boxing round")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "boxing medicals")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["boxing quote"].handler(
        ctx_factory("viewer"),
        {"bodyweight_grams": "70400", "member_kind": "member", "rounds_scheduled": "6"},
    )
    assert quote["weight_class"] == "71kg"
