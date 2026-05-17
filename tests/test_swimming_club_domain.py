"""Swimming domain: seeding lanes, splits, points, qualifying."""

from __future__ import annotations

import pytest

from rinkline import swimming_club as swim
from rinkline.errors import ValidationError


def test_lane_order_fans_out_from_middle() -> None:
    assert swim.lane_order(8) == (4, 5, 3, 6, 2, 7, 1, 8)
    assert swim.lane_order(6) == (3, 4, 2, 5, 1, 6)
    assert swim.lane_order(5) == (3, 4, 2, 5, 1)
    assert swim.lane_order(1) == (1,)
    assert swim.seed_lane(1, 8) == 4
    assert swim.seed_lane(8, 8) == 8
    with pytest.raises(ValidationError, match="seed_rank"):
        swim.seed_lane(9, 8)
    with pytest.raises(ValidationError, match="lanes must be"):
        swim.lane_order(11)


def test_place_points_and_splits() -> None:
    assert [swim.place_points(place) for place in range(1, 10)] == [9, 7, 6, 5, 4, 3, 2, 1, 0]
    assert swim.place_points(20) == 0
    with pytest.raises(ValidationError, match="at least 1"):
        swim.place_points(0)
    assert swim.splits_total_cs((3_010, 3_120)) == 6_130
    assert swim.splits_total_cs((2_950,)) == 2_950
    with pytest.raises(ValidationError, match="at least one split"):
        swim.splits_total_cs(())
    with pytest.raises(ValidationError, match="positive"):
        swim.splits_total_cs((3_000, 0))


def test_qualifying_standards_and_lengths() -> None:
    assert swim.qualifying_cs("freestyle", 100) == 6_200
    assert swim.qualifying_cs("freestyle", 50) == 3_100
    # 200 m: twice the base plus the two-percent fatigue allowance.
    assert swim.qualifying_cs("freestyle", 200) == 12_648
    assert swim.qualifying_cs("breaststroke", 100) == 7_400
    with pytest.raises(ValidationError, match="stroke"):
        swim.qualifying_cs("doggy_paddle", 100)
    assert swim.lengths_for(100, 25) == 4
    assert swim.lengths_for(1_500, 50) == 30
    assert swim.lengths_for(50, 50) == 1
    with pytest.raises(ValidationError, match="25 or 50"):
        swim.lengths_for(100, 33)


def test_fees_refunds_and_quote_exact() -> None:
    assert swim.entry_fee_cents(50, "member") == 450
    assert swim.entry_fee_cents(100, "guest") == 630
    assert swim.entry_fee_cents(200, "member") == 600
    assert swim.entry_fee_cents(1_500, "junior") == 480
    with pytest.raises(ValidationError, match="distance_m"):
        swim.entry_fee_cents(75, "member")
    start = "2027-01-17T09:00:00Z"
    assert swim.cancellation_refund_cents(600, start, "2027-01-11T09:00:00Z") == 480
    assert swim.cancellation_refund_cents(600, start, "2027-01-15T09:00:00Z") == 240
    assert swim.cancellation_refund_cents(600, start, "2027-01-16T21:00:00Z") == 120
    assert swim.cancellation_refund_cents(600, start, "2027-01-17T08:00:00Z") == 0
    quote = swim.quote_swimming("freestyle", 100, "member", 8)
    assert quote["fee_cents"] == 450
    assert quote["qualifying_cs"] == 6_200
    assert quote["fastest_lane"] == 4
