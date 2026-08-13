"""Shared helpers with one home: notice refunds, identifier rules.

Split verbatim from ``test_sql_pushdown``: both notice-refund
call shapes resolve to the one implementation in ``units``, and
the identifier pattern lives in exactly one place, so a slice
cannot drift its own copy of either rule.
"""

from __future__ import annotations

import pytest

from rinkline.errors import ValidationError
from rinkline.store import Store
from rinkline.units import notice_refund_cents


def test_notice_refund_both_call_shapes_one_home() -> None:
    start, cancel = "2027-02-10T18:00:00Z", "2027-01-20T18:00:00Z"
    # Day shape: full at 14+ days, half (rounded down) at 7-13, else 0.
    assert (
        notice_refund_cents(10_001, start, cancel, full_notice_days=14, half_notice_days=7)
        == 10_001
    )
    assert (
        notice_refund_cents(
            10_001, start, "2027-02-01T18:00:00Z", full_notice_days=14, half_notice_days=7
        )
        == 5_000
    )
    assert (
        notice_refund_cents(
            10_001, start, "2027-02-08T18:00:00Z", full_notice_days=14, half_notice_days=7
        )
        == 0
    )
    # Ladder shape: identical money at the equivalent tiers.
    tiers = ((14 * 24, 10_000), (7 * 24, 5_000))
    assert notice_refund_cents(10_001, start, cancel, tiers) == 10_001
    assert notice_refund_cents(10_001, start, "2027-02-01T18:00:00Z", tiers) == 5_000
    assert notice_refund_cents(10_001, start, "2027-02-08T18:00:00Z", tiers) == 0
    with pytest.raises(ValidationError, match="paid_cents"):
        notice_refund_cents(-1, start, cancel, full_notice_days=14, half_notice_days=7)
    with pytest.raises(ValidationError, match="fee_cents"):
        notice_refund_cents(-1, start, cancel, tiers)
    with pytest.raises(ValidationError, match="half < full"):
        notice_refund_cents(100, start, cancel, full_notice_days=7, half_notice_days=7)
    with pytest.raises(ValidationError, match="not both"):
        notice_refund_cents(100, start, cancel, tiers, full_notice_days=14, half_notice_days=7)
    with pytest.raises(ValidationError, match="needs tiers"):
        notice_refund_cents(100, start, cancel)


def test_identifier_regex_one_home() -> None:
    from rinkline import db, migrations_sql, store_spec

    assert db.__dict__["IDENTIFIER_RE"] is store_spec.IDENTIFIER_RE
    assert migrations_sql.__dict__["IDENTIFIER_RE"] is store_spec.IDENTIFIER_RE
    assert db.quote_identifier("group_bookings") == '"group_bookings"'
    with pytest.raises(Exception, match="unsafe SQL identifier"):
        db.quote_identifier("x; DROP TABLE y")


def test_csv_and_text_candidate_predicates_refuse_bad_shapes(store: Store) -> None:
    with pytest.raises(ValidationError, match="cannot match"):
        store.list_csv_contains("access_credentials", "zones", "rink,side")
    with pytest.raises(ValidationError, match="cannot match"):
        store.list_csv_contains("access_credentials", "nope", "rink_side")
    with pytest.raises(ValidationError, match="cannot text-search"):
        store.list_text_contains_any("lost_items", ("nope",), ("glove",))
    with pytest.raises(ValidationError, match="cannot text-search"):
        store.list_text_contains_any("lost_items", ("description",), ())
    assert store.list_csv_contains("access_credentials", "zones", "rink_side") == []
    assert store.list_text_contains_any("lost_items", ("description",), ("glove",)) == []
