"""Cricket domain: legal balls, extras, rates, bowler limits."""

from __future__ import annotations

import pytest

from rinkline import cricket_club as cri
from rinkline.errors import ValidationError


def test_legal_balls_and_delivery_runs() -> None:
    assert cri.is_legal_ball("none") is True
    assert cri.is_legal_ball("bye") is True
    assert cri.is_legal_ball("wide") is False
    assert cri.is_legal_ball("no_ball") is False
    assert cri.delivery_runs(4, "none", 0) == 4
    assert cri.delivery_runs(0, "wide", 2) == 2  # penalty plus one run
    assert cri.delivery_runs(1, "no_ball", 1) == 2
    assert cri.delivery_runs(0, "leg_bye", 3) == 3
    with pytest.raises(ValidationError, match="wide cannot"):
        cri.delivery_runs(1, "wide", 1)
    with pytest.raises(ValidationError, match="one-run penalty"):
        cri.delivery_runs(0, "wide", 0)
    with pytest.raises(ValidationError, match="extras kind"):
        cri.delivery_runs(0, "none", 1)


def test_over_notation_and_rates() -> None:
    assert cri.over_notation(0) == "0.0"
    assert cri.over_notation(26) == "4.2"
    assert cri.over_notation(120) == "20.0"
    assert cri.run_rate_hundredths(150, 120) == 750  # 7.50 an over
    assert cri.run_rate_hundredths(10, 7) == 857  # floored hundredths
    # The required rate rounds up: 61 off 36 balls is 10.17, not 10.16.
    assert cri.required_rate_hundredths(61, 36) == 1_017
    with pytest.raises(ValidationError, match="legal ball"):
        cri.run_rate_hundredths(10, 0)


def test_bowler_limit_points_and_fees() -> None:
    assert cri.bowler_over_limit(20) == 4
    assert cri.bowler_over_limit(50) == 10
    assert cri.bowler_over_limit(5) == 1
    with pytest.raises(ValidationError, match="overs_limit"):
        cri.bowler_over_limit(4)
    assert (cri.league_points("win"), cri.league_points("tie"), cri.league_points("loss")) == (
        2,
        1,
        0,
    )
    with pytest.raises(ValidationError, match="win, tie, or loss"):
        cri.league_points("draw")
    assert cri.match_fee_cents("junior") == 600
    refund = cri.cancellation_refund_cents(1_100, "2027-01-17T11:00:00Z", "2027-01-13T11:00:00Z")
    assert refund == 550  # four days' notice, half
    quote = cri.quote_cricket(20, "member", 151)
    assert quote["bowler_over_limit"] == 4
    assert quote["required_rate_hundredths"] == 755


def test_rates_and_limits_at_other_formats() -> None:
    assert cri.over_notation(6) == "1.0"
    assert cri.over_notation(299) == "49.5"
    assert cri.run_rate_hundredths(0, 60) == 0
    assert cri.run_rate_hundredths(300, 300) == 600
    assert cri.required_rate_hundredths(1, 1) == 600
    assert cri.bowler_over_limit(40) == 8
    assert cri.bowler_over_limit(10) == 2
    assert cri.delivery_runs(6, "no_ball", 1) == 7
    assert cri.delivery_runs(0, "bye", 4) == 4
    assert cri.match_fee_cents("guest") == 1_700


def test_quote_for_fifty_over_chase() -> None:
    quote = cri.quote_cricket(50, "guest", 301)
    assert quote["required_rate_hundredths"] == 602
