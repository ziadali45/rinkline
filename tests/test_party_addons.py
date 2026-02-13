"""Party add-ons: refunds, fulfilment, and totals.

Split from the grouped members suite so each slice reads in
its own file; assertions are unchanged.
"""

from collections.abc import Callable

import pytest

from rinkline import (
    party_addons,
)
from rinkline.commands import Context
from rinkline.errors import ConflictError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _booking(store: Store, sheet: Record) -> Record:
    return store.create(
        "party_bookings",
        {
            "host_name": "Host Hannah",
            "contact_email": "hannah@example.com",
            "sheet_id": sheet["id"],
            "starts_at": "2027-02-20T14:00:00Z",
            "ends_at": "2027-02-20T16:00:00Z",
            "guests": 12,
            "package": "basic",
        },
    )


def test_party_addon_cancel_refund_fulfil_and_totals(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    booking = _booking(store, sheet)
    bid = str(booking["id"])
    ctx = ctx_factory("operator")
    cake = party_addons.order_addon(
        ctx,
        {"booking_id": bid, "kind": "cake", "quantity": "2", "ordered_at": "2027-02-10T14:00:00Z"},
    )
    aids = party_addons.order_addon(
        ctx,
        {
            "booking_id": bid,
            "kind": "skate_aid",
            "quantity": "12",
            "ordered_at": "2027-02-10T14:00:00Z",
        },
    )
    arch = party_addons.order_addon(
        ctx,
        {
            "booking_id": bid,
            "kind": "balloon_arch",
            "quantity": "1",
            "ordered_at": "2027-02-10T14:00:00Z",
        },
    )
    # Cancelling exactly at the lead-time boundary refunds in full.
    cancelled = party_addons.cancel_addon(
        ctx, {"id": str(cake["id"]), "cancelled_at": "2027-02-17T14:00:00Z"}
    )
    assert cancelled["refund_cents"] == 9000
    assert cancelled["forfeited_cents"] == 0
    # Inside the one-day lead time the supplier keeps the money.
    late = party_addons.cancel_addon(
        ctx, {"id": str(aids["id"]), "cancelled_at": "2027-02-19T15:00:00Z"}
    )
    assert late["refund_cents"] == 0
    assert late["forfeited_cents"] == 6000
    with pytest.raises(ConflictError, match="not due yet"):
        party_addons.fulfil_addon(ctx, {"id": str(arch["id"]), "at": "2027-02-20T13:00:00Z"})
    fulfilled = party_addons.fulfil_addon(
        ctx, {"id": str(arch["id"]), "at": "2027-02-20T14:00:00Z"}
    )
    assert fulfilled["status"] == "fulfilled"
    manager = ctx_factory("manager")
    total = party_addons.addon_total(manager, {"booking_id": bid})
    assert total["package_price_cents"] == 18_000
    assert total["addons_cents"] == 3800  # cancelled add-ons drop out
    assert total["grand_total_cents"] == 21_800
    summary = party_addons.addon_summary(
        manager, {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["orders"] == 3
    assert summary["by_status"] == {"cancelled": 2, "fulfilled": 1}
    assert summary["by_kind"] == {"balloon_arch": {"orders": 1, "units": 1, "total_cents": 3800}}
    assert summary["sales_cents"] == 3800
