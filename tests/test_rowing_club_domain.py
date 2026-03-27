"""Rowing domain: classes, ballast, spans, river lines, fees."""

from __future__ import annotations

import pytest

from rinkline import rowing_club as rowing
from rinkline.errors import ValidationError


def test_seats_and_ballast_by_class() -> None:
    assert rowing.seats_for("single") == 1
    assert rowing.seats_for("quad") == 4
    assert rowing.seats_for("eight") == 8
    assert rowing.ballast_grams("single", 13_500) == 500
    assert rowing.ballast_grams("eight", 96_000) == 0
    assert rowing.ballast_grams("eight", 99_000) == 0
    with pytest.raises(ValidationError, match="boat_class"):
        rowing.seats_for("catamaran")
    with pytest.raises(ValidationError, match="positive"):
        rowing.ballast_grams("pair", 0)


def test_span_bands_sweep_wider_than_sculling() -> None:
    assert rowing.span_ok("eight", 1_680)
    assert not rowing.span_ok("eight", 1_700)
    assert rowing.span_ok("double", 1_620)
    assert not rowing.span_ok("double", 1_680)
    assert not rowing.span_ok("single", 1_570)


def test_river_verdict_lines() -> None:
    assert rowing.river_verdict(119, 34) == "open"
    assert rowing.river_verdict(120, 10) == "restricted"
    assert rowing.river_verdict(10, 35) == "restricted"
    assert rowing.river_verdict(200, 10) == "closed"
    assert rowing.river_verdict(10, 55) == "closed"
    with pytest.raises(ValidationError, match="negative"):
        rowing.river_verdict(-1, 10)


def test_outing_fee_started_half_hours_at_share() -> None:
    assert rowing.outing_fee_cents("four", "member", 60) == 1_800
    assert rowing.outing_fee_cents("four", "member", 61) == 2_700
    assert rowing.outing_fee_cents("eight", "guest", 30) == 2_100
    assert rowing.outing_fee_cents("single", "junior", 90) == 600
    with pytest.raises(ValidationError, match="member_kind"):
        rowing.outing_fee_cents("pair", "honorary", 60)
    with pytest.raises(ValidationError, match="positive"):
        rowing.outing_fee_cents("pair", "member", 0)


def test_erg_split_and_believability() -> None:
    assert rowing.erg_split_seconds(2_000, 420) == 105
    assert rowing.erg_split_seconds(1_000, 211) == 106
    assert rowing.split_believable(70)
    assert rowing.split_believable(240)
    assert not rowing.split_believable(69)
    assert not rowing.split_believable(241)
    with pytest.raises(ValidationError, match="positive"):
        rowing.erg_split_seconds(0, 420)


def test_handicap_and_crew_average() -> None:
    assert rowing.handicap_seconds("single", 2_000) == 90
    assert rowing.handicap_seconds("quad", 1_500) == 22
    assert rowing.handicap_seconds("eight", 5_000) == 0
    assert rowing.crew_average_grams(320_000, 4) == 80_000
    assert rowing.crew_average_grams(100_001, 3) == 33_333
    with pytest.raises(ValidationError, match="positive"):
        rowing.crew_average_grams(80_000, 0)


def test_cancellation_refund_ladder() -> None:
    starts = "2027-06-01T07:00:00Z"
    assert rowing.cancellation_refund_cents(1_800, starts, "2027-05-20T07:00:00Z") == 1_620
    assert rowing.cancellation_refund_cents(1_800, starts, "2027-05-29T07:00:00Z") == 900
    assert rowing.cancellation_refund_cents(1_800, starts, "2027-05-31T12:00:00Z") == 450
    assert rowing.cancellation_refund_cents(1_800, starts, "2027-06-01T06:00:00Z") == 0


def test_quote_fee_seats_and_handicap() -> None:
    quote = rowing.quote_rowing("four", "guest", 45)
    assert quote["seats"] == 4
    assert quote["coxed"] is True
    assert quote["fee_cents"] == 2_700
    assert quote["handicap_2000m_seconds"] == 36
    with pytest.raises(ValidationError, match="boat_class"):
        rowing.quote_rowing("galley", "member", 60)


@pytest.mark.parametrize(
    ("boat_class", "weight", "expected"),
    [
        ("single", 14_000, 0),
        ("pair", 26_000, 1_000),
        ("double", 25_500, 1_500),
        ("four", 48_000, 2_000),
        ("quad", 52_000, 0),
        ("eight", 90_000, 6_000),
    ],
)
def test_ballast_table(boat_class: str, weight: int, expected: int) -> None:
    assert rowing.ballast_grams(boat_class, weight) == expected


@pytest.mark.parametrize(
    ("flow", "wind", "expected"),
    [(0, 0, "open"), (119, 54, "restricted"), (199, 0, "restricted"), (0, 90, "closed")],
)
def test_river_table(flow: int, wind: int, expected: str) -> None:
    assert rowing.river_verdict(flow, wind) == expected


def test_stroke_rate_bands() -> None:
    assert rowing.stroke_rate_band(18) == "steady"
    assert rowing.stroke_rate_band(23) == "steady"
    assert rowing.stroke_rate_band(24) == "threshold"
    assert rowing.stroke_rate_band(33) == "threshold"
    assert rowing.stroke_rate_band(34) == "sprint"
    assert rowing.stroke_rate_band(42) == "sprint"
    with pytest.raises(ValidationError, match="outside"):
        rowing.stroke_rate_band(8)
    with pytest.raises(ValidationError, match="outside"):
        rowing.stroke_rate_band(61)


def test_drag_factor_from_weight() -> None:
    assert rowing.drag_factor(45_000) == 90
    assert rowing.drag_factor(75_000) == 110
    assert rowing.drag_factor(90_000) == 120
    assert rowing.drag_factor(135_000) == 150
    with pytest.raises(ValidationError, match="outside"):
        rowing.drag_factor(30_000)


def test_boat_speed_from_split() -> None:
    assert rowing.boat_speed_m_per_minute(100) == 300
    assert rowing.boat_speed_m_per_minute(120) == 250
    assert rowing.boat_speed_m_per_minute(90) == 333
    with pytest.raises(ValidationError, match="not believable"):
        rowing.boat_speed_m_per_minute(60)


@pytest.mark.parametrize(
    ("boat_class", "member_kind", "minutes", "fee"),
    [
        ("single", "member", 30, 400),
        ("pair", "guest", 60, 1_800),
        ("double", "junior", 120, 1_200),
        ("quad", "member", 90, 2_700),
        ("eight", "junior", 60, 1_400),
    ],
)
def test_fee_table(boat_class: str, member_kind: str, minutes: int, fee: int) -> None:
    assert rowing.outing_fee_cents(boat_class, member_kind, minutes) == fee


@pytest.mark.parametrize(
    ("distance", "seconds", "split"),
    [(500, 95, 95), (1_000, 200, 100), (2_000, 430, 108), (5_000, 1_100, 110)],
)
def test_split_table(distance: int, seconds: int, split: int) -> None:
    assert rowing.erg_split_seconds(distance, seconds) == split


@pytest.mark.parametrize(
    ("boat_class", "seats", "handicap"),
    [
        ("single", 1, 90),
        ("pair", 2, 60),
        ("double", 2, 56),
        ("four", 4, 36),
        ("quad", 4, 30),
        ("eight", 8, 0),
    ],
)
def test_class_table(boat_class: str, seats: int, handicap: int) -> None:
    assert rowing.seats_for(boat_class) == seats
    assert rowing.handicap_seconds(boat_class, 2_000) == handicap


@pytest.mark.parametrize(
    ("weight", "drag"),
    [(50_000, 93), (60_000, 100), (70_000, 106), (80_000, 113), (100_000, 126)],
)
def test_drag_table(weight: int, drag: int) -> None:
    assert rowing.drag_factor(weight) == drag


@pytest.mark.parametrize(("split", "speed"), [(80, 375), (100, 300), (125, 240), (150, 200)])
def test_speed_table(split: int, speed: int) -> None:
    assert rowing.boat_speed_m_per_minute(split) == speed


@pytest.mark.parametrize(("rate", "band"), [(20, "steady"), (28, "threshold"), (38, "sprint")])
def test_rate_table(rate: int, band: str) -> None:
    assert rowing.stroke_rate_band(rate) == band
