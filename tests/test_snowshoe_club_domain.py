"""Snowshoe domain: grade fees, leader ratios, condition verdicts."""

from __future__ import annotations

import pytest

from rinkline import snowshoe_club as snowshoe
from rinkline.errors import ValidationError

START = "2027-01-10T09:00:00Z"


def test_fee_by_kind_and_grade_surcharge() -> None:
    assert snowshoe.fee_cents("member", "gentle") == 900
    assert snowshoe.fee_cents("guest", "moderate") == 1_840
    assert snowshoe.fee_cents("junior", "steep") == 650
    assert snowshoe.fee_cents("member", "steep") == 1_170
    assert snowshoe.deposit_cents("member") == 1_000
    assert snowshoe.deposit_cents("guest") == 2_500
    assert snowshoe.deposit_cents("junior") == 500
    with pytest.raises(ValidationError, match="member_kind"):
        snowshoe.fee_cents("patron", "gentle")
    with pytest.raises(ValidationError, match="grade"):
        snowshoe.fee_cents("member", "vertical")


def test_leader_ratio_rounds_up_by_grade() -> None:
    assert snowshoe.leaders_required(10, "gentle") == 1
    assert snowshoe.leaders_required(21, "gentle") == 3
    assert snowshoe.leaders_required(16, "moderate") == 2
    assert snowshoe.leaders_required(11, "steep") == 3
    assert snowshoe.leaders_required(5, "steep") == 1
    with pytest.raises(ValidationError, match="places"):
        snowshoe.leaders_required(0, "gentle")


def test_estimated_minutes_flat_pace_plus_ascent() -> None:
    assert snowshoe.estimated_minutes(8_000, 200, "gentle") == 140
    assert snowshoe.estimated_minutes(7_000, 350, "moderate") == 155
    assert snowshoe.estimated_minutes(3_000, 0, "steep") == 60
    # A short steep hop still rounds the climb up, never down.
    assert snowshoe.estimated_minutes(500, 10, "steep") == 11
    with pytest.raises(ValidationError, match="distance_m"):
        snowshoe.estimated_minutes(0, 0, "gentle")


def test_condition_verdict_snow_and_wind_lines() -> None:
    assert snowshoe.condition_verdict("gentle", 80, 20) == "open"
    assert snowshoe.condition_verdict("gentle", 79, 20) == "thin"
    assert snowshoe.condition_verdict("moderate", 119, 0) == "thin"
    assert snowshoe.condition_verdict("steep", 500, 36) == "windy"
    assert snowshoe.condition_verdict("steep", 500, 35) == "open"
    # Wind is reported before thin snow: the walk is off either way.
    assert snowshoe.condition_verdict("gentle", 0, 90) == "windy"
    with pytest.raises(ValidationError, match="negative"):
        snowshoe.condition_verdict("gentle", -1, 0)


def test_refund_notice_ladder_exact() -> None:
    assert snowshoe.refund_cents(1_840, START, "2027-01-06T09:00:00Z") == 1_840
    assert snowshoe.refund_cents(1_840, START, "2027-01-09T09:00:00Z") == 920
    assert snowshoe.refund_cents(1_840, START, "2027-01-10T04:00:00Z") == 460
    assert snowshoe.refund_cents(1_840, START, "2027-01-10T06:00:00Z") == 0


def test_boot_rack_ranges_by_kind() -> None:
    assert snowshoe.boot_fits("junior", 24)
    assert not snowshoe.boot_fits("junior", 25)
    assert snowshoe.boot_fits("member", 32)
    assert not snowshoe.boot_fits("guest", 21)
    with pytest.raises(ValidationError, match="member_kind"):
        snowshoe.boot_fits("patron", 28)


def test_quote_party_fee_deposits_and_leaders() -> None:
    quote = snowshoe.quote_snowshoe("steep", 2, 1, 1)
    assert quote["fee_cents"] == 5_070
    assert quote["deposit_cents"] == 5_000
    assert quote["leaders_required"] == 1
    empty = snowshoe.quote_snowshoe("gentle", 0, 0, 0)
    assert empty["fee_cents"] == 0
    assert empty["leaders_required"] == 0
    with pytest.raises(ValidationError, match="negative"):
        snowshoe.quote_snowshoe("gentle", -1, 0, 0)


def test_deck_length_bands_and_steep_step_up() -> None:
    assert snowshoe.deck_length_cm(50_000, "gentle") == 56
    assert snowshoe.deck_length_cm(60_000, "moderate") == 56
    assert snowshoe.deck_length_cm(70_000, "gentle") == 64
    assert snowshoe.deck_length_cm(70_000, "steep") == 76
    assert snowshoe.deck_length_cm(120_000, "steep") == 91
    with pytest.raises(ValidationError, match="below"):
        snowshoe.deck_length_cm(10_000, "gentle")
    with pytest.raises(ValidationError, match="past"):
        snowshoe.deck_length_cm(140_000, "gentle")


def test_turnaround_is_half_the_estimate_rounded_up() -> None:
    assert snowshoe.turnaround_minutes(7_000, 350, "moderate") == 78
    assert snowshoe.turnaround_minutes(8_000, 200, "gentle") == 70
    assert snowshoe.turnaround_minutes(3_000, 0, "steep") == 30


@pytest.mark.parametrize(
    ("kind", "grade", "expected"),
    [
        ("member", "gentle", 900),
        ("member", "moderate", 1_035),
        ("member", "steep", 1_170),
        ("guest", "gentle", 1_600),
        ("guest", "moderate", 1_840),
        ("guest", "steep", 2_080),
        ("junior", "gentle", 500),
        ("junior", "moderate", 575),
        ("junior", "steep", 650),
    ],
)
def test_fee_table_every_kind_and_grade(kind: str, grade: str, expected: int) -> None:
    assert snowshoe.fee_cents(kind, grade) == expected


@pytest.mark.parametrize(
    ("grade", "snow_mm", "wind_kmh", "expected"),
    [
        ("gentle", 80, 55, "open"),
        ("gentle", 80, 56, "windy"),
        ("moderate", 120, 45, "open"),
        ("moderate", 120, 46, "windy"),
        ("steep", 180, 35, "open"),
        ("steep", 179, 35, "thin"),
    ],
)
def test_condition_lines_at_the_boundary(
    grade: str, snow_mm: int, wind_kmh: int, expected: str
) -> None:
    assert snowshoe.condition_verdict(grade, snow_mm, wind_kmh) == expected
