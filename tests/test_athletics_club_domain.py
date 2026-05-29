"""Athletics domain: points, wind legality, false starts."""

from __future__ import annotations

import pytest

from rinkline import athletics_club as ath
from rinkline.errors import ValidationError


def test_track_points_from_reference() -> None:
    # 100 m reference 15.00 s; 12.50 s is 250 cs under, four each.
    assert ath.event_points("sprint_100", 1_250) == 1_000
    assert ath.event_points("sprint_100", 1_500) == 0
    assert ath.event_points("sprint_100", 1_600) == 0
    # 200 m: two points a centisecond under 32.00 s.
    assert ath.event_points("sprint_200", 2_800) == 800
    # 800 m: one point per ten centiseconds under 150.00 s.
    assert ath.event_points("middle_800", 13_000) == 200


def test_field_points_from_reference() -> None:
    # Long jump: one point per five millimetres past 4.000 m.
    assert ath.event_points("long_jump", 6_500) == 500
    assert ath.event_points("long_jump", 4_000) == 0
    # Shot: one point per ten millimetres past 8.000 m.
    assert ath.event_points("shot_put", 12_000) == 400
    with pytest.raises(ValidationError, match="event_kind"):
        ath.event_points("marathon", 1)
    with pytest.raises(ValidationError, match="positive"):
        ath.event_points("long_jump", 0)


def test_wind_legality_and_attempts() -> None:
    assert ath.wind_legal("sprint_100", 20)  # exactly 2.0 m/s stands
    assert not ath.wind_legal("sprint_100", 21)
    assert ath.wind_legal("sprint_100", -35)  # a headwind always stands
    assert not ath.wind_legal("long_jump", 25)
    assert ath.wind_legal("middle_800", 90)  # not wind-read
    assert ath.wind_legal("shot_put", 90)
    assert ath.attempts_allowed("sprint_100") == 1
    assert ath.attempts_allowed("long_jump") == 3


def test_false_start_and_better_mark_direction() -> None:
    assert ath.is_false_start(99)
    assert not ath.is_false_start(100)
    assert not ath.is_false_start(180)
    assert ath.better_mark("sprint_100", 1_250, 1_240) == 1_240
    assert ath.better_mark("sprint_100", 1_240, 1_250) == 1_240
    assert ath.better_mark("long_jump", 6_500, 6_400) == 6_500
    assert ath.better_mark("long_jump", 0, 6_400) == 6_400


def test_fees_refunds_and_quote_exact() -> None:
    assert ath.entry_fee_cents("member") == 900
    assert ath.entry_fee_cents("guest") == 1_500
    assert ath.entry_fee_cents("junior") == 500
    start = "2027-01-17T10:00:00Z"
    assert ath.cancellation_refund_cents(900, start, "2027-01-09T10:00:00Z") == 810
    quote = ath.quote_athletics("long_jump", "member", 6_500, 15)
    assert quote["points"] == 500
    assert quote["wind_legal"] == 1
    assert quote["attempts_allowed"] == 3
    assert quote["fee_cents"] == 900


def test_qualifying_lines_by_category() -> None:
    assert ath.qualifying_points("senior") == 800
    assert ath.qualifying_points("under_17") == 500
    assert ath.has_qualified("senior", 800)
    assert not ath.has_qualified("senior", 799)
    assert ath.has_qualified("masters", 450)
    with pytest.raises(ValidationError, match="category must be"):
        ath.qualifying_points("veteran")
