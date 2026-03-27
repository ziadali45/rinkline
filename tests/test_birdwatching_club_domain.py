"""Birdwatching domain: dawn windows, optics, rarity points."""

from __future__ import annotations

import pytest

from rinkline import birdwatching_club as birding
from rinkline.errors import ValidationError


def test_walk_fee_kind_at_member_share() -> None:
    assert birding.walk_fee_cents("dawn", "member") == 1_200
    assert birding.walk_fee_cents("day", "guest") == 1_200
    assert birding.walk_fee_cents("night", "junior") == 750
    with pytest.raises(ValidationError, match="walk_kind"):
        birding.walk_fee_cents("midnight", "member")
    with pytest.raises(ValidationError, match="member_kind"):
        birding.walk_fee_cents("dawn", "honorary")


def test_dawn_offset_and_window() -> None:
    sunrise = "2027-05-01T05:30:00Z"
    assert birding.dawn_offset_minutes("2027-05-01T05:00:00Z", sunrise) == -30
    assert birding.dawn_offset_minutes("2027-05-01T06:00:00Z", sunrise) == 30
    assert birding.dawn_window_ok("2027-05-01T04:30:00Z", sunrise)
    assert birding.dawn_window_ok("2027-05-01T06:00:00Z", sunrise)
    assert not birding.dawn_window_ok("2027-05-01T04:29:00Z", sunrise)
    assert not birding.dawn_window_ok("2027-05-01T06:01:00Z", sunrise)


def test_optics_exit_pupil_and_twilight() -> None:
    assert birding.exit_pupil_tenths(8, 42) == 52
    assert birding.exit_pupil_tenths(10, 42) == 42
    assert birding.twilight_factor(8, 42) == 18
    assert birding.optics_verdict(8, 42) == "bright"
    assert birding.optics_verdict(10, 42) == "balanced"
    assert birding.optics_verdict(12, 32) == "dim"
    with pytest.raises(ValidationError, match="positive"):
        birding.exit_pupil_tenths(0, 42)


def test_sighting_points_rarity_and_flock() -> None:
    assert birding.sighting_points("common", 1) == 1
    assert birding.sighting_points("uncommon", 5) == 5
    assert birding.sighting_points("scarce", 3) == 9
    assert birding.sighting_points("rare", 100) == 29
    with pytest.raises(ValidationError, match="rarity"):
        birding.sighting_points("mythical", 1)
    with pytest.raises(ValidationError, match="positive"):
        birding.sighting_points("common", 0)


def test_leaders_needed_rounds_up() -> None:
    assert birding.leaders_needed(1) == 1
    assert birding.leaders_needed(12) == 1
    assert birding.leaders_needed(13) == 2
    assert birding.leaders_needed(25) == 3
    with pytest.raises(ValidationError, match="positive"):
        birding.leaders_needed(0)


def test_cancellation_refund_ladder() -> None:
    starts = "2027-05-10T05:00:00Z"
    assert birding.cancellation_refund_cents(1_200, starts, "2027-05-01T05:00:00Z") == 1_080
    assert birding.cancellation_refund_cents(1_200, starts, "2027-05-08T05:00:00Z") == 600
    assert birding.cancellation_refund_cents(1_200, starts, "2027-05-09T16:00:00Z") == 300
    assert birding.cancellation_refund_cents(1_200, starts, "2027-05-10T04:00:00Z") == 0


def test_quote_fee_and_optics() -> None:
    quote = birding.quote_birdwatching("dawn", "guest", 8, 42)
    assert quote["fee_cents"] == 1_800
    assert quote["exit_pupil_tenths"] == 52
    assert quote["optics"] == "bright"


@pytest.mark.parametrize(
    ("rarity", "birds", "points"),
    [("common", 19, 10), ("uncommon", 2, 3), ("scarce", 1, 8), ("rare", 2, 20)],
)
def test_points_table(rarity: str, birds: int, points: int) -> None:
    assert birding.sighting_points(rarity, birds) == points


def test_migration_seasons() -> None:
    assert birding.migration_season(4) == "spring passage"
    assert birding.migration_season(6) == "breeding"
    assert birding.migration_season(9) == "autumn passage"
    assert birding.migration_season(1) == "wintering"
    with pytest.raises(ValidationError, match="one to twelve"):
        birding.migration_season(13)


def test_field_of_view_width() -> None:
    assert birding.field_of_view_m(8, 60, 1_000) == 131
    assert birding.field_of_view_m(10, 60, 1_000) == 105
    with pytest.raises(ValidationError, match="positive"):
        birding.field_of_view_m(0, 60, 1_000)


@pytest.mark.parametrize(
    ("walk_kind", "member_kind", "fee"),
    [
        ("dawn", "junior", 600),
        ("day", "member", 800),
        ("dusk", "guest", 1_500),
        ("night", "member", 1_500),
    ],
)
def test_fee_table(walk_kind: str, member_kind: str, fee: int) -> None:
    assert birding.walk_fee_cents(walk_kind, member_kind) == fee


@pytest.mark.parametrize(
    ("magnification", "objective", "verdict"),
    [(7, 50, "bright"), (8, 32, "balanced"), (12, 32, "dim")],
)
def test_optics_table(magnification: int, objective: int, verdict: str) -> None:
    assert birding.optics_verdict(magnification, objective) == verdict


@pytest.mark.parametrize(
    ("month", "season"),
    [
        (2, "wintering"),
        (3, "spring passage"),
        (5, "spring passage"),
        (7, "breeding"),
        (8, "autumn passage"),
        (11, "wintering"),
    ],
)
def test_season_table(month: int, season: str) -> None:
    assert birding.migration_season(month) == season


@pytest.mark.parametrize(("places", "leaders"), [(12, 1), (24, 2), (36, 3), (37, 4)])
def test_leader_table(places: int, leaders: int) -> None:
    assert birding.leaders_needed(places) == leaders


@pytest.mark.parametrize(
    ("magnification", "objective", "pupil"),
    [(7, 42, 60), (8, 32, 40), (10, 50, 50), (12, 42, 35)],
)
def test_pupil_table(magnification: int, objective: int, pupil: int) -> None:
    assert birding.exit_pupil_tenths(magnification, objective) == pupil


@pytest.mark.parametrize(("rarity", "birds", "points"), [("common", 3, 2), ("rare", 5, 22)])
def test_flock_table(rarity: str, birds: int, points: int) -> None:
    assert birding.sighting_points(rarity, birds) == points
