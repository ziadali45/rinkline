"""Insurance payouts and mascot heat limits: the grade-90k gaps.

Payout is claim capped at the limit minus excess floored at zero;
settlements may never pass the payout and reaching it settles the
claim. A mascot appearance is capped at thirty minutes, needs a
fifteen-minute break and a cleaning inside seven days, and its fee
is base plus per-minute plus per-kilometre, exact cents throughout.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import insurance, mascot
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
APR = datetime(2027, 4, 1, tzinfo=UTC)


def _policy(store: Store, number: str = "POL-1") -> Record:
    return store.create(
        "insurance_policies",
        {
            "insurer": "Northgate Mutual",
            "cover": "public_liability",
            "policy_number": number,
            "excess_cents": 25_000,
            "limit_cents": 2_000_000,
            "premium_cents": 180_000,
            "starts_at": "2027-01-01T00:00:00Z",
            "ends_at": "2028-01-01T00:00:00Z",
        },
    )


def test_payout_cap_excess_and_floor() -> None:
    assert insurance.payout_cents(500_000, 25_000, 2_000_000) == 475_000
    assert insurance.payout_cents(9_000_000, 25_000, 2_000_000) == 1_975_000
    assert insurance.payout_cents(25_000, 25_000, 2_000_000) == 0
    assert insurance.payout_cents(10_000, 25_000, 2_000_000) == 0
    assert insurance.quote_payout(100_000, 25_000, 2_000_000)["payout_cents"] == 75_000
    with pytest.raises(ValidationError, match="must pass the excess"):
        insurance.payout_cents(100_000, 50_000, 50_000)
    with pytest.raises(ValidationError, match="must not be negative"):
        insurance.payout_cents(-1, 0, 100_000)


def test_policy_limit_must_pass_excess_and_window_order(store: Store) -> None:
    with pytest.raises(ValidationError, match="must pass the excess"):
        store.create(
            "insurance_policies",
            {
                "insurer": "Cheap Cover Ltd",
                "cover": "property",
                "policy_number": "POL-BAD",
                "excess_cents": 100_000,
                "limit_cents": 100_000,
                "starts_at": "2027-01-01T00:00:00Z",
                "ends_at": "2028-01-01T00:00:00Z",
            },
        )
    with pytest.raises(ValidationError):
        store.create(
            "insurance_policies",
            {
                "insurer": "Backwards Cover Ltd",
                "cover": "property",
                "policy_number": "POL-REV",
                "excess_cents": 0,
                "limit_cents": 100_000,
                "starts_at": "2028-01-01T00:00:00Z",
                "ends_at": "2027-01-01T00:00:00Z",
            },
        )


def test_claim_window_report_lag_and_below_excess(store: Store) -> None:
    policy = _policy(store)
    pid = int(policy["id"])
    small = insurance.report_claim(
        store, pid, "INC-1", "2027-02-01T10:00:00Z", "2027-02-03T10:00:00Z", 20_000
    )
    assert small["payout_cents"] == 0
    assert small["below_excess"] is True
    assert small["report_lag_days"] == 2
    assert small["cover"] == "public_liability"
    with pytest.raises(ConflictError, match="outside policy"):
        insurance.report_claim(
            store, pid, "INC-2", "2026-12-31T10:00:00Z", "2027-01-02T10:00:00Z", 500_000
        )
    with pytest.raises(ConflictError, match="window is 30 days"):
        insurance.report_claim(
            store, pid, "INC-3", "2027-02-01T10:00:00Z", "2027-03-04T10:00:00Z", 500_000
        )
    edge = insurance.report_claim(
        store, pid, "INC-4", "2027-02-01T10:00:00Z", "2027-03-03T10:00:00Z", 500_000
    )
    assert edge["payout_cents"] == 475_000
    with pytest.raises(ValidationError, match="cannot precede"):
        insurance.report_claim(
            store, pid, "INC-5", "2027-02-10T10:00:00Z", "2027-02-09T10:00:00Z", 500_000
        )


def test_lapsed_policy_takes_no_claims(store: Store) -> None:
    policy = _policy(store, "POL-LAPSED")
    pid = int(policy["id"])
    store.transition("insurance_policies", pid, "lapsed")
    with pytest.raises(ConflictError):
        insurance.report_claim(
            store, pid, "INC-9", "2027-02-01T10:00:00Z", "2027-02-02T10:00:00Z", 500_000
        )


def test_settlements_accumulate_and_settle_exactly(store: Store) -> None:
    policy = _policy(store)
    claim = insurance.report_claim(
        store,
        int(policy["id"]),
        "INC-20",
        "2027-02-01T10:00:00Z",
        "2027-02-05T10:00:00Z",
        525_000,
    )
    cid = int(claim["id"])
    assert claim["payout_cents"] == 500_000
    with pytest.raises(ConflictError, match="over the payout"):
        insurance.settle_claim(store, cid, "2027-02-20T09:00:00Z", 500_001)
    first = insurance.settle_claim(store, cid, "2027-02-20T09:00:00Z", 200_000)
    assert first["settled_total_cents"] == 200_000
    assert first["outstanding_cents"] == 300_000
    assert first["claim_status"] == "reported"
    with pytest.raises(ConflictError, match="over the payout"):
        insurance.settle_claim(store, cid, "2027-02-21T09:00:00Z", 300_001)
    last = insurance.settle_claim(store, cid, "2027-02-22T09:00:00Z", 300_000)
    assert last["outstanding_cents"] == 0
    assert last["claim_status"] == "settled"
    with pytest.raises(ConflictError):
        insurance.settle_claim(store, cid, "2027-02-23T09:00:00Z", 1)
    with pytest.raises(ValidationError, match="at least 1"):
        insurance.settle_claim(store, cid, "2027-02-23T09:00:00Z", 0)


def test_policy_position_and_summary(store: Store) -> None:
    policy = _policy(store)
    pid = int(policy["id"])
    claim = insurance.report_claim(
        store, pid, "INC-30", "2027-02-01T10:00:00Z", "2027-02-11T10:00:00Z", 125_000
    )
    insurance.settle_claim(store, int(claim["id"]), "2027-02-15T09:00:00Z", 40_000)
    insurance.report_claim(
        store, pid, "INC-31", "2027-02-02T10:00:00Z", "2027-02-04T10:00:00Z", 10_000
    )
    position = insurance.policy_position(store, pid)
    assert position["claims"] == 2
    assert position["open_claims"] == 2
    assert position["claimed_cents"] == 135_000
    assert position["payout_cents"] == 100_000
    assert position["settled_cents"] == 40_000
    assert position["limit_remaining_cents"] == 1_960_000
    summary = insurance.insurance_summary(store, JAN, APR)
    assert summary["claims"] == 2
    assert summary["below_excess"] == 1
    assert summary["settled_cents"] == 40_000
    assert summary["mean_report_lag_days_tenths"] == 60
    assert summary["policies_active"] == 1


def test_insurance_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "insurance catalogue")
    require_permission(ctx_factory("viewer").actor, "insurance quote")
    for command in ("insurance policies", "insurance report", "insurance settle"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def _mascot(store: Store, name: str = "Blaze") -> Record:
    return store.create(
        "mascots",
        {"name": name, "performer_name": "Pat Performer", "costume_size": "l"},
    )


def test_mascot_fee_arithmetic_and_heat_cap() -> None:
    assert mascot.appearance_fee_cents(30, 0) == 22_500
    assert mascot.appearance_fee_cents(20, 12) == 20_540
    assert mascot.quote_fee(10, 0)["fee_cents"] == 17_500
    with pytest.raises(ValidationError, match="at most 30 minutes"):
        mascot.appearance_fee_cents(31, 0)
    with pytest.raises(ValidationError, match="must be positive"):
        mascot.appearance_fee_cents(0, 0)
    with pytest.raises(ValidationError, match="must not be negative"):
        mascot.appearance_fee_cents(10, -1)


def test_appearance_needs_fresh_cleaning(store: Store) -> None:
    row = _mascot(store)
    mid = int(row["id"])
    with pytest.raises(ConflictError, match="no costume cleaning"):
        mascot.book_appearance(
            store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 0
        )
    cleaning = mascot.record_cleaning(store, mid, "2027-01-20T09:00:00Z", "steam", 4_500)
    assert cleaning["covers_until"] == "2027-01-27T09:00:00Z"
    with pytest.raises(ConflictError, match="limit is 7 days"):
        mascot.book_appearance(
            store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 0
        )
    mascot.record_cleaning(store, mid, "2027-01-30T09:00:00Z", "wash", 3_000)
    booked = mascot.book_appearance(
        store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 5
    )
    assert booked["fee_cents"] == 20_225
    assert booked["minutes"] == 20.0
    assert booked["break_after_minutes"] == 15


def test_mascot_break_and_shift_length(store: Store) -> None:
    row = _mascot(store, "Frosty")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "steam", 4_500)
    mascot.book_appearance(
        store, mid, "Morning skate", "2027-02-01T10:00:00Z", "2027-02-01T10:30:00Z", 0
    )
    with pytest.raises(ConflictError, match="out of costume"):
        mascot.book_appearance(
            store, mid, "Encore", "2027-02-01T10:40:00Z", "2027-02-01T11:00:00Z", 0
        )
    rested = mascot.book_appearance(
        store, mid, "Encore", "2027-02-01T10:45:00Z", "2027-02-01T11:05:00Z", 0
    )
    assert rested["status"] == "booked"
    with pytest.raises(ValidationError, match="at most 30 minutes"):
        mascot.book_appearance(
            store, mid, "Marathon", "2027-02-01T14:00:00Z", "2027-02-01T14:31:00Z", 0
        )


def test_resting_mascot_takes_no_appearances(store: Store) -> None:
    row = _mascot(store, "Puck")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "spot", 1_200)
    store.transition("mascots", mid, "resting")
    with pytest.raises(ConflictError):
        mascot.book_appearance(
            store, mid, "Party", "2027-02-01T12:00:00Z", "2027-02-01T12:15:00Z", 0
        )


def test_mascot_position_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    row = _mascot(store, "Glacier")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "dry_clean", 6_000)
    first = mascot.book_appearance(
        store, mid, "School visit", "2027-02-01T10:00:00Z", "2027-02-01T10:30:00Z", 10
    )
    store.transition("mascot_appearances", int(first["id"]), "completed")
    cancelled = mascot.book_appearance(
        store, mid, "Sponsor photo", "2027-02-02T10:00:00Z", "2027-02-02T10:10:00Z", 0
    )
    store.transition("mascot_appearances", int(cancelled["id"]), "cancelled")
    position = mascot.mascot_position(store, mid, JAN, APR)
    assert position["appearances"] == 1
    assert position["completed"] == 1
    assert position["costume_minutes"] == 30.0
    assert position["fees_cents"] == 22_950
    assert position["travel_km"] == 10
    assert position["cleaning_cost_cents"] == 6_000
    summary = mascot.mascot_summary(store, JAN, APR)
    assert summary["appearances"] == 2
    assert summary["cancelled"] == 1
    assert summary["fees_cents"] == 22_950
    assert summary["mascots_active"] == 1
    require_permission(ctx_factory("viewer").actor, "mascot quote")
    require_permission(ctx_factory("operator").actor, "mascot complete")
    for command in ("mascot mascots", "mascot book", "mascot position"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
