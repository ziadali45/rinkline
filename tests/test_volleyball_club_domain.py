"""Volleyball domain: rally sets, decider, ratios, fees."""

from __future__ import annotations

import pytest

from rinkline import volleyball_club as vb
from rinkline.errors import ValidationError


def test_set_targets_and_winners() -> None:
    assert [vb.set_target(number) for number in range(1, 6)] == [25, 25, 25, 25, 15]
    with pytest.raises(ValidationError, match="1-5"):
        vb.set_target(6)
    assert vb.set_winner(1, 25, 23) == 1
    assert vb.set_winner(1, 25, 24) == 0  # 24-all territory still runs
    assert vb.set_winner(1, 24, 24) == 0
    assert vb.set_winner(2, 23, 27) == 2
    assert vb.set_winner(5, 15, 13) == 1
    assert vb.set_winner(5, 15, 14) == 0
    assert vb.set_winner(5, 25, 23) == 1  # a long decider is legal, just rare


def test_valid_final_set_scores() -> None:
    assert vb.valid_final_set(1, 25, 0) is True
    assert vb.valid_final_set(1, 25, 23) is True
    assert vb.valid_final_set(1, 27, 25) is True
    assert vb.valid_final_set(1, 26, 23) is False  # closed at 25-23
    assert vb.valid_final_set(1, 25, 24) is False
    assert vb.valid_final_set(5, 15, 13) is True
    assert vb.valid_final_set(5, 16, 14) is True
    assert vb.valid_final_set(5, 16, 13) is False  # closed at 15-13
    assert vb.valid_final_set(5, 14, 12) is False


def test_ratios_exact_basis_points() -> None:
    assert vb.points_ratio_bp(100, 80) == 12_500
    assert vb.points_ratio_bp(80, 100) == 8_000
    assert vb.points_ratio_bp(1, 3) == 3_333  # floor, never rounded up
    assert vb.points_ratio_bp(25, 0) == 99_999
    assert vb.points_ratio_bp(0, 0) == 0
    assert vb.sets_ratio_bp(3, 1) == 30_000
    with pytest.raises(ValidationError, match="cannot be negative"):
        vb.points_ratio_bp(-1, 10)


def test_fees_refunds_and_quote_exact() -> None:
    assert vb.match_fee_cents("women", "member") == 2_400
    assert vb.match_fee_cents("mixed", "guest") == 2_340
    assert vb.match_fee_cents("junior", "junior") == 600
    with pytest.raises(ValidationError, match="division"):
        vb.match_fee_cents("beach", "member")
    with pytest.raises(ValidationError, match="member_kind"):
        vb.match_fee_cents("men", "patron")
    start = "2027-01-10T12:00:00Z"
    assert vb.cancellation_refund_cents(2_400, start, "2027-01-05T12:00:00Z") == 2_040
    assert vb.cancellation_refund_cents(2_400, start, "2027-01-08T12:00:00Z") == 1_200
    assert vb.cancellation_refund_cents(2_400, start, "2027-01-10T00:00:00Z") == 480
    assert vb.cancellation_refund_cents(2_400, start, "2027-01-10T06:00:00Z") == 0
    quote = vb.quote_volleyball("women", "member", 100, 80)
    assert quote["fee_cents"] == 2_400
    assert quote["net_height_mm"] == 2_240
    assert quote["points_ratio_bp"] == 12_500
