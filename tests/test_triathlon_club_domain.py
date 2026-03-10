"""Triathlon domain: age groups, fees, wetsuit lines, waves."""

from __future__ import annotations

import pytest

from rinkline import triathlon_club as tri
from rinkline.errors import ValidationError


def test_age_group_from_explicit_years() -> None:
    assert tri.age_group(2010, 2027) == "junior"
    assert tri.age_group(2007, 2027) == "senior"
    assert tri.age_group(1995, 2027) == "senior"
    assert tri.age_group(1977, 2027) == "veteran"
    with pytest.raises(ValidationError, match="outside"):
        tri.age_group(2020, 2027)
    with pytest.raises(ValidationError, match="outside"):
        tri.age_group(1900, 2027)


def test_entry_fee_class_base_at_age_share() -> None:
    assert tri.entry_fee_cents("sprint", "junior") == 2_250
    assert tri.entry_fee_cents("olympic", "senior") == 7_500
    assert tri.entry_fee_cents("half", "veteran") == 10_500
    assert tri.entry_fee_cents("full", "senior") == 28_000
    with pytest.raises(ValidationError, match="distance_class"):
        tri.entry_fee_cents("ultra", "senior")
    with pytest.raises(ValidationError, match="age_group"):
        tri.entry_fee_cents("sprint", "elite")


def test_wetsuit_lines_in_tenths() -> None:
    assert tri.wetsuit_verdict(159) == "mandatory"
    assert tri.wetsuit_verdict(160) == "optional"
    assert tri.wetsuit_verdict(245) == "optional"
    assert tri.wetsuit_verdict(246) == "forbidden"
    with pytest.raises(ValidationError, match="outside"):
        tri.wetsuit_verdict(401)


def test_wave_seeding_by_swim_pace() -> None:
    assert tri.wave_for_swim(1_350, 1_500) == 1
    assert tri.wave_for_swim(1_800, 1_500) == 3
    assert tri.wave_for_swim(3_000, 1_500) == 11
    # Nobody seeds past the last wave the lake holds.
    assert tri.wave_for_swim(3_600, 1_500) == 12
    with pytest.raises(ValidationError, match="positive"):
        tri.wave_for_swim(0, 1_500)


def test_pace_and_believable_splits() -> None:
    assert tri.pace_seconds_per_km("swim", 1_350, "olympic") == 900
    assert tri.pace_seconds_per_km("bike", 3_600, "olympic") == 90
    assert tri.pace_seconds_per_km("run", 2_400, "olympic") == 240
    with pytest.raises(ValidationError, match="no distance"):
        tri.pace_seconds_per_km("t1", 60, "olympic")
    assert tri.split_believable("swim", 450, "sprint")
    assert not tri.split_believable("swim", 400, "sprint")
    assert tri.split_believable("t1", 60, "sprint")
    assert not tri.split_believable("t2", 5, "sprint")


def test_penalty_seconds_by_kind() -> None:
    assert tri.penalty_seconds("drafting") == 300
    assert tri.penalty_seconds("littering") == 60
    assert tri.penalty_seconds("course_cut") == 600
    assert tri.penalty_seconds("mount_line") == 30
    with pytest.raises(ValidationError, match="penalty kind"):
        tri.penalty_seconds("shortcut")


def test_withdrawal_refund_ladder() -> None:
    starts = "2027-06-01T07:00:00Z"
    assert tri.withdrawal_refund_cents(7_500, starts, "2027-04-01T07:00:00Z") == 6_750
    assert tri.withdrawal_refund_cents(7_500, starts, "2027-05-20T07:00:00Z") == 3_750
    assert tri.withdrawal_refund_cents(7_500, starts, "2027-05-30T07:00:00Z") == 1_875
    assert tri.withdrawal_refund_cents(7_500, starts, "2027-05-31T12:00:00Z") == 0


def test_quote_fee_group_and_metres() -> None:
    quote = tri.quote_triathlon("half", 1970, 2027)
    assert quote["age_group"] == "veteran"
    assert quote["fee_cents"] == 10_500
    assert quote["metres"] == (1_900, 90_000, 21_100)
    with pytest.raises(ValidationError, match="distance_class"):
        tri.quote_triathlon("ultra", 1995, 2027)


def test_cutoffs_and_finish_clock() -> None:
    assert tri.cutoff_seconds("olympic", "swim") == 3_600
    assert tri.cutoff_seconds("olympic", "bike") == 9_000
    assert tri.cutoff_seconds("full", "run") == 21_600
    assert tri.within_cutoff("olympic", "bike", 9_000)
    assert not tri.within_cutoff("olympic", "bike", 9_001)
    with pytest.raises(ValidationError, match="no cutoff"):
        tri.cutoff_seconds("olympic", "t1")
    assert tri.finish_clock(7_755) == "2:09:15"
    assert tri.finish_clock(0) == "0:00:00"
    assert tri.finish_clock(3_661) == "1:01:01"
    with pytest.raises(ValidationError, match="negative"):
        tri.finish_clock(-1)


@pytest.mark.parametrize(
    ("distance_class", "group", "expected"),
    [
        ("sprint", "senior", 4_500),
        ("sprint", "veteran", 3_375),
        ("olympic", "junior", 3_750),
        ("half", "senior", 14_000),
        ("full", "junior", 14_000),
        ("full", "veteran", 21_000),
    ],
)
def test_fee_table(distance_class: str, group: str, expected: int) -> None:
    assert tri.entry_fee_cents(distance_class, group) == expected


@pytest.mark.parametrize(
    ("birth_year", "expected"),
    [(2013, "junior"), (2008, "junior"), (2007, "senior"), (1978, "senior"), (1977, "veteran")],
)
def test_age_group_boundaries(birth_year: int, expected: str) -> None:
    assert tri.age_group(birth_year, 2027) == expected
