"""Snooker domain: break order, fouls, handicap starts."""

from __future__ import annotations

import pytest

from rinkline import snooker_club as snk
from rinkline.errors import ValidationError

MAXIMUM = tuple(["red", "black"] * 15 + list(snk.COLOUR_SEQUENCE))


def test_ball_values_and_foul_floor() -> None:
    assert snk.ball_points("red") == 1
    assert snk.ball_points("black") == 7
    assert snk.foul_points("yellow") == 4  # the four-point floor
    assert snk.foul_points("pink") == 6
    with pytest.raises(ValidationError, match="ball colour"):
        snk.ball_points("orange")


def test_maximum_break_and_partial_breaks() -> None:
    assert snk.break_points(MAXIMUM) == 147
    assert snk.reds_remaining(MAXIMUM) == 0
    assert snk.break_points(("red", "black", "red", "pink")) == 15
    assert snk.reds_remaining(("red", "black", "red", "pink")) == 13
    # A break may stop on a red; the visit simply ends there.
    assert snk.break_points(("red", "blue", "red")) == 7
    assert snk.parse_break("Red, BLACK , red") == ("red", "black", "red")
    with pytest.raises(ValidationError, match="at least one ball"):
        snk.parse_break(" , ")


def test_break_order_refusals() -> None:
    with pytest.raises(ValidationError, match="expected a red"):
        snk.break_points(("black",))
    with pytest.raises(ValidationError, match="another red"):
        snk.break_points(("red", "red"))
    closing = tuple(["red", "black"] * 15)
    with pytest.raises(ValidationError, match="colours close in order"):
        snk.break_points((*closing, "green"))
    with pytest.raises(ValidationError, match="nothing follows the final black"):
        snk.break_points((*MAXIMUM, "red"))


def test_handicap_start_cap_and_frame_winner() -> None:
    assert snk.handicap_start_points(10, 35) == 25
    assert snk.handicap_start_points(35, 10) == 25
    assert snk.handicap_start_points(-10, 60) == 40  # capped
    with pytest.raises(ValidationError, match="between -20 and 80"):
        snk.handicap_start_points(90, 0)
    assert snk.frame_winner(70, 40) == "player"
    assert snk.frame_winner(40, 70) == "opponent"
    with pytest.raises(ValidationError, match="re-spotted black"):
        snk.frame_winner(50, 50)


def test_fees_refund_and_quote() -> None:
    assert snk.match_fee_cents("guest") == 1_400
    with pytest.raises(ValidationError, match="member_kind"):
        snk.match_fee_cents("pro")
    refund = snk.cancellation_refund_cents(900, "2027-01-17T19:00:00Z", "2027-01-09T19:00:00Z")
    assert refund == 810  # eight days' notice, ninety percent
    quote = snk.quote_snooker(10, 35, "member")
    assert quote == {
        "handicap_start": 25,
        "fee_cents": 900,
        "maximum_break": 147,
        "foul_on_black": 7,
    }


def test_colour_sequence_and_reds_left_mid_break() -> None:
    assert snk.COLOUR_SEQUENCE == ("yellow", "green", "brown", "blue", "pink", "black")
    assert snk.ball_points("yellow") + snk.ball_points("green") == 5
    assert snk.ball_points("brown") + snk.ball_points("blue") == 9
    assert snk.break_points(("red", "yellow", "red", "green")) == 7
    assert snk.reds_remaining(("red", "yellow", "red", "green")) == 13
    assert snk.foul_points("red") == 4
    assert snk.foul_points("blue") == 5
    assert snk.handicap_start_points(20, 20) == 0
    assert snk.match_fee_cents("junior") == 500
    late = snk.cancellation_refund_cents(900, "2027-01-17T19:00:00Z", "2027-01-17T18:00:00Z")
    assert late == 0
