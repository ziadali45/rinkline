"""Loyalty: tier-scaled earning, FIFO redemption, lot expiry."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import loyalty
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def member(ctx: Ctx, email: str = "sam@example.com") -> Record:
    return loyalty.join(
        ctx("operator"),
        {"member_name": "Sam Skater", "member_email": email, "joined_at": "2027-01-01T10:00:00Z"},
    )


def earn(ctx: Ctx, account: Record, cents: str, at: str) -> Record:
    return loyalty.earn(
        ctx("operator"),
        {
            "account_id": str(account["id"]),
            "spent_cents": cents,
            "source": "tickets",
            "earned_at": at,
        },
    )


def test_tier_thresholds_and_earn_math() -> None:
    assert loyalty.tier_for(0) == ("bronze", 10_000)
    assert loyalty.tier_for(999)[0] == "bronze"
    assert loyalty.tier_for(1_000)[0] == "silver"
    assert loyalty.tier_for(5_000)[0] == "gold"
    assert loyalty.points_for_spend(12_345, 0) == 123
    assert loyalty.points_for_spend(12_300, 1_000) == 153
    assert loyalty.points_for_spend(12_300, 5_000) == 184
    assert loyalty.points_for_spend(99, 0) == 0


def test_earn_redeem_fifo(ctx_factory: Ctx) -> None:
    account = member(ctx_factory)
    first = earn(ctx_factory, account, "40000", "2027-01-02T10:00:00Z")
    assert first["points_earned"] == 400
    assert first["expires_at"] == "2028-01-02T10:00:00Z"
    second = earn(ctx_factory, account, "40000", "2027-02-02T10:00:00Z")
    assert second["points_balance"] == 800
    redeemed = loyalty.redeem(
        ctx_factory("operator"),
        {
            "account_id": str(account["id"]),
            "points": "500",
            "reward": "free_skate",
            "redeemed_at": "2027-03-01T10:00:00Z",
        },
    )
    assert redeemed["value_cents"] == 500
    assert redeemed["balance_after"] == 300
    lots = ctx_factory("manager").store.list(
        "loyalty_lots", where={"account_id": account["id"]}, order="expires_at"
    )
    assert [(lot["status"], lot["points_remaining"]) for lot in lots] == [
        ("spent", 0),
        ("open", 300),
    ]


def test_redeem_guards(ctx_factory: Ctx) -> None:
    account = member(ctx_factory)
    earn(ctx_factory, account, "40000", "2027-01-02T10:00:00Z")
    with pytest.raises(ValidationError, match="at least 500"):
        loyalty.redeem(
            ctx_factory("operator"),
            {
                "account_id": str(account["id"]),
                "points": "499",
                "reward": "free_skate",
                "redeemed_at": "2027-03-01T10:00:00Z",
            },
        )
    with pytest.raises(ValidationError, match="cannot redeem 401"):
        loyalty.redeem(
            ctx_factory("operator"),
            {
                "account_id": str(account["id"]),
                "points": "401",
                "reward": "free_skate",
                "redeemed_at": "2027-03-01T10:00:00Z",
            },
        )


def test_expiry_and_balance_view(ctx_factory: Ctx) -> None:
    account = member(ctx_factory)
    earn(ctx_factory, account, "60000", "2027-01-02T10:00:00Z")
    earn(ctx_factory, account, "60000", "2027-06-02T10:00:00Z")
    view = loyalty.balance(
        ctx_factory("manager"), {"account_id": str(account["id"]), "at": "2027-12-20T00:00:00Z"}
    )
    assert view["points_balance"] == 1_200
    assert view["tier"] == "silver"
    assert view["expiring_within_30_days"] == 600
    swept = loyalty.expire(ctx_factory("manager"), {"at": "2028-01-03T00:00:00Z"})
    assert swept == {"expired_lots": 1, "expired_points": 600}
    after = loyalty.balance(
        ctx_factory("manager"), {"account_id": str(account["id"]), "at": "2028-01-03T00:00:00Z"}
    )
    assert after["points_balance"] == 600
    assert after["lifetime_points"] == 1_200


def test_summary_drift_zero_and_permissions(ctx_factory: Ctx) -> None:
    account = member(ctx_factory)
    earn(ctx_factory, account, "100000", "2027-01-02T10:00:00Z")
    loyalty.redeem(
        ctx_factory("operator"),
        {
            "account_id": str(account["id"]),
            "points": "500",
            "reward": "guest_pass",
            "redeemed_at": "2027-02-01T10:00:00Z",
        },
    )
    report = loyalty.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["points_issued"] == 1_000
    assert report["points_redeemed"] == 500
    assert report["outstanding_points"] == 500
    assert report["balance_cache_drift"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "loyalty expire")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "loyalty earn")
