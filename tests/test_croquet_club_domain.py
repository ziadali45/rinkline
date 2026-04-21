"""Croquet domain: hoop order, stroke sequence, bisques."""

from __future__ import annotations

import pytest

from rinkline import croquet_club as croquet
from rinkline.errors import ValidationError


def test_hoop_sequence_and_bisques_exact() -> None:
    assert croquet.next_hoop(0) == "1"
    assert croquet.next_hoop(5) == "6"
    assert croquet.next_hoop(6) == "1-back"
    assert croquet.next_hoop(10) == "penult"
    assert croquet.next_hoop(11) == "rover"
    assert croquet.next_hoop(12) == "peg"
    with pytest.raises(ValidationError, match="thirteen"):
        croquet.next_hoop(13)
    assert croquet.bisques_for(12, 4) == (8, 0)
    assert croquet.bisques_for(4, 12) == (0, 8)
    assert croquet.bisques_for(-3, 20) == (0, 23)
    assert croquet.bisques_for(6, 6) == (0, 0)
    with pytest.raises(ValidationError, match="handicap"):
        croquet.bisques_for(21, 4)


def test_stroke_sequence_rules() -> None:
    assert croquet.allowed_strokes(None, False) == ("hoop", "roquet", "miss")
    assert croquet.allowed_strokes("roquet", True) == ("croquet",)
    assert "continuation" in croquet.allowed_strokes("croquet", True)
    assert croquet.allowed_strokes("hoop", True) == ("hoop", "roquet", "miss")
    # The other player always opens a fresh turn.
    assert croquet.allowed_strokes("roquet", False) == ("hoop", "roquet", "miss")
    with pytest.raises(ValidationError, match="stroke_kind"):
        croquet.allowed_strokes("smash", True)


def test_index_wear_fee_and_quote_exact() -> None:
    assert croquet.index_delta(True, 0, 0) == 12
    assert croquet.index_delta(True, 8, 8) == 4
    assert croquet.index_delta(False, 8, 3) == -9
    with pytest.raises(ValidationError, match="bisques used"):
        croquet.index_delta(True, 2, 3)
    assert croquet.lawn_wear_bp(100, "fine") == 3_500
    assert croquet.lawn_wear_bp(100, "rough") == 9_000
    assert croquet.lawn_wear_bp(1_000, "rough") == 10_000
    assert croquet.match_fee_cents("fine", "member") == 900
    assert croquet.match_fee_cents("rough", "junior") == 270
    assert croquet.match_fee_cents("club", "guest") == 980
    quote = croquet.quote_croquet("club", "member", 12, 4)
    assert quote == {
        "surface": "club",
        "fee_cents": 700,
        "bisques_one": 8,
        "bisques_two": 0,
        "points_to_peg_out": 13,
    }
    refund = croquet.cancellation_refund_cents(700, "2027-01-10T10:00:00Z", "2027-01-07T10:00:00Z")
    assert refund == 630


def test_bisque_gap_and_wear_edges() -> None:
    assert croquet.bisques_for(0, 0) == (0, 0)
    assert croquet.bisques_for(20, -3) == (23, 0)
    assert croquet.next_hoop(9) == "4-back"
    assert croquet.allowed_strokes("continuation", True) == ("hoop", "roquet", "miss")
    assert croquet.allowed_strokes("miss", False) == ("hoop", "roquet", "miss")
    assert croquet.lawn_wear_bp(0, "club") == 0
    assert croquet.lawn_wear_bp(200, "club") == 10_000
    assert croquet.index_delta(True, 23, 23) == 4
    with pytest.raises(ValidationError, match="surface"):
        croquet.lawn_wear_bp(10, "astroturf")
    with pytest.raises(ValidationError, match="member_kind"):
        croquet.match_fee_cents("club", "patron")
