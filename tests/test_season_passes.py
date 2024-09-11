"""Season passes: pro-rata pricing, gate scans, freeze credit."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import season_passes
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def product(ctx: Ctx, **overrides: str) -> Record:
    values = {
        "name": "Winter public skate",
        "kind": "public_skate",
        "starts_at": "2027-01-01T00:00:00Z",
        "ends_at": "2027-04-01T00:00:00Z",
        "price_cents": "9000",
        "max_entries": "3",
        "guest_entries": "1",
    }
    values.update(overrides)
    return season_passes.add_product(ctx("manager"), values)


def sell(ctx: Ctx, item: Record, sold_at: str = "2026-12-20T10:00:00Z", **extra: str) -> Record:
    values = {
        "product_id": str(item["id"]),
        "holder_name": "Sam Skater",
        "holder_email": "sam@example.com",
        "sold_at": sold_at,
    }
    values.update(extra)
    return season_passes.sell(ctx("operator"), values)


def scan(ctx: Ctx, entry: Record, at: str, kind: str = "public_skate") -> Record:
    return season_passes.scan(
        ctx("operator"),
        {"pass_id": str(entry["id"]), "scanned_at": at, "gate": "main", "session_kind": kind},
    )


def test_prorated_price_exact_days() -> None:
    # 90-day window, sold 30 days in: exactly two thirds remains.
    assert (
        season_passes.prorated_price_cents(
            9_000, "2027-01-01T00:00:00Z", "2027-04-01T00:00:00Z", "2027-01-31T00:00:00Z"
        )
        == 6_000
    )
    assert (
        season_passes.prorated_price_cents(
            9_000, "2027-01-01T00:00:00Z", "2027-04-01T00:00:00Z", "2026-12-01T00:00:00Z"
        )
        == 9_000
    )
    with pytest.raises(ValidationError, match="window has ended"):
        season_passes.prorated_price_cents(
            9_000, "2027-01-01T00:00:00Z", "2027-04-01T00:00:00Z", "2027-04-01T00:00:00Z"
        )


def test_sell_scan_and_exhaustion(ctx_factory: Ctx) -> None:
    item = product(ctx_factory)
    entry = sell(ctx_factory, item, sold_at="2027-01-31T00:00:00Z")
    assert entry["paid_cents"] == 6_000
    assert entry["expires_at"] == "2027-04-01T00:00:00Z"
    early = scan(ctx_factory, entry, "2026-12-31T12:00:00Z")
    assert (early["result"], early["denial_reason"]) == ("denied", "not_started")
    wrong = scan(ctx_factory, entry, "2027-02-01T12:00:00Z", kind="freestyle")
    assert wrong["denial_reason"] == "wrong_kind"
    for day in ("01", "02", "03"):
        admitted = scan(ctx_factory, entry, f"2027-02-{day}T12:00:00Z")
        assert admitted["result"] == "admitted"
    assert admitted["entries_left_after"] == 0
    exhausted = scan(ctx_factory, entry, "2027-02-04T12:00:00Z")
    assert exhausted["denial_reason"] == "entries_exhausted"


def test_duplicate_live_pass_refused(ctx_factory: Ctx) -> None:
    item = product(ctx_factory)
    sell(ctx_factory, item)
    with pytest.raises(ConflictError, match="already holds a live pass"):
        sell(ctx_factory, item, holder_name="Sam Again")


def test_freeze_credits_capped_days(ctx_factory: Ctx) -> None:
    assert season_passes.frozen_extension_days("2027-01-10T00:00:00Z", "2027-03-01T00:00:00Z") == 30
    item = product(ctx_factory)
    entry = sell(ctx_factory, item)
    season_passes.freeze(
        ctx_factory("manager"), {"id": str(entry["id"]), "at": "2027-01-10T00:00:00Z"}
    )
    denied = scan(ctx_factory, entry, "2027-01-12T12:00:00Z")
    assert denied["denial_reason"] == "frozen"
    back = season_passes.unfreeze(
        ctx_factory("manager"), {"id": str(entry["id"]), "at": "2027-01-20T00:00:00Z"}
    )
    assert back["status"] == "active"
    assert back["expires_at"] == "2027-04-11T00:00:00Z"
    assert back["frozen_days_total"] == 10
    assert back["frozen_at"] is None


def test_expire_summary_and_permissions(ctx_factory: Ctx) -> None:
    item = product(ctx_factory)
    entry = sell(ctx_factory, item)
    scan(ctx_factory, entry, "2027-02-01T12:00:00Z")
    report = season_passes.summary(
        ctx_factory("manager"),
        {"from": "2026-12-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["passes_sold"] == 1
    assert report["revenue_cents"] == 9_000
    assert report["admissions"] == 1
    assert report["unused_entries"] == 2
    expired = season_passes.expire(ctx_factory("manager"), {"at": "2027-04-02T00:00:00Z"})
    assert [row["id"] for row in expired] == [entry["id"]]
    late = scan(ctx_factory, entry, "2027-04-03T12:00:00Z")
    assert late["denial_reason"] == "expired"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "season-passes freeze")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "season-passes sell")
    require_permission(ctx_factory("viewer").actor, "season-passes quote")


def test_quote_and_catalogue(ctx_factory: Ctx) -> None:
    item = product(ctx_factory)
    quoted = season_passes.quote(
        ctx_factory("viewer"), {"product_id": str(item["id"]), "at": "2027-02-15T00:00:00Z"}
    )
    # 45 of 90 days remain at 15 February.
    assert quoted["price_cents"] == 4_500
    assert season_passes.catalogue(ctx_factory("viewer"), {})["max_freeze_days"] == 30
