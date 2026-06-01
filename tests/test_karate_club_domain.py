"""Karate domain: technique values, senshu, kata trimming, grades."""

from __future__ import annotations

import pytest

from rinkline import karate_club as kar
from rinkline.errors import ValidationError


def test_technique_values_and_winning_lead() -> None:
    assert kar.technique_points("yuko") == 1
    assert kar.technique_points("waza_ari") == 2
    assert kar.technique_points("ippon") == 3
    with pytest.raises(ValidationError, match="kind must be"):
        kar.technique_points("sweep")
    assert kar.lead_decides(8, 0)
    assert kar.lead_decides(9, 1)
    assert not kar.lead_decides(7, 0)
    assert not kar.lead_decides(8, 1)


def test_senshu_only_decides_a_level_bout() -> None:
    assert kar.bout_winner(5, 3, "ao") == "aka"
    assert kar.bout_winner(3, 5, "aka") == "ao"
    assert kar.bout_winner(4, 4, "aka") == "aka"
    assert kar.bout_winner(4, 4, "ao") == "ao"
    assert kar.bout_winner(0, 0, "") == "draw"
    with pytest.raises(ValidationError, match="senshu"):
        kar.bout_winner(1, 1, "referee")


def test_kata_trimming_and_weighting_exact() -> None:
    # Technical: drop 900 and 700, keep 800+820+780 = 2400.
    assert kar.trimmed_sum_hundredths("900,800,820,780,700") == 2_400
    # Athletic: drop 850 and 750, keep 800+810+790 = 2400.
    assert kar.trimmed_sum_hundredths("850,800,810,790,750") == 2_400
    # Weighted seven to three: (2400*7 + 2400*3) // 10 = 2400.
    assert kar.kata_total_hundredths("900,800,820,780,700", "850,800,810,790,750") == 2_400
    # (2100*7 + 2400*3) // 10 = 2190 exactly.
    assert kar.kata_total_hundredths("800,700,720,680,600", "850,800,810,790,750") == 2_190
    with pytest.raises(ValidationError, match="5 judge scores"):
        kar.trimmed_sum_hundredths("800,810,790,750")
    with pytest.raises(ValidationError, match="between 500 and 1000"):
        kar.trimmed_sum_hundredths("800,810,790,750,499")
    with pytest.raises(ValidationError, match="whole number"):
        kar.trimmed_sum_hundredths("800,810,790,750,high")


def test_grade_ladder_and_fees() -> None:
    assert kar.next_grade("white") == "yellow"
    assert kar.next_grade("brown") == "black_1"
    with pytest.raises(ValidationError, match="top of the ladder"):
        kar.next_grade("black_3")
    assert kar.grading_fee_cents("yellow") == 1_500
    assert kar.grading_fee_cents("black_1") == 4_000
    assert kar.entry_fee_cents("member") == 1_100
    quote = kar.quote_karate("member", "brown", "900,800,820,780,700", "850,800,810,790,750")
    assert quote["kata_total_hundredths"] == 2_400
    assert quote["next_grade"] == "black_1"
    assert quote["grading_fee_cents"] == 4_000
    assert quote["fee_cents"] == 1_100


def test_grading_waits_and_kata_bands() -> None:
    assert kar.grading_wait_months("white") == 3
    assert kar.grading_wait_months("brown") == 12
    assert kar.grading_wait_months("black_2") == 36
    with pytest.raises(ValidationError, match="top of the ladder"):
        kar.grading_wait_months("black_3")
    assert kar.kata_band(2_400) == "gold"
    assert kar.kata_band(2_399) == "silver"
    assert kar.kata_band(2_000) == "bronze"
    assert kar.kata_band(1_999) == "none"
