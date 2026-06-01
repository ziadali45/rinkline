"""Gymnastics domain: caps, routine scores, team counting."""

from __future__ import annotations

import pytest

from rinkline import gymnastics_club as gym
from rinkline.errors import ValidationError


def test_difficulty_caps_by_level() -> None:
    assert gym.difficulty_cap_hundredths("novice") == 400
    assert gym.difficulty_cap_hundredths("intermediate") == 550
    assert gym.difficulty_cap_hundredths("advanced") == 650
    with pytest.raises(ValidationError, match="level must be"):
        gym.difficulty_cap_hundredths("elite")


def test_routine_score_exact_hundredths() -> None:
    # 5.40 difficulty, 8.65 execution, 0.30 neutral penalty.
    assert gym.routine_score_hundredths(540, 865, 30) == 1_375
    assert gym.routine_score_hundredths(400, 1_000, 0) == 1_400
    # A penalty can floor a routine at zero, never below it.
    assert gym.routine_score_hundredths(100, 200, 500) == 0
    with pytest.raises(ValidationError, match="whole number of tenths"):
        gym.routine_score_hundredths(400, 900, 15)
    with pytest.raises(ValidationError, match="between 0 and 1000"):
        gym.routine_score_hundredths(400, 1_001, 0)
    with pytest.raises(ValidationError, match="cannot be negative"):
        gym.routine_score_hundredths(-1, 900, 0)


def test_all_around_and_team_counting() -> None:
    assert gym.all_around_hundredths((1_375, 1_200, 1_100, 1_325)) == 5_000
    with pytest.raises(ValidationError, match="needs 4 routines"):
        gym.all_around_hundredths((1_375, 1_200, 1_100))
    # Best three count; the fourth score is cover, not drag.
    assert gym.team_total_hundredths((5_000, 4_800, 4_600, 3_900)) == 14_400
    assert gym.team_total_hundredths((5_000, 4_800)) == 9_800
    assert gym.team_total_hundredths(()) == 0


def test_fees_refunds_and_quote_exact() -> None:
    assert gym.entry_fee_cents("member") == 1_800
    assert gym.entry_fee_cents("guest") == 2_600
    assert gym.entry_fee_cents("junior") == 900
    with pytest.raises(ValidationError, match="member_kind"):
        gym.entry_fee_cents("patron")
    start = "2027-01-17T10:00:00Z"
    assert gym.cancellation_refund_cents(1_800, start, "2027-01-09T10:00:00Z") == 1_620
    assert gym.cancellation_refund_cents(1_800, start, "2027-01-14T10:00:00Z") == 900
    assert gym.cancellation_refund_cents(1_800, start, "2027-01-17T09:00:00Z") == 0
    quote = gym.quote_gymnastics("intermediate", "member", 540, 865, 30)
    assert quote["difficulty_cap_hundredths"] == 550
    assert quote["score_hundredths"] == 1_375
    assert quote["fee_cents"] == 1_800
    with pytest.raises(ValidationError, match="at most 400"):
        gym.quote_gymnastics("novice", "member", 401, 900, 0)


def test_medal_bands_by_level() -> None:
    assert gym.medal_band("intermediate", 5_000) == "gold"
    assert gym.medal_band("intermediate", 4_800) == "gold"
    assert gym.medal_band("intermediate", 4_799) == "silver"
    assert gym.medal_band("novice", 4_000) == "silver"
    assert gym.medal_band("advanced", 4_600) == "bronze"
    assert gym.medal_band("advanced", 4_599) == "none"
    with pytest.raises(ValidationError, match="level must be"):
        gym.medal_band("elite", 5_000)
