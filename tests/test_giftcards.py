"""Gift cards slice: check digits, denominations, redemption ledger."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import giftcards
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]
CODE = giftcards.make_code("482910")  # digits sum to 24 -> check digit 4


def issue(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "code": CODE,
        "initial_cents": "5000",
        "issued_at": "2027-01-01T10:00:00Z",
        "purchaser_name": "Pat",
        "recipient_name": "Sam",
    }
    args.update(overrides)
    return giftcards.issue(ctx("operator"), args)


def test_check_digit_code() -> None:
    assert CODE == "GC-482910-4"
    assert giftcards.validate_code("gc-482910-4") == CODE
    with pytest.raises(ValidationError, match="bad check digit"):
        giftcards.validate_code("GC-482910-5")
    with pytest.raises(ValidationError, match="must look like"):
        giftcards.validate_code("482910")


def test_issue_sets_balance_and_expiry(ctx_factory: Ctx) -> None:
    card = issue(ctx_factory)
    assert card["balance_cents"] == 5_000
    assert card["expires_at"] == "2028-01-01T10:00:00Z"  # 365 days
    with pytest.raises(ValidationError, match="500-cent steps"):
        issue(ctx_factory, code=giftcards.make_code("111111"), initial_cents="5250")
    with pytest.raises(ValidationError, match="1000-20000"):
        issue(ctx_factory, code=giftcards.make_code("222222"), initial_cents="500")


def test_partial_then_full_redemption(ctx_factory: Ctx) -> None:
    issue(ctx_factory)
    first = giftcards.redeem(
        ctx_factory("operator"),
        {
            "code": CODE,
            "amount_cents": "1750",
            "redeemed_at": "2027-02-01T12:00:00Z",
        },
    )
    assert first["balance_after_cents"] == 3_250
    shown = giftcards.show_card(ctx_factory("operator"), {"code": CODE})
    assert shown["balance_cents"] == 3_250 and shown["status"] == "active"
    assert len(shown["redemptions"]) == 1
    last = giftcards.redeem(
        ctx_factory("operator"),
        {
            "code": CODE,
            "amount_cents": "3250",
            "redeemed_at": "2027-02-02T12:00:00Z",
        },
    )
    assert last["balance_after_cents"] == 0
    shown = giftcards.show_card(ctx_factory("operator"), {"code": CODE})
    assert shown["status"] == "redeemed"
    with pytest.raises(ConflictError, match="is redeemed"):
        giftcards.redeem(
            ctx_factory("operator"),
            {
                "code": CODE,
                "amount_cents": "100",
                "redeemed_at": "2027-02-03T12:00:00Z",
            },
        )


def test_redemption_guards(ctx_factory: Ctx) -> None:
    issue(ctx_factory)
    with pytest.raises(ValidationError, match="exceeds balance"):
        giftcards.redeem(
            ctx_factory("operator"),
            {
                "code": CODE,
                "amount_cents": "5001",
                "redeemed_at": "2027-02-01T12:00:00Z",
            },
        )
    with pytest.raises(ConflictError, match="expired at"):
        giftcards.redeem(
            ctx_factory("operator"),
            {
                "code": CODE,
                "amount_cents": "100",
                "redeemed_at": "2028-01-02T12:00:00Z",
            },
        )
    with pytest.raises(ConflictError, match="does not exist"):
        giftcards.show_card(ctx_factory("operator"), {"code": giftcards.make_code("999999")})


def test_expire_and_liability(ctx_factory: Ctx) -> None:
    issue(ctx_factory)
    issue(
        ctx_factory,
        code=giftcards.make_code("100200"),
        initial_cents="2000",
        issued_at="2026-06-01T10:00:00Z",
    )
    liability = giftcards.liability(ctx_factory("manager"), {})
    assert liability == {
        "active_cards": 2,
        "outstanding_cents": 7_000,
        "issued_cents": 7_000,
        "frozen_cards": 0,
        "frozen_cents": 0,
    }
    expired = giftcards.expire_cards(ctx_factory("manager"), {"at": "2027-07-01T00:00:00Z"})
    assert len(expired) == 1
    assert expired[0]["forfeited_cents"] == 2_000
    assert giftcards.liability(ctx_factory("manager"), {})["outstanding_cents"] == 5_000


def test_codes_are_sensitive() -> None:
    assert not Actor(id=1, name="vic", role="viewer").can("giftcards show")
    assert Actor(id=2, name="ola", role="operator").can("giftcards redeem")
    assert not Actor(id=2, name="ola", role="operator").can("giftcards void")
