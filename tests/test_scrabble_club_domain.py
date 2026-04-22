"""Scrabble domain: tile values, premiums, bingo, penalties."""

from __future__ import annotations

import pytest

from rinkline import scrabble_club as scrabble
from rinkline.errors import ValidationError


def test_play_score_premiums_blanks_and_bingo_exact() -> None:
    # Q10 U1 I1 Z10 on plain squares.
    assert scrabble.play_score("QUIZ", "", "1111", 1, 4) == 22
    # Triple-letter Q, double word: (30+1+1+10) * 2.
    assert scrabble.play_score("QUIZ", "", "3111", 2, 4) == 84
    # The Z is a blank: it scores zero even on a triple letter.
    assert scrabble.play_score("QUIZ", "Z", "1113", 1, 4) == 12
    # Seven tiles: TRAINED = 1+1+1+1+1+1+2 = 8, plus the bingo.
    assert scrabble.play_score("TRAINED", "", "1111111", 1, 7) == 58
    # Bingo lands after the word multiplier, never before it.
    assert scrabble.play_score("TRAINED", "", "1111111", 3, 7) == 74
    assert scrabble.play_score("QI", "", "11", 1, 2) == 11


def test_play_score_refusals() -> None:
    with pytest.raises(ValidationError, match="two to fifteen"):
        scrabble.play_score("Q", "", "1", 1, 1)
    with pytest.raises(ValidationError, match="blank letters"):
        scrabble.play_score("QUIZ", "X", "1111", 1, 4)
    with pytest.raises(ValidationError, match="letter premiums"):
        scrabble.play_score("QUIZ", "", "111", 1, 4)
    with pytest.raises(ValidationError, match="letter premiums"):
        scrabble.play_score("QUIZ", "", "1114", 1, 4)
    with pytest.raises(ValidationError, match="word multiplier"):
        scrabble.play_score("QUIZ", "", "1111", 5, 4)
    with pytest.raises(ValidationError, match="tiles used"):
        scrabble.play_score("QUIZ", "", "1111", 1, 7)
    with pytest.raises(ValidationError, match="A-Z"):
        scrabble.play_score("QU1Z", "", "1111", 1, 4)


def test_rack_clock_division_fee_and_rating_exact() -> None:
    assert scrabble.rack_points("QZ?") == 20
    assert scrabble.rack_points("") == 0
    with pytest.raises(ValidationError, match="seven tiles"):
        scrabble.rack_points("ABCDEFGH")
    assert scrabble.clock_penalty_points(0) == 0
    assert scrabble.clock_penalty_points(1) == 10
    assert scrabble.clock_penalty_points(60) == 10
    assert scrabble.clock_penalty_points(61) == 20
    assert scrabble.division_for_rating(1_800) == "open"
    assert scrabble.division_for_rating(1_799) == "a"
    assert scrabble.division_for_rating(1_000) == "b"
    assert scrabble.division_for_rating(999) == "c"
    assert scrabble.game_fee_cents("open", "member") == 800
    assert scrabble.game_fee_cents("c", "junior") == 175
    assert scrabble.game_fee_cents("b", "guest") == 750
    assert scrabble.rating_delta(1_600, 1_600, 0) == 16
    assert scrabble.rating_delta(1_600, 1_600, 100) == 20
    # Upset: 200 points below, margin 50 -> 16 + 2 + 8.
    assert scrabble.rating_delta(1_400, 1_600, 50) == 26
    quote = scrabble.quote_scrabble("a", "guest", "QUIZ", 4)
    assert quote["fee_cents"] == 975
    assert quote["plain_score"] == 22
    refund = scrabble.cancellation_refund_cents(800, "2027-01-10T10:00:00Z", "2027-01-05T10:00:00Z")
    assert refund == 720


def test_blank_rack_and_clock_edges() -> None:
    assert scrabble.rack_points("??") == 0
    assert scrabble.rack_points("AEIOU") == 5
    assert scrabble.clock_penalty_points(600) == 100
    assert scrabble.division_for_rating(0) == "c"
    assert scrabble.division_for_rating(2_500) == "open"
    assert scrabble.play_score("ZA", "", "11", 1, 2) == 11
    assert scrabble.play_score("JAZZ", "Z", "1111", 1, 4) == 19
    assert scrabble.rating_delta(2_000, 1_000, 600) == 40
    with pytest.raises(ValidationError, match="rating"):
        scrabble.division_for_rating(2_501)
    with pytest.raises(ValidationError, match="overtime"):
        scrabble.clock_penalty_points(-1)
