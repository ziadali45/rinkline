"""Referrals: first-claim wins, qualification, reward breakage."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import referrals
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def code(ctx: Ctx, **overrides: str) -> Record:
    values = {
        "owner_name": "Sam Skater",
        "owner_email": "sam@example.com",
        "code": "sam-2027",
        "issued_at": "2027-01-01T10:00:00Z",
    }
    values.update(overrides)
    return referrals.create_code(ctx("operator"), values)


def register(ctx: Ctx, email: str = "new@example.com", code_text: str = "SAM-2027") -> Record:
    return referrals.register(
        ctx("operator"),
        {
            "code": code_text,
            "referred_name": "New Skater",
            "referred_email": email,
            "signed_up_at": "2027-01-10T10:00:00Z",
        },
    )


def test_code_shape() -> None:
    assert referrals.normalise_code(" sam-2027 ") == "SAM-2027"
    with pytest.raises(ValidationError, match="ABC-1234"):
        referrals.normalise_code("SAM2027")
    assert referrals.reward_expiry("2027-01-01T00:00:00Z") == "2027-06-30T00:00:00Z"


def test_self_and_duplicate_claims_refused(ctx_factory: Ctx) -> None:
    code(ctx_factory)
    with pytest.raises(ValidationError, match="refer themselves"):
        register(ctx_factory, email="SAM@example.com")
    register(ctx_factory)
    code(
        ctx_factory,
        owner_name="Pat Player",
        owner_email="pat@example.com",
        code="PAT-2027",
    )
    with pytest.raises(ConflictError, match="already referred"):
        register(ctx_factory, code_text="PAT-2027")


def test_qualify_issues_both_rewards(ctx_factory: Ctx) -> None:
    code(ctx_factory)
    entry = register(ctx_factory)
    with pytest.raises(ValidationError, match="at least 2500"):
        referrals.qualify(
            ctx_factory("manager"),
            {
                "id": str(entry["id"]),
                "qualified_at": "2027-01-12T10:00:00Z",
                "first_spend_cents": "2499",
            },
        )
    done = referrals.qualify(
        ctx_factory("manager"),
        {
            "id": str(entry["id"]),
            "qualified_at": "2027-01-12T10:00:00Z",
            "first_spend_cents": "3000",
        },
    )
    assert done["rewards_issued"] == 2
    assert done["reward_cents_each"] == 1_000
    rewards = ctx_factory("manager").store.list("referral_rewards", order="id")
    assert {row["beneficiary_email"] for row in rewards} == {"sam@example.com", "new@example.com"}
    redeemed = referrals.redeem_reward(
        ctx_factory("manager"), {"id": str(rewards[0]["id"]), "redeemed_at": "2027-02-01T10:00:00Z"}
    )
    assert redeemed["status"] == "redeemed"


def test_reward_expiry_breakage(ctx_factory: Ctx) -> None:
    code(ctx_factory)
    entry = register(ctx_factory)
    referrals.qualify(
        ctx_factory("manager"),
        {
            "id": str(entry["id"]),
            "qualified_at": "2027-01-12T10:00:00Z",
            "first_spend_cents": "3000",
        },
    )
    swept = referrals.expire_rewards(ctx_factory("manager"), {"at": "2027-08-01T00:00:00Z"})
    assert swept == {"expired_rewards": 2, "breakage_cents": 2_000}
    report = referrals.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert report["qualified"] == 1
    assert report["breakage_cents"] == 2_000
    assert report["rewards_outstanding_cents"] == 0


def test_permissions(ctx_factory: Ctx) -> None:
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "referrals qualify")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "referrals register")
    require_permission(ctx_factory("viewer").actor, "referrals catalogue")
