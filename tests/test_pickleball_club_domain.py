"""Pickleball domain: side-out rotation, targets, rating bands."""

from __future__ import annotations

import pytest

from rinkline import pickleball_club as pkl
from rinkline.errors import ValidationError


def test_game_winner_margin_and_cap() -> None:
    assert pkl.game_winner(11, 9, 11) == "us"
    assert pkl.game_winner(9, 11, 11) == "them"
    assert pkl.game_winner(11, 10, 11) is None  # one clear is not enough
    assert pkl.game_winner(12, 10, 11) == "us"  # deuce settled
    assert pkl.game_winner(15, 14, 11) == "us"  # the cap, any margin
    assert pkl.game_winner(10, 10, 11) is None
    with pytest.raises(ValidationError, match="cap"):
        pkl.game_winner(16, 14, 11)
    with pytest.raises(ValidationError, match="already have ended"):
        pkl.game_winner(13, 10, 11)
    with pytest.raises(ValidationError, match="not a finished game"):
        pkl.validate_final_score(11, 10, 11)


def test_next_serve_rotation() -> None:
    # Winning on serve keeps the same server serving.
    assert pkl.next_serve("us", 1, "us", "doubles") == ("us", 1)
    # Losing as first server hands the serve to the partner.
    assert pkl.next_serve("us", 1, "them", "doubles") == ("us", 2)
    # Losing as second server is the side out.
    assert pkl.next_serve("us", 2, "them", "doubles") == ("them", 1)
    assert pkl.next_serve("them", 2, "them", "doubles") == ("them", 2)
    # Singles has one server, so any lost rally is a side out.
    assert pkl.next_serve("us", 1, "them", "singles") == ("them", 1)
    with pytest.raises(ValidationError, match="no second server"):
        pkl.next_serve("us", 2, "us", "singles")
    assert pkl.score_call(7, 5, 2) == "7-5-2"
    assert pkl.other_side("them") == "us"


def test_rating_bands_fees_and_quote() -> None:
    assert pkl.rating_band(250) == "novice"
    assert pkl.rating_band(350) == "intermediate"
    assert pkl.rating_band(450) == "advanced"
    assert pkl.rating_band(550) == "open"
    with pytest.raises(ValidationError, match="rating_hundredths"):
        pkl.rating_band(900)
    assert pkl.match_fee_cents("guest") == 950
    refund = pkl.cancellation_refund_cents(600, "2027-01-17T10:00:00Z", "2027-01-17T09:00:00Z")
    assert refund == 0  # inside a day, nothing back
    quote = pkl.quote_pickleball(11, "member", 350)
    assert quote == {
        "target_points": 11,
        "cap_points": 15,
        "fee_cents": 600,
        "rating_band": "intermediate",
        "games_to_win_match": 2,
    }


def test_targets_bands_and_singles_rotation() -> None:
    assert pkl.game_cap(15) == 19
    assert pkl.game_cap(21) == 25
    assert pkl.game_winner(21, 19, 21) == "us"
    assert pkl.game_winner(20, 20, 21) is None
    assert pkl.next_serve("them", 1, "us", "singles") == ("us", 1)
    assert pkl.next_serve("them", 1, "them", "doubles") == ("them", 1)
    assert pkl.rating_band(200) == "novice"
    assert pkl.rating_band(800) == "open"
    assert pkl.match_fee_cents("junior") == 350
    assert pkl.score_call(0, 0, 1) == "0-0-1"
