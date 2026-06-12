"""Golf domain: slope, allowance, stroke index, Stableford."""

from __future__ import annotations

import pytest

from rinkline import golf_club as golf
from rinkline.errors import ValidationError


def test_course_and_playing_handicap_exact() -> None:
    assert golf.course_handicap_tenths(124, 113) == 124
    assert golf.course_handicap_tenths(124, 130) == 143  # 142.65, half-up
    assert golf.course_handicap_tenths(-20, 130) == -23
    assert golf.playing_handicap(180, 113) == 17  # 18.0 at 95 percent
    assert golf.playing_handicap(124, 130) == 14
    with pytest.raises(ValidationError, match="slope"):
        golf.course_handicap_tenths(124, 200)
    with pytest.raises(ValidationError, match="handicap_tenths"):
        golf.course_handicap_tenths(600, 113)


def test_strokes_received_by_stroke_index() -> None:
    assert golf.strokes_received(18, 7, 18) == 1
    assert golf.strokes_received(19, 1, 18) == 2
    assert golf.strokes_received(19, 2, 18) == 1
    assert golf.strokes_received(9, 9, 18) == 1
    assert golf.strokes_received(9, 10, 18) == 0
    # A plus handicap gives shots back from the easiest holes.
    assert golf.strokes_received(-2, 18, 18) == -1
    assert golf.strokes_received(-2, 17, 18) == -1
    assert golf.strokes_received(-2, 16, 18) == 0
    with pytest.raises(ValidationError, match="stroke_index"):
        golf.strokes_received(10, 19, 18)


def test_stableford_points_from_net_score() -> None:
    assert golf.stableford_points(4, 4, 0) == 2  # net par
    assert golf.stableford_points(4, 5, 1) == 2  # shot makes the par
    assert golf.stableford_points(4, 3, 0) == 3  # net birdie
    assert golf.stableford_points(5, 3, 1) == 5  # net albatross
    assert golf.stableford_points(4, 7, 0) == 0  # floored, never negative
    assert golf.stableford_points(4, 0, 1) == 0  # picked up
    with pytest.raises(ValidationError, match="par"):
        golf.stableford_points(2, 3, 0)


def test_gross_fees_refund_and_quote() -> None:
    assert golf.gross_to_par(85, 72) == 13
    assert golf.gross_to_par(70, 72) == -2
    assert golf.green_fee_cents("guest") == 4_500
    with pytest.raises(ValidationError, match="member_kind"):
        golf.green_fee_cents("pro")
    refund = golf.cancellation_refund_cents(2_500, "2027-01-17T09:00:00Z", "2027-01-16T09:00:00Z")
    assert refund == 625  # one day's notice, twenty-five percent
    quote = golf.quote_golf(124, 130, "member")
    assert quote["playing_handicap"] == 14
    assert quote["fee_cents"] == 2_500


def test_allowance_and_shots_on_nine_hole_card() -> None:
    assert golf.playing_handicap(0, 113) == 0
    assert golf.playing_handicap(360, 113) == 34
    assert golf.course_handicap_tenths(360, 140) == 446
    assert golf.strokes_received(17, 8, 9) == 2
    assert golf.strokes_received(17, 9, 9) == 1
    assert golf.strokes_received(0, 1, 18) == 0
    assert golf.stableford_points(3, 2, 0) == 3
    assert golf.stableford_points(6, 6, 2) == 4
    assert golf.green_fee_cents("junior") == 1_200
    early = golf.cancellation_refund_cents(2_500, "2027-01-17T09:00:00Z", "2027-01-01T09:00:00Z")
    assert early == 2_250
