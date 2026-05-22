"""Weightlifting domain: classes, coefficients, progression."""

from __future__ import annotations

import pytest

from rinkline import weightlifting_club as wl
from rinkline.errors import ValidationError


def test_weight_class_ceiling_inclusive() -> None:
    assert wl.weight_class(54_900) == "55kg"
    assert wl.weight_class(55_000) == "55kg"  # exactly on the ceiling
    assert wl.weight_class(55_001) == "61kg"  # one gram over moves up
    assert wl.weight_class(73_000) == "73kg"
    assert wl.weight_class(109_000) == "109kg"
    assert wl.weight_class(109_001) == "open"
    assert wl.weight_class(180_000) == "open"
    with pytest.raises(ValidationError, match="positive"):
        wl.weight_class(0)


def test_coefficient_scoring_exact() -> None:
    assert wl.coefficient_bp("55kg") == 14_200
    assert wl.coefficient_bp("96kg") == 10_000
    assert wl.score_points(200, "96kg") == 200
    assert wl.score_points(200, "55kg") == 284
    assert wl.score_points(251, "73kg") == 291  # 251 * 11600 // 10000
    assert wl.score_points(0, "55kg") == 0  # a bomb-out scores zero
    with pytest.raises(ValidationError, match="class must be"):
        wl.coefficient_bp("superheavy")


def test_loaded_bar_and_progression_rule() -> None:
    # Men's bar 20 kg plus the 2.5 kg collar pair plus plates.
    assert wl.loaded_tenths_kg("mens", 800) == 1_025
    assert wl.loaded_tenths_kg("womens", 0) == 175
    assert wl.loaded_tenths_kg("training", 200) == 325
    with pytest.raises(ValidationError, match="bar_kind"):
        wl.loaded_tenths_kg("ez_curl", 0)
    # After a good lift the bar rises at least a kilo.
    assert wl.next_declared_kg(100, True, 101) == 101
    with pytest.raises(ValidationError, match="at least 101"):
        wl.next_declared_kg(100, True, 100)
    # After a miss the weight may repeat but never drop.
    assert wl.next_declared_kg(100, False, 100) == 100
    assert wl.next_declared_kg(100, False, 105) == 105
    with pytest.raises(ValidationError, match="at least 100"):
        wl.next_declared_kg(100, False, 99)


def test_fees_refunds_and_quote_exact() -> None:
    assert wl.entry_fee_cents("member") == 1_500
    assert wl.entry_fee_cents("guest") == 2_200
    assert wl.entry_fee_cents("junior") == 800
    with pytest.raises(ValidationError, match="member_kind"):
        wl.entry_fee_cents("patron")
    start = "2027-01-17T10:00:00Z"
    assert wl.cancellation_refund_cents(1_500, start, "2027-01-09T10:00:00Z") == 1_350
    assert wl.cancellation_refund_cents(1_500, start, "2027-01-13T10:00:00Z") == 750
    assert wl.cancellation_refund_cents(1_500, start, "2027-01-16T10:00:00Z") == 375
    assert wl.cancellation_refund_cents(1_500, start, "2027-01-17T09:00:00Z") == 0
    quote = wl.quote_weightlifting(72_400, "member", 251)
    assert quote["weight_class"] == "73kg"
    assert quote["score_points"] == 291
    assert quote["fee_cents"] == 1_500
