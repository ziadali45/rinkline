"""Badminton domain: rally scoring, shuttle speeds, tensions."""

from __future__ import annotations

import pytest

from rinkline import badminton_club as badminton
from rinkline.errors import ValidationError


def test_game_winner_rally_scoring() -> None:
    assert badminton.game_winner(21, 19) == "home"
    assert badminton.game_winner(19, 21) == "away"
    assert badminton.game_winner(21, 20) is None
    assert badminton.game_winner(20, 20) is None
    assert badminton.game_winner(29, 29) is None
    assert badminton.game_winner(30, 29) == "home"
    assert badminton.game_winner(28, 30) == "away"
    with pytest.raises(ValidationError, match="thirty"):
        badminton.game_winner(31, 29)


def test_game_score_legal_only_stopping_scores() -> None:
    assert badminton.game_score_legal(21, 0)
    assert badminton.game_score_legal(21, 19)
    assert badminton.game_score_legal(22, 20)
    assert badminton.game_score_legal(30, 29)
    assert badminton.game_score_legal(30, 28)
    assert not badminton.game_score_legal(25, 20)
    assert not badminton.game_score_legal(21, 20)
    assert not badminton.game_score_legal(30, 20)
    assert not badminton.game_score_legal(22, 19)


def test_shuttle_speed_by_hall_temperature() -> None:
    assert badminton.shuttle_speed(150) == 76
    assert badminton.shuttle_speed(160) == 77
    assert badminton.shuttle_speed(209) == 77
    assert badminton.shuttle_speed(210) == 78
    assert badminton.shuttle_speed(300) == 79
    with pytest.raises(ValidationError, match="outside"):
        badminton.shuttle_speed(451)


def test_tension_bands_and_restring_hours() -> None:
    assert badminton.tension_ok("social", 18)
    assert not badminton.tension_ok("social", 30)
    assert badminton.tension_ok("county", 32)
    assert badminton.restring_due_hours("social") == 60
    assert badminton.restring_due_hours("county") == 25
    with pytest.raises(ValidationError, match="grade"):
        badminton.tension_ok("pro", 28)


def test_peak_band_and_court_fee() -> None:
    assert badminton.peak_band("2027-01-10T16:59:00Z") == "off_peak"
    assert badminton.peak_band("2027-01-10T17:00:00Z") == "peak"
    assert badminton.court_fee_cents("2027-01-10T10:00:00Z", 60) == 1_000
    assert badminton.court_fee_cents("2027-01-10T18:00:00Z", 61) == 2_700
    with pytest.raises(ValidationError, match="positive"):
        badminton.court_fee_cents("2027-01-10T18:00:00Z", 0)


def test_ladder_points_margin_capped() -> None:
    assert badminton.ladder_points(2, 0, 14) == 34
    assert badminton.ladder_points(2, 1, 40) == 36
    assert badminton.ladder_points(0, 2, -40) == -28
    assert badminton.shuttles_grams(6) == 30
    with pytest.raises(ValidationError, match="negative"):
        badminton.ladder_points(-1, 0, 0)


def test_cancellation_refund_ladder() -> None:
    starts = "2027-01-10T18:00:00Z"
    assert badminton.cancellation_refund_cents(1_800, starts, "2027-01-08T18:00:00Z") == 1_620
    assert badminton.cancellation_refund_cents(1_800, starts, "2027-01-10T05:00:00Z") == 900
    assert badminton.cancellation_refund_cents(1_800, starts, "2027-01-10T15:00:00Z") == 450
    assert badminton.cancellation_refund_cents(1_800, starts, "2027-01-10T17:30:00Z") == 0


def test_quote_fee_band_and_speed() -> None:
    quote = badminton.quote_badminton("2027-01-10T18:00:00Z", 60, 200)
    assert quote["peak_band"] == "peak"
    assert quote["fee_cents"] == 1_800
    assert quote["shuttle_speed"] == 77


@pytest.mark.parametrize(
    ("home", "away", "legal"),
    [(21, 18, True), (24, 22, True), (24, 21, False), (29, 27, True), (15, 21, True)],
)
def test_legal_table(home: int, away: int, legal: bool) -> None:
    assert badminton.game_score_legal(home, away) is legal


def test_grip_size_by_hand_length() -> None:
    assert badminton.grip_size(160) == "G6"
    assert badminton.grip_size(180) == "G5"
    assert badminton.grip_size(200) == "G4"
    assert badminton.grip_size(220) == "G3"
    with pytest.raises(ValidationError, match="outside"):
        badminton.grip_size(100)


def test_rally_seconds_estimate_by_format() -> None:
    assert badminton.rally_seconds_estimate(80, "singles") == 2_240
    assert badminton.rally_seconds_estimate(80, "doubles") == 1_760
    assert badminton.rally_seconds_estimate(80, "mixed") == 1_920
    with pytest.raises(ValidationError, match="match_format"):
        badminton.rally_seconds_estimate(80, "triples")


def test_shuttle_tube_cents_by_grade() -> None:
    assert badminton.shuttle_tube_cents(12, "social") == 1_080
    assert badminton.shuttle_tube_cents(12, "club") == 1_680
    assert badminton.shuttle_tube_cents(12, "county") == 2_520
    with pytest.raises(ValidationError, match="tube order"):
        badminton.shuttle_tube_cents(0, "club")


@pytest.mark.parametrize(
    ("starts", "minutes", "fee"),
    [
        ("2027-01-10T09:00:00Z", 30, 500),
        ("2027-01-10T09:00:00Z", 90, 1_500),
        ("2027-01-10T17:00:00Z", 30, 900),
        ("2027-01-10T19:00:00Z", 120, 3_600),
    ],
)
def test_fee_table(starts: str, minutes: int, fee: int) -> None:
    assert badminton.court_fee_cents(starts, minutes) == fee


@pytest.mark.parametrize(("temp", "speed"), [(100, 76), (180, 77), (230, 78), (280, 79)])
def test_speed_table(temp: int, speed: int) -> None:
    assert badminton.shuttle_speed(temp) == speed


@pytest.mark.parametrize(
    ("grade", "low", "high", "hours"),
    [("social", 18, 24, 60), ("club", 22, 28, 40), ("county", 26, 32, 25)],
)
def test_grade_table(grade: str, low: int, high: int, hours: int) -> None:
    assert badminton.tension_ok(grade, low)
    assert badminton.tension_ok(grade, high)
    assert not badminton.tension_ok(grade, high + 1)
    assert badminton.restring_due_hours(grade) == hours


@pytest.mark.parametrize(
    ("won", "lost", "diff", "points"),
    [(2, 0, 0, 20), (2, 1, 5, 21), (1, 2, -5, -3), (0, 2, -30, -28)],
)
def test_ladder_table(won: int, lost: int, diff: int, points: int) -> None:
    assert badminton.ladder_points(won, lost, diff) == points


@pytest.mark.parametrize(("hand", "grip"), [(150, "G6"), (175, "G5"), (195, "G4"), (215, "G3")])
def test_grip_table(hand: int, grip: str) -> None:
    assert badminton.grip_size(hand) == grip


@pytest.mark.parametrize(("shuttles", "grade", "cents"), [(6, "social", 540), (6, "county", 1_260)])
def test_tube_table(shuttles: int, grade: str, cents: int) -> None:
    assert badminton.shuttle_tube_cents(shuttles, grade) == cents
