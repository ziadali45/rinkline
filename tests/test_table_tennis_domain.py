"""Table tennis domain: deuce, serve rotation, expedite."""

from __future__ import annotations

import pytest

from rinkline import table_tennis as pong
from rinkline.errors import ValidationError


def test_game_winner_and_valid_final_scores() -> None:
    assert pong.game_winner(11, 9) == 1
    assert pong.game_winner(9, 11) == 2
    assert pong.game_winner(10, 10) == 0
    assert pong.game_winner(11, 10) == 0
    assert pong.game_winner(14, 12) == 1
    assert pong.valid_final_score(11, 0) is True
    assert pong.valid_final_score(11, 9) is True
    assert pong.valid_final_score(12, 10) is True
    assert pong.valid_final_score(14, 12) is True
    # 12-9 could never be an ending: the game closed at 11-9.
    assert pong.valid_final_score(12, 9) is False
    assert pong.valid_final_score(11, 10) is False
    assert pong.valid_final_score(10, 8) is False


def test_serve_rotation_two_then_one_at_deuce() -> None:
    assert pong.next_server(0, 0, 1) == 1
    assert pong.next_server(1, 0, 1) == 1
    assert pong.next_server(2, 0, 1) == 2
    assert pong.next_server(3, 1, 1) == 1
    assert pong.next_server(9, 9, 1) == 2
    # From ten-all service alternates every single point.
    assert pong.next_server(10, 10, 1) == 1
    assert pong.next_server(11, 10, 1) == 2
    assert pong.next_server(11, 11, 1) == 1
    assert pong.next_server(12, 11, 1) == 2
    assert pong.next_server(0, 0, 2) == 2
    with pytest.raises(ValidationError, match="first_server"):
        pong.next_server(0, 0, 3)


def test_expedite_rating_fee_and_quote_exact() -> None:
    assert pong.expedite_applies(8, 9, 10) is True
    assert pong.expedite_applies(9, 9, 10) is False
    assert pong.expedite_applies(8, 9, 9) is False
    assert pong.games_to_win(3) == 2
    assert pong.games_to_win(7) == 4
    assert pong.rating_delta(1_800, 1_800) == 8
    assert pong.rating_delta(1_800, 1_950) == 13
    assert pong.rating_delta(1_500, 1_900) == 20
    assert pong.match_fee_cents(5, "member") == 550
    assert pong.match_fee_cents(7, "junior") == 350
    assert pong.match_fee_cents(3, "guest") == 600
    quote = pong.quote_table_tennis(5, "member", 10, 10)
    assert quote == {
        "best_of": 5,
        "fee_cents": 550,
        "games_to_win": 3,
        "next_server": 1,
        "game_winner": 0,
    }
    refund = pong.cancellation_refund_cents(550, "2027-01-10T10:00:00Z", "2027-01-07T10:00:00Z")
    assert refund == 440


def test_deuce_marathon_and_rating_band_edges() -> None:
    assert pong.valid_final_score(21, 19) is True
    assert pong.valid_final_score(21, 18) is False
    assert pong.game_winner(19, 21) == 2
    assert pong.next_server(20, 20, 2) == 2
    assert pong.next_server(21, 20, 2) == 1
    assert pong.rating_delta(2_000, 1_500) == 8
    assert pong.rating_delta(1_800, 1_824) == 8
    assert pong.rating_delta(1_800, 1_825) == 10
    assert pong.rating_delta(1_800, 2_099) == 16
    assert pong.rating_delta(1_800, 2_100) == 20
    with pytest.raises(ValidationError, match="best_of"):
        pong.games_to_win(4)
    with pytest.raises(ValidationError, match="member_kind"):
        pong.match_fee_cents(5, "patron")
