"""Squash domain: PAR games, tins, serve boxes, appeals, fees."""

from __future__ import annotations

import pytest

from rinkline import squash_club as squash
from rinkline.errors import ValidationError


def test_game_winner_and_valid_final_scores() -> None:
    assert squash.game_winner(11, 9) == 1
    assert squash.game_winner(9, 11) == 2
    assert squash.game_winner(11, 10) == 0  # ten-all territory still runs
    assert squash.game_winner(10, 10) == 0
    assert squash.game_winner(14, 12) == 1
    assert squash.valid_final_score(11, 0) is True
    assert squash.valid_final_score(11, 9) is True
    assert squash.valid_final_score(12, 10) is True
    assert squash.valid_final_score(12, 9) is False  # closed at 11-9
    assert squash.valid_final_score(11, 10) is False
    assert squash.valid_final_score(10, 8) is False
    with pytest.raises(ValidationError, match="cannot be negative"):
        squash.game_winner(-1, 0)


def test_games_to_win_and_serve_box_alternation() -> None:
    assert squash.games_to_win(3) == 2
    assert squash.games_to_win(5) == 3
    with pytest.raises(ValidationError, match="best_of must be 3 or 5"):
        squash.games_to_win(7)
    # The server alternates boxes while the hand lasts.
    assert [squash.serve_box(won, "right") for won in range(4)] == [
        "right",
        "left",
        "right",
        "left",
    ]
    assert squash.serve_box(1, "left") == "right"
    with pytest.raises(ValidationError, match="left or right"):
        squash.serve_box(0, "middle")


def test_appeal_points_and_rating_bands() -> None:
    assert squash.appeal_point("stroke") == 1
    assert squash.appeal_point("let") == 0
    assert squash.appeal_point("no_let") == -1
    with pytest.raises(ValidationError, match="appeal kind"):
        squash.appeal_point("conduct")
    # Bands key on how far above the winner the loser stood.
    assert squash.rating_delta(1_800, 1_800) == 6
    assert squash.rating_delta(1_800, 1_849) == 6
    assert squash.rating_delta(1_800, 1_850) == 9
    assert squash.rating_delta(1_800, 2_200) == 18
    assert squash.rating_delta(2_200, 1_800) == 6


def test_fees_refunds_and_quote_exact() -> None:
    assert squash.match_fee_cents("singles", 5, "member") == 1_100
    assert squash.match_fee_cents("doubles", 5, "member") == 1_500
    assert squash.match_fee_cents("singles", 3, "junior") == 396
    assert squash.match_fee_cents("singles", 5, "guest") == 1_540
    with pytest.raises(ValidationError, match="court_kind"):
        squash.match_fee_cents("glass", 5, "member")
    with pytest.raises(ValidationError, match="member_kind"):
        squash.match_fee_cents("singles", 5, "patron")
    start = "2027-01-10T12:00:00Z"
    assert squash.cancellation_refund_cents(1_100, start, "2027-01-06T12:00:00Z") == 990
    assert squash.cancellation_refund_cents(1_100, start, "2027-01-09T00:00:00Z") == 550
    assert squash.cancellation_refund_cents(1_100, start, "2027-01-10T07:00:00Z") == 275
    assert squash.cancellation_refund_cents(1_100, start, "2027-01-10T11:00:00Z") == 0
    quote = squash.quote_squash("doubles", 3, "member", 1)
    assert quote["fee_cents"] == 900
    assert quote["games_to_win"] == 2
    assert quote["tin_height_mm"] == 330
    assert quote["serve_box"] == "left"
