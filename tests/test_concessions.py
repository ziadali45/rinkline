"""Concessions slice: stock integrity, expiry, margin, write-offs."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import concessions
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def add_item(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "sku": "HOT-TEA",
        "name": "Hot tea",
        "category": "drink",
        "price_cents": "300",
        "cost_cents": "120",
        "stock": "20",
        "reorder_level": "5",
    }
    args.update(overrides)
    return concessions.add_item(ctx("manager"), args)


def sell(ctx: Ctx, item: Record, quantity: str, sold_at: str = "2027-01-05T12:00:00Z") -> Record:
    return concessions.sell(
        ctx("operator"),
        {
            "item_id": str(item["id"]),
            "quantity": quantity,
            "sold_at": sold_at,
        },
    )


def test_sale_freezes_price_and_decrements_stock(ctx_factory: Ctx, store: Store) -> None:
    item = add_item(ctx_factory)
    sale = sell(ctx_factory, item, "3")
    assert sale["unit_price_cents"] == 300
    assert sale["total_cents"] == 900
    assert store.get("concession_items", int(item["id"]))["stock"] == 17


def test_overselling_refused_whole(ctx_factory: Ctx, store: Store) -> None:
    item = add_item(ctx_factory, stock="2")
    with pytest.raises(ConflictError, match="cannot sell 3"):
        sell(ctx_factory, item, "3")
    assert store.get("concession_items", int(item["id"]))["stock"] == 2
    assert store.count("concession_sales") == 0


def test_expired_stock_cannot_sell(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory, expires_at="2027-01-04T00:00:00Z")
    with pytest.raises(ConflictError, match="expired at"):
        sell(ctx_factory, item, "1", sold_at="2027-01-05T12:00:00Z")
    sale = sell(ctx_factory, item, "1", sold_at="2027-01-03T12:00:00Z")
    assert sale["total_cents"] == 300


def test_margin_basis_points_and_below_cost_flag(ctx_factory: Ctx) -> None:
    assert concessions.margin_basis_points(300, 120) == 6_000
    assert concessions.margin_basis_points(300, 330) == -1_000
    add_item(ctx_factory)
    add_item(ctx_factory, sku="LOSS-BAR", price_cents="100", cost_cents="150")
    rows = {row["sku"]: row for row in concessions.list_items(ctx_factory("viewer"), {})}
    assert rows["HOT-TEA"]["below_cost"] is False
    assert rows["HOT-TEA"]["stock_value_cents"] == 2_400
    assert rows["LOSS-BAR"]["below_cost"] is True


def test_low_stock_and_restock(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory, stock="5", reorder_level="5")
    add_item(ctx_factory, sku="FULL-SHELF", stock="50", reorder_level="5")
    low = concessions.low_stock(ctx_factory("operator"), {})
    assert [row["sku"] for row in low] == ["HOT-TEA"]
    assert low[0]["shortfall"] == 1
    restocked = concessions.restock(
        ctx_factory("operator"), {"id": str(item["id"]), "quantity": "15"}
    )
    assert restocked["stock"] == 20
    assert concessions.low_stock(ctx_factory("operator"), {}) == []
    with pytest.raises(ValidationError, match="at least 1"):
        concessions.restock(ctx_factory("operator"), {"id": str(item["id"]), "quantity": "0"})


def test_write_off_expired_values_shrinkage(ctx_factory: Ctx) -> None:
    add_item(ctx_factory, stock="4", expires_at="2027-01-04T00:00:00Z")
    add_item(ctx_factory, sku="FRESH", expires_at="2027-02-01T00:00:00Z")
    written = concessions.write_off_expired(ctx_factory("manager"), {"at": "2027-01-05T00:00:00Z"})
    assert len(written) == 1
    assert written[0]["sku"] == "HOT-TEA"
    assert written[0]["stock"] == 0
    assert written[0]["written_off_units"] == 4
    assert written[0]["written_off_value_cents"] == 480
    assert written[0]["status"] == "written_off"
