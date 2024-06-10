"""Pro shop: margin floor, stock atomicity, warranties, cost hiding."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import proshop
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_item(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "sku": "SKT-42",
        "name": "Tour skate",
        "category": "skates",
        "size_label": "42",
        "price_cents": "20000",
        "cost_cents": "12000",
        "stock": "3",
        "reorder_level": "1",
        "warranty_months": "12",
    }
    args.update(overrides)
    return proshop.add_item(ctx("manager"), args)


def sell(ctx: Ctx, item_id: object, quantity: str = "1") -> Record:
    return proshop.sell(
        ctx("operator"),
        {
            "item_id": str(item_id),
            "customer_name": "Sam Skater",
            "quantity": quantity,
            "sold_at": "2027-01-31T10:00:00Z",
        },
    )


def test_add_months_clamps_at_month_end() -> None:
    assert proshop.warranty_until("2027-01-31T10:00:00Z", 1) == "2027-02-28T10:00:00Z"
    assert proshop.warranty_until("2027-01-31T10:00:00Z", 12) == "2028-01-31T10:00:00Z"
    assert proshop.warranty_until("2027-01-31T10:00:00Z", 0) is None


def test_margin_floor_and_sized_goods_need_size(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="must exceed cost"):
        add_item(ctx_factory, price_cents="12000")
    with pytest.raises(ValidationError, match="need a size_label"):
        add_item(ctx_factory, size_label="")
    item = add_item(ctx_factory)
    assert item["status"] == "active"
    with pytest.raises(ConflictError, match="already exists"):
        add_item(ctx_factory)


def test_sale_decrements_stock_and_stamps_warranty(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    sale = sell(ctx_factory, item["id"], "2")
    assert sale["total_cents"] == 40_000
    assert sale["warranty_until"] == "2028-01-31T10:00:00Z"
    assert sale["stock_after"] == 1
    with pytest.raises(ConflictError, match="only 1 x"):
        sell(ctx_factory, item["id"], "2")
    check = proshop.warranty_check(
        ctx_factory("operator"), {"id": str(sale["id"]), "at": "2027-06-01T10:00:00Z"}
    )
    assert check["in_warranty"] is True
    assert check["days_left"] == 244
    late = proshop.warranty_check(
        ctx_factory("operator"), {"id": str(sale["id"]), "at": "2028-02-01T10:00:00Z"}
    )
    assert late["in_warranty"] is False


def test_cost_hidden_below_manager(ctx_factory: Ctx) -> None:
    add_item(ctx_factory)
    viewer_rows = proshop.list_items(ctx_factory("viewer"), {})
    assert "cost_cents" not in viewer_rows[0]
    manager_rows = proshop.list_items(ctx_factory("manager"), {})
    assert manager_rows[0]["cost_cents"] == 12_000
    assert manager_rows[0]["margin_basis_points"] == 4_000


def test_restock_blends_cost_and_refuses_loss(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    sell(ctx_factory, item["id"], "2")
    restocked = proshop.restock_item(
        ctx_factory("operator"),
        {"id": str(item["id"]), "quantity": "2", "unit_cost_cents": "15000"},
    )
    assert restocked["stock"] == 3
    assert restocked["cost_cents"] == 14_000  # (1*12000 + 2*15000) / 3
    with pytest.raises(ValidationError, match="reprice first"):
        proshop.restock_item(
            ctx_factory("operator"),
            {"id": str(item["id"]), "quantity": "10", "unit_cost_cents": "30000"},
        )


def test_refund_restocks_only_while_active(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    first = sell(ctx_factory, item["id"])
    refunded = proshop.refund_sale(
        ctx_factory("manager"), {"id": str(first["id"]), "at": "2027-02-05T10:00:00Z"}
    )
    assert refunded["refund_cents"] == 20_000
    assert refunded["restocked"] is True
    second = sell(ctx_factory, item["id"])
    proshop.retire_item(ctx_factory("manager"), {"id": str(item["id"])})
    refunded = proshop.refund_sale(
        ctx_factory("manager"), {"id": str(second["id"]), "at": "2027-02-06T10:00:00Z"}
    )
    assert refunded["restocked"] is False
    with pytest.raises(ConflictError, match="not sellable"):
        sell(ctx_factory, item["id"])


def test_low_stock_summary_and_permissions(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    sell(ctx_factory, item["id"], "2")
    low = proshop.low_stock(ctx_factory("operator"), {})
    assert [row["sku"] for row in low] == ["SKT-42"]
    assert low[0]["shortfall"] == 0
    summary = proshop.sales_summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["revenue_cents"] == 40_000
    assert summary["by_category"]["skates"]["units"] == 2
    assert summary["stock_at_cost_cents"] == 12_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "proshop summary")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "proshop add")
