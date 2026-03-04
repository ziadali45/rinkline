"""Geocaching domain: ratings, microdegrees, maintenance clock."""

from __future__ import annotations

import pytest

from rinkline import geocaching_club as geo
from rinkline.errors import ValidationError


def test_find_points_from_ratings_and_bonus() -> None:
    assert geo.find_points(25, 30, False) == 75
    assert geo.find_points(25, 30, True) == 100
    assert geo.find_points(10, 10, False) == 10
    assert geo.find_points(50, 50, True) == 275
    with pytest.raises(ValidationError, match="half steps"):
        geo.find_points(12, 30, False)
    with pytest.raises(ValidationError, match="half steps"):
        geo.find_points(25, 55, False)


def test_microdegrees_render_exactly() -> None:
    assert geo.format_microdegrees(51_477_200, "latitude") == "51.477200"
    assert geo.format_microdegrees(-127_800, "longitude") == "-0.127800"
    assert geo.format_microdegrees(0, "latitude") == "0.000000"
    assert geo.format_microdegrees(-33_856_800, "latitude") == "-33.856800"
    assert geo.format_microdegrees(180_000_000, "longitude") == "180.000000"
    with pytest.raises(ValidationError, match="outside"):
        geo.format_microdegrees(90_000_001, "latitude")
    with pytest.raises(ValidationError, match="axis"):
        geo.format_microdegrees(0, "altitude")


def test_separation_rule_boundary() -> None:
    assert geo.too_close(51_000_000, 0, 51_000_000, 0)
    assert geo.too_close(51_000_000, 0, 51_001_449, 0)
    # Exactly the minimum separation is clear of the rule.
    assert not geo.too_close(51_000_000, 0, 51_001_450, 0)
    assert not geo.too_close(51_000_000, 0, 51_010_000, 10_000)


def test_maintenance_clock_and_dnf_streak() -> None:
    assert geo.maintenance_verdict(3, "2027-01-01T00:00:00Z", "2027-01-02T00:00:00Z") == "due"
    assert geo.maintenance_verdict(0, "2027-01-01T00:00:00Z", "2027-06-29T00:00:00Z") == "sound"
    assert geo.maintenance_verdict(0, "2027-01-01T00:00:00Z", "2027-06-30T00:00:00Z") == "due"
    assert geo.maintenance_verdict(2, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z") == "sound"
    with pytest.raises(ValidationError, match="negative"):
        geo.maintenance_verdict(-1, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")


def test_quote_states_both_point_values() -> None:
    quote = geo.quote_geocaching(25, 30)
    assert quote["find_points"] == 75
    assert quote["first_to_find_points"] == 100
    with pytest.raises(ValidationError, match="half steps"):
        geo.quote_geocaching(0, 30)


def test_rating_label_find_rate_and_age() -> None:
    assert geo.rating_label(25) == "2.5"
    assert geo.rating_label(10) == "1.0"
    assert geo.rating_label(50) == "5.0"
    with pytest.raises(ValidationError, match="half steps"):
        geo.rating_label(33)
    assert geo.find_rate_bp(3, 1) == 7_500
    assert geo.find_rate_bp(0, 0) == 0
    assert geo.find_rate_bp(1, 3) == 2_500
    with pytest.raises(ValidationError, match="negative"):
        geo.find_rate_bp(-1, 0)
    assert geo.cache_age_days("2027-01-03T10:00:00Z", "2027-01-10T09:00:00Z") == 6
    assert geo.cache_age_days("2027-01-03T10:00:00Z", "2027-01-03T10:00:00Z") == 0
    with pytest.raises(ValidationError, match="before"):
        geo.cache_age_days("2027-01-03T10:00:00Z", "2027-01-02T10:00:00Z")


@pytest.mark.parametrize(
    ("difficulty", "terrain", "expected"),
    [(10, 10, 10), (15, 20, 30), (20, 25, 50), (35, 40, 140), (50, 45, 225)],
)
def test_points_table(difficulty: int, terrain: int, expected: int) -> None:
    assert geo.find_points(difficulty, terrain, False) == expected
    assert geo.find_points(difficulty, terrain, True) == expected + 25


@pytest.mark.parametrize(
    ("microdegrees", "axis", "expected"),
    [
        (1, "latitude", "0.000001"),
        (-1, "longitude", "-0.000001"),
        (90_000_000, "latitude", "90.000000"),
        (-180_000_000, "longitude", "-180.000000"),
        (12_345_678, "latitude", "12.345678"),
    ],
)
def test_microdegree_edges(microdegrees: int, axis: str, expected: str) -> None:
    assert geo.format_microdegrees(microdegrees, axis) == expected
