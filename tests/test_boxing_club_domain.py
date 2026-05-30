"""Boxing domain: classes, gloves, ten-point must cards."""

from __future__ import annotations

import pytest

from rinkline import boxing_club as box
from rinkline.errors import ValidationError


def test_weight_class_ceiling_inclusive() -> None:
    assert box.weight_class(51_500) == "52kg"
    assert box.weight_class(52_000) == "52kg"
    assert box.weight_class(52_001) == "57kg"
    assert box.weight_class(92_000) == "92kg"
    assert box.weight_class(92_001) == "open"
    with pytest.raises(ValidationError, match="positive"):
        box.weight_class(0)


def test_glove_weight_by_class() -> None:
    assert box.glove_ounces("52kg") == 10
    assert box.glove_ounces("67kg") == 10
    assert box.glove_ounces("71kg") == 12
    assert box.glove_ounces("open") == 12
    with pytest.raises(ValidationError, match="class must be"):
        box.glove_ounces("cruiser")


def test_ten_point_must_cards() -> None:
    assert box.round_points_valid(10, 9, 0, 0)
    assert box.round_points_valid(9, 10, 0, 0)
    assert box.round_points_valid(10, 10, 0, 0)  # even round
    assert box.round_points_valid(10, 8, 1, 0)  # one knockdown
    assert box.round_points_valid(10, 7, 2, 0)  # two knockdowns
    assert box.round_points_valid(7, 10, 0, 2)
    # A knockdown round cannot be scored level or 10-9.
    assert not box.round_points_valid(10, 10, 1, 0)
    assert not box.round_points_valid(10, 9, 1, 0)
    assert not box.round_points_valid(10, 8, 0, 0)
    assert not box.round_points_valid(9, 9, 0, 0)
    assert box.round_points_valid(10, 6, 3, 0)  # three knockdowns
    assert box.decision_winner(29, 28) == "red"
    assert box.decision_winner(28, 29) == "blue"
    assert box.decision_winner(28, 28) == "draw"


def test_fees_refunds_and_quote_exact() -> None:
    assert box.entry_fee_cents("member") == 1_200
    assert box.entry_fee_cents("guest") == 1_900
    assert box.entry_fee_cents("junior") == 600
    start = "2027-01-17T20:00:00Z"
    assert box.cancellation_refund_cents(1_200, start, "2027-01-09T20:00:00Z") == 1_080
    assert box.cancellation_refund_cents(1_200, start, "2027-01-17T19:00:00Z") == 0
    quote = box.quote_boxing(70_400, "member", 6)
    assert quote["weight_class"] == "71kg"
    assert quote["glove_ounces"] == 12
    assert quote["fee_cents"] == 1_200
    with pytest.raises(ValidationError, match="rounds_scheduled"):
        box.quote_boxing(70_400, "member", 5)


def test_title_eligibility_and_rounds_won() -> None:
    assert box.title_eligible(4, 6)
    assert box.title_eligible(6, 6)
    assert not box.title_eligible(3, 6)  # level record waits
    assert not box.title_eligible(5, 5)  # too few bouts
    with pytest.raises(ValidationError, match="wins cannot pass"):
        box.title_eligible(7, 6)
    assert box.rounds_won((10, 9, 10), (8, 10, 9)) == (2, 1)
    assert box.rounds_won((10, 10), (10, 10)) == (0, 0)
