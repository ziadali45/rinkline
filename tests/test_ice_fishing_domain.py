"""Ice fishing domain: thickness lines, bag limits, prize split."""

from __future__ import annotations

import pytest

from rinkline import ice_fishing as ice
from rinkline.errors import ValidationError


def test_entry_fee_by_category() -> None:
    assert ice.entry_fee_cents("adult") == 2_500
    assert ice.entry_fee_cents("junior") == 800
    assert ice.entry_fee_cents("family") == 4_000
    with pytest.raises(ValidationError, match="category"):
        ice.entry_fee_cents("corporate")
    quote = ice.quote_ice_fishing(2, 1, 1)
    assert quote["fee_cents"] == 9_800
    with pytest.raises(ValidationError, match="negative"):
        ice.quote_ice_fishing(-1, 0, 0)


def test_ice_verdict_thickness_and_load() -> None:
    assert ice.ice_verdict(99, 1) == "unsafe"
    assert ice.ice_verdict(100, 10) == "field"
    assert ice.ice_verdict(149, 10) == "field"
    assert ice.ice_verdict(180, 10) == "field"
    assert ice.ice_verdict(180, 60) == "unsafe"
    assert ice.ice_verdict(200, 60) == "crowd"
    with pytest.raises(ValidationError, match="negative"):
        ice.ice_verdict(-1, 0)


def test_catch_points_and_minimum_lengths() -> None:
    assert ice.catch_points("perch", 500, 200) == 700
    assert ice.catch_points("pike", 7_000, 800) == 7_800
    with pytest.raises(ValidationError, match="goes back"):
        ice.catch_points("pike", 100, 400)
    with pytest.raises(ValidationError, match="scales"):
        ice.catch_points("perch", 0, 200)
    with pytest.raises(ValidationError, match="species"):
        ice.catch_points("shark", 500, 500)


def test_verifier_line_and_bag_room() -> None:
    assert ice.needs_verifier("perch", 801)
    assert not ice.needs_verifier("perch", 800)
    assert ice.needs_verifier("pike", 6_001)
    assert ice.bag_room("pike", 2) == 0
    assert ice.bag_room("perch", 3) == 7
    assert ice.bag_room("perch", 99) == 0
    with pytest.raises(ValidationError, match="negative"):
        ice.bag_room("perch", -1)


def test_prize_split_sums_back_to_pot() -> None:
    assert ice.prize_split_cents(10_001) == (5_001, 3_000, 2_000)
    assert ice.prize_split_cents(7_300) == (3_650, 2_190, 1_460)
    assert ice.prize_split_cents(0) == (0, 0, 0)
    assert sum(ice.prize_split_cents(999)) == 999
    with pytest.raises(ValidationError, match="negative"):
        ice.prize_split_cents(-1)


def test_hole_spacing_and_verified_share() -> None:
    assert not ice.hole_spacing_ok(2_500, "north")
    assert ice.hole_spacing_ok(3_000, "south")
    assert ice.hole_spacing_ok(2_500, "east")
    assert ice.hole_spacing_ok(2_000, "west")
    with pytest.raises(ValidationError, match="zone"):
        ice.hole_spacing_ok(3_000, "middle")
    assert ice.verified_share_bp(3, 4) == 7_500
    assert ice.verified_share_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="inside"):
        ice.verified_share_bp(5, 4)


@pytest.mark.parametrize(
    ("species", "grams", "length_mm", "expected"),
    [
        ("perch", 200, 180, 380),
        ("trout", 1_000, 300, 1_300),
        ("walleye", 2_000, 450, 2_450),
        ("burbot", 1_500, 400, 1_900),
    ],
)
def test_points_table(species: str, grams: int, length_mm: int, expected: int) -> None:
    assert ice.catch_points(species, grams, length_mm) == expected


@pytest.mark.parametrize(
    ("thickness_mm", "anglers", "expected"),
    [
        (100, 1, "field"),
        (149, 49, "field"),
        (150, 49, "field"),
        (199, 50, "unsafe"),
        (200, 50, "crowd"),
    ],
)
def test_ice_lines_at_the_boundary(thickness_mm: int, anglers: int, expected: str) -> None:
    assert ice.ice_verdict(thickness_mm, anglers) == expected
