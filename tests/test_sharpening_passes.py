"""Sharpening passes: bundles, redemption ledger, refunds, expiry."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import sharpening_passes
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def buy(ctx: Ctx, uses: str = "10", purchased_at: str = "2027-01-05T09:00:00Z") -> Record:
    return sharpening_passes.buy_pass(
        ctx("operator"),
        {"customer_name": "Sam Skater", "uses_total": uses, "purchased_at": purchased_at},
    )


def test_bundle_terms_exact(ctx_factory: Ctx) -> None:
    assert sharpening_passes.pass_terms(5) == (5_000, 1_000, 180)
    assert sharpening_passes.pass_terms(10) == (9_000, 900, 365)
    assert sharpening_passes.pass_terms(20) == (16_000, 800, 365)
    quote = sharpening_passes.pass_quote(ctx_factory("viewer"), {"uses_total": "20"})
    assert quote["saving_vs_single_cents"] == 8_000
    with pytest.raises(ValidationError, match="passes come in 5, 10, 20"):
        sharpening_passes.pass_terms(7)


def test_buy_computes_price_uses_and_expiry(ctx_factory: Ctx) -> None:
    pass_row = buy(ctx_factory)
    assert pass_row["price_cents"] == 9_000
    assert pass_row["uses_left"] == 10
    assert pass_row["expires_at"] == "2028-01-05T09:00:00Z"
    short = buy(ctx_factory, uses="5")
    assert short["expires_at"] == "2027-07-04T09:00:00Z"


def test_redeem_decrements_and_ledgers(ctx_factory: Ctx, store: Store) -> None:
    pass_row = buy(ctx_factory, uses="5")
    entry = sharpening_passes.redeem_pass(
        ctx_factory("operator"),
        {"id": str(pass_row["id"]), "redeemed_at": "2027-02-01T09:00:00Z"},
    )
    assert entry["uses_left_after"] == 4
    assert store.get("sharpening_passes", int(pass_row["id"]))["uses_left"] == 4
    for day in ("02", "03", "04", "05"):
        entry = sharpening_passes.redeem_pass(
            ctx_factory("operator"),
            {"id": str(pass_row["id"]), "redeemed_at": f"2027-02-{day}T09:00:00Z"},
        )
    assert entry["uses_left_after"] == 0
    assert store.get("sharpening_passes", int(pass_row["id"]))["status"] == "exhausted"
    with pytest.raises(ConflictError, match="is exhausted"):
        sharpening_passes.redeem_pass(
            ctx_factory("operator"),
            {"id": str(pass_row["id"]), "redeemed_at": "2027-02-06T09:00:00Z"},
        )


def test_redeem_after_expiry_refused_and_swept(ctx_factory: Ctx) -> None:
    pass_row = buy(ctx_factory, uses="5")
    with pytest.raises(ConflictError, match="expired at"):
        sharpening_passes.redeem_pass(
            ctx_factory("operator"),
            {"id": str(pass_row["id"]), "redeemed_at": "2027-08-01T09:00:00Z"},
        )
    swept = sharpening_passes.expire_passes(ctx_factory("manager"), {"at": "2027-08-01T09:00:00Z"})
    assert swept["expired_ids"] == [pass_row["id"]]
    assert swept["forfeited_uses"] == 5


def test_refund_pays_unused_uses_at_bundle_rate(ctx_factory: Ctx) -> None:
    pass_row = buy(ctx_factory, uses="20")
    for day in ("06", "07", "08"):
        sharpening_passes.redeem_pass(
            ctx_factory("operator"),
            {"id": str(pass_row["id"]), "redeemed_at": f"2027-01-{day}T09:00:00Z"},
        )
    refunded = sharpening_passes.refund_pass(
        ctx_factory("manager"), {"id": str(pass_row["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    assert refunded["uses_refunded"] == 17
    assert refunded["refund_cents"] == 13_600
    assert refunded["status"] == "refunded"


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    pass_row = buy(ctx_factory)
    sharpening_passes.redeem_pass(
        ctx_factory("operator"),
        {"id": str(pass_row["id"]), "redeemed_at": "2027-01-20T09:00:00Z"},
    )
    summary = sharpening_passes.pass_summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["passes_sold"] == 1
    assert summary["sales_cents"] == 9_000
    assert summary["uses_sold"] == 10
    assert summary["redemptions"] == 1
    assert summary["uses_outstanding"] == 9
    assert not Actor(id=1, name="vic", role="viewer").can("sharpening pass-list")
    assert Actor(id=2, name="mia", role="manager").can("sharpening pass-refund")
