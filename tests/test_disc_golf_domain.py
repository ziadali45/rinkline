"""Disc golf domain: par bands, flight numbers, fees, ratings."""

from __future__ import annotations

import pytest

from rinkline import disc_golf as golf
from rinkline.errors import ValidationError


def test_par_by_distance_band() -> None:
    assert golf.par_for_distance(60) == 2
    assert golf.par_for_distance(75) == 2
    assert golf.par_for_distance(76) == 3
    assert golf.par_for_distance(140) == 3
    assert golf.par_for_distance(141) == 4
    assert golf.par_for_distance(220) == 4
    assert golf.par_for_distance(221) == 5
    with pytest.raises(ValidationError, match="twenty"):
        golf.par_for_distance(10)


def test_stability_from_turn_and_fade() -> None:
    assert golf.stability(-3, 1) == "understable"
    assert golf.stability(-1, 1) == "stable"
    assert golf.stability(0, 1) == "stable"
    assert golf.stability(0, 3) == "overstable"
    with pytest.raises(ValidationError, match="flight-number"):
        golf.stability(-6, 1)


def test_speed_bands_by_disc_kind() -> None:
    assert golf.speed_ok("putter", 2)
    assert not golf.speed_ok("putter", 9)
    assert golf.speed_ok("midrange", 5)
    assert golf.speed_ok("fairway", 7)
    assert golf.speed_ok("distance", 13)
    with pytest.raises(ValidationError, match="disc_kind"):
        golf.speed_ok("frisbee", 5)


def test_round_fee_size_at_member_share() -> None:
    assert golf.round_fee_cents(9, "member") == 600
    assert golf.round_fee_cents(18, "guest") == 1_500
    assert golf.round_fee_cents(27, "junior") == 700
    with pytest.raises(ValidationError, match="9, 18, or 27"):
        golf.round_fee_cents(12, "member")


def test_score_names() -> None:
    assert golf.score_name(1, 3) == "ace"
    assert golf.score_name(2, 4) == "eagle"
    assert golf.score_name(2, 3) == "birdie"
    assert golf.score_name(3, 3) == "par"
    assert golf.score_name(4, 3) == "bogey"
    assert golf.score_name(6, 3) == "+3"


def test_rating_and_league_points() -> None:
    assert golf.round_rating(54, 54) == 1_000
    assert golf.round_rating(48, 54) == 1_060
    assert golf.round_rating(70, 54) == 840
    assert golf.round_rating(20, 54) == 1_100
    assert golf.league_points(-4) == 70
    assert golf.league_points(0) == 50
    assert golf.league_points(20) == 0


def test_quote_and_refund_ladder() -> None:
    quote = golf.quote_disc_golf(18, "guest", 120)
    assert quote["fee_cents"] == 1_500
    assert quote["hole_par"] == 3
    starts = "2027-01-10T10:00:00Z"
    assert golf.cancellation_refund_cents(1_000, starts, "2027-01-08T10:00:00Z") == 900
    assert golf.cancellation_refund_cents(1_000, starts, "2027-01-10T05:00:00Z") == 500
    assert golf.cancellation_refund_cents(1_000, starts, "2027-01-10T08:30:00Z") == 250


@pytest.mark.parametrize(("distance", "par"), [(30, 2), (100, 3), (180, 4), (300, 5)])
def test_par_table(distance: int, par: int) -> None:
    assert golf.par_for_distance(distance) == par


def test_disc_for_distance_and_wind() -> None:
    assert golf.disc_for_distance(30, 0) == "putter"
    assert golf.disc_for_distance(60, 0) == "midrange"
    assert golf.disc_for_distance(100, 0) == "fairway"
    assert golf.disc_for_distance(100, 15) == "distance"
    assert golf.disc_for_distance(150, 0) == "distance"
    with pytest.raises(ValidationError, match="outside"):
        golf.disc_for_distance(0, 0)


def test_putt_circles() -> None:
    assert golf.putt_circle(2) == "tap-in"
    assert golf.putt_circle(10) == "circle-one"
    assert golf.putt_circle(18) == "circle-two"
    with pytest.raises(ValidationError, match="negative"):
        golf.putt_circle(-1)


@pytest.mark.parametrize(
    ("turn", "fade", "expected"),
    [(-5, 0, "understable"), (-2, 0, "understable"), (-1, 2, "stable"), (1, 5, "overstable")],
)
def test_stability_table(turn: int, fade: int, expected: str) -> None:
    assert golf.stability(turn, fade) == expected


@pytest.mark.parametrize(
    ("throws", "par", "name"),
    [(2, 5, "albatross"), (3, 4, "birdie"), (5, 4, "bogey"), (7, 4, "+3")],
)
def test_score_name_table(throws: int, par: int, name: str) -> None:
    assert golf.score_name(throws, par) == name


@pytest.mark.parametrize(
    ("holes", "member_kind", "fee"),
    [(9, "junior", 300), (18, "member", 1_000), (27, "guest", 2_100)],
)
def test_fee_table(holes: int, member_kind: str, fee: int) -> None:
    assert golf.round_fee_cents(holes, member_kind) == fee


@pytest.mark.parametrize(("relative", "points"), [(-9, 95), (-2, 60), (3, 35), (10, 0)])
def test_league_table(relative: int, points: int) -> None:
    assert golf.league_points(relative) == points


@pytest.mark.parametrize(
    ("distance", "wind", "kind"),
    [(20, 0, "putter"), (50, 10, "midrange"), (90, 5, "fairway"), (130, 0, "distance")],
)
def test_disc_choice_table(distance: int, wind: int, kind: str) -> None:
    assert golf.disc_for_distance(distance, wind) == kind


@pytest.mark.parametrize(
    ("distance", "zone"), [(1, "tap-in"), (7, "circle-one"), (15, "circle-two")]
)
def test_putt_table(distance: int, zone: str) -> None:
    assert golf.putt_circle(distance) == zone
