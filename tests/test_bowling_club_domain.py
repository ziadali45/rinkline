"""Bowling domain: frame legality, lookahead scoring, handicap."""

from __future__ import annotations

import pytest

from rinkline import bowling_club as bowl
from rinkline.errors import ValidationError


def test_handicap_exact_and_capped() -> None:
    assert bowl.handicap_pins(220) == 0
    assert bowl.handicap_pins(240) == 0
    assert bowl.handicap_pins(170) == 45  # 50 * 90 // 100
    assert bowl.handicap_pins(121) == 89  # 99 * 90 // 100, floored
    assert bowl.handicap_pins(0) == 180  # capped, not 198
    with pytest.raises(ValidationError, match="between 0 and 300"):
        bowl.handicap_pins(301)


def test_frame_legality_by_frame() -> None:
    bowl.validate_frame_rolls(1, 10, 0, 0)
    bowl.validate_frame_rolls(1, 7, 3, 0)
    bowl.validate_frame_rolls(10, 10, 10, 10)
    bowl.validate_frame_rolls(10, 7, 3, 10)
    bowl.validate_frame_rolls(10, 10, 8, 2)
    with pytest.raises(ValidationError, match="share one rack"):
        bowl.validate_frame_rolls(1, 7, 4, 0)
    with pytest.raises(ValidationError, match="strike ends"):
        bowl.validate_frame_rolls(1, 10, 3, 0)
    with pytest.raises(ValidationError, match="third ball"):
        bowl.validate_frame_rolls(9, 7, 3, 5)
    with pytest.raises(ValidationError, match="no third ball"):
        bowl.validate_frame_rolls(10, 7, 2, 5)
    with pytest.raises(ValidationError, match="share a rack"):
        bowl.validate_frame_rolls(10, 10, 8, 3)


def test_cumulative_scores_wait_for_lookahead() -> None:
    # A lone strike is pending until two more balls exist.
    assert bowl.cumulative_scores(((10, 0, 0),)) == (None,)
    assert bowl.cumulative_scores(((10, 0, 0), (7, 3, 0))) == (20, None)
    assert bowl.cumulative_scores(((7, 3, 0), (9, 0, 0))) == (19, 28)
    assert bowl.cumulative_scores(((9, 0, 0), (8, 1, 0))) == (9, 18)


def test_complete_game_totals_exact() -> None:
    classic = (
        (10, 0, 0),
        (7, 3, 0),
        (9, 0, 0),
        (10, 0, 0),
        (0, 8, 0),
        (8, 2, 0),
        (0, 6, 0),
        (10, 0, 0),
        (10, 0, 0),
        (10, 8, 1),
    )
    assert bowl.cumulative_scores(classic) == (20, 39, 48, 66, 74, 84, 90, 120, 148, 167)
    assert bowl.game_total_pins(classic) == 167
    perfect = (*((10, 0, 0),) * 9, (10, 10, 10))
    assert bowl.game_total_pins(perfect) == 300
    spares = (*((5, 5, 0),) * 9, (5, 5, 5))
    assert bowl.game_total_pins(spares) == 150
    gutters = (*((0, 0, 0),) * 9, (0, 0, 0))
    assert bowl.game_total_pins(gutters) == 0
    with pytest.raises(ValidationError, match="complete game"):
        bowl.game_total_pins(classic[:9])


def test_fees_refunds_and_quote_exact() -> None:
    assert bowl.entry_fee_cents("member") == 700
    assert bowl.entry_fee_cents("guest") == 1_100
    assert bowl.entry_fee_cents("junior") == 400
    start = "2027-01-17T19:00:00Z"
    assert bowl.cancellation_refund_cents(700, start, "2027-01-09T19:00:00Z") == 630
    quote = bowl.quote_bowling(170, "member", 167)
    assert quote["handicap_pins"] == 45
    assert quote["total_with_handicap"] == 212
    assert quote["fee_cents"] == 700


def test_series_and_spare_conversion_exact() -> None:
    assert bowl.series_total((167, 180, 150)) == 497
    assert bowl.series_average((167, 180, 150)) == 165
    with pytest.raises(ValidationError, match="series is 3"):
        bowl.series_total((167, 180))
    assert bowl.spare_conversion_bp(7, 10) == 7_000
    assert bowl.spare_conversion_bp(1, 3) == 3_333
    with pytest.raises(ValidationError, match="positive"):
        bowl.spare_conversion_bp(0, 0)
