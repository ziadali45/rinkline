"""Judo domain: classes, holds, decided contests, golden score."""

from __future__ import annotations

import pytest

from rinkline import judo_club as judo
from rinkline.errors import ValidationError


def test_weight_class_and_osaekomi_bands() -> None:
    assert judo.weight_class(73_000) == "73kg"
    assert judo.weight_class(73_001) == "81kg"
    assert judo.weight_class(100_000) == "100kg"
    assert judo.weight_class(100_001) == "open"
    assert judo.osaekomi_score(9) == "none"
    assert judo.osaekomi_score(10) == "waza_ari"
    assert judo.osaekomi_score(19) == "waza_ari"
    assert judo.osaekomi_score(20) == "ippon"
    assert judo.osaekomi_score(45) == "ippon"
    with pytest.raises(ValidationError, match="cannot be negative"):
        judo.osaekomi_score(-1)


def test_contest_decided_rules() -> None:
    # Board order: ippon, waza-ari, shido for one, then for two.
    assert judo.contest_decided(1, 0, 0, 0, 0, 0) == 1
    assert judo.contest_decided(0, 2, 0, 0, 1, 0) == 1  # awasete ippon
    assert judo.contest_decided(0, 1, 0, 0, 0, 0) == 0  # lead, still fighting
    assert judo.contest_decided(0, 0, 0, 0, 0, 0) == 0
    assert judo.contest_decided(0, 0, 2, 0, 0, 0) == 0
    # Three shido loses at once, even holding a waza-ari lead.
    assert judo.contest_decided(0, 1, 3, 0, 0, 0) == 2
    assert judo.contest_decided(0, 0, 0, 0, 1, 3) == 1
    assert judo.score_value("ippon") == 100
    assert judo.score_value("waza_ari") == 10
    assert judo.score_value("shido") == 0


def test_golden_score_winner() -> None:
    assert judo.golden_score_winner(1, 0, 0, 0) == 1
    assert judo.golden_score_winner(0, 1, 2, 0) == 2
    assert judo.golden_score_winner(0, 0, 1, 0) == 2  # first penalty loses
    assert judo.golden_score_winner(0, 0, 0, 1) == 1
    assert judo.golden_score_winner(0, 0, 0, 0) == 0  # still level
    assert judo.golden_score_winner(1, 1, 0, 1) == 1


def test_fees_refunds_and_quote_exact() -> None:
    assert judo.contest_fee_cents("member") == 900
    assert judo.contest_fee_cents("guest") == 1_350
    assert judo.contest_fee_cents("junior") == 450
    with pytest.raises(ValidationError, match="member_kind"):
        judo.contest_fee_cents("patron")
    start = "2027-01-17T14:00:00Z"
    assert judo.cancellation_refund_cents(900, start, "2027-01-14T14:00:00Z") == 720
    assert judo.cancellation_refund_cents(900, start, "2027-01-16T14:00:00Z") == 360
    assert judo.cancellation_refund_cents(900, start, "2027-01-17T08:00:00Z") == 180
    assert judo.cancellation_refund_cents(900, start, "2027-01-17T13:00:00Z") == 0
    quote = judo.quote_judo(72_400, "member", 12)
    assert quote["weight_class"] == "73kg"
    assert quote["hold_score"] == "waza_ari"
    assert quote["fee_cents"] == 900
