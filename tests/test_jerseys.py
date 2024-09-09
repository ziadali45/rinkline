"""Jerseys: number uniqueness, deposit settlement, laundry counts."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import jerseys
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def garment(ctx: Ctx, number: str = "9", **overrides: str) -> Record:
    values = {
        "team_name": "Northgate U14",
        "garment": "home_jersey",
        "size": "youth_l",
        "number": number,
    }
    values.update(overrides)
    return jerseys.add_item(ctx("manager"), values)


def issue(ctx: Ctx, item: Record) -> Record:
    return jerseys.issue(
        ctx("operator"),
        {
            "item_id": str(item["id"]),
            "player_name": "Sam Skater",
            "issued_at": "2027-01-05T18:00:00Z",
            "due_at": "2027-01-12T18:00:00Z",
        },
    )


def test_settlement_math() -> None:
    on_time = jerseys.settlement_cents(
        5_000, "2027-01-12T18:00:00Z", "2027-01-12T10:00:00Z", "good"
    )
    assert on_time["refund_cents"] == 5_000
    late_torn = jerseys.settlement_cents(
        5_000, "2027-01-12T18:00:00Z", "2027-01-15T18:00:00Z", "torn"
    )
    assert late_torn["late_days"] == 3
    assert late_torn["charged_cents"] == 3_100
    assert late_torn["refund_cents"] == 1_900
    lost = jerseys.settlement_cents(5_000, "2027-01-12T18:00:00Z", "2027-02-12T18:00:00Z", "lost")
    assert lost["charged_cents"] == 5_000
    assert lost["refund_cents"] == 0


def test_number_unique_among_live_garments(ctx_factory: Ctx) -> None:
    garment(ctx_factory)
    with pytest.raises(ConflictError, match="already has a live"):
        garment(ctx_factory)
    garment(ctx_factory, garment="away_jersey")
    garment(ctx_factory, number="10")


def test_issue_return_and_status_flow(ctx_factory: Ctx) -> None:
    item = garment(ctx_factory)
    entry = issue(ctx_factory, item)
    assert entry["deposit_cents"] == 5_000
    with pytest.raises(ConflictError, match="is issued"):
        issue(ctx_factory, item)
    done = jerseys.return_item(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "returned_at": "2027-01-14T18:00:00Z", "condition": "stained"},
    )
    assert done["charged_cents"] == 1_400
    assert done["refund_cents"] == 3_600
    current = ctx_factory("manager").store.get("kit_items", int(item["id"]))
    assert current["status"] == "laundry"
    assert current["condition"] == "stained"


def test_overdue_and_availability(ctx_factory: Ctx) -> None:
    first = garment(ctx_factory)
    garment(ctx_factory, number="10")
    issue(ctx_factory, first)
    rows = jerseys.overdue(ctx_factory("manager"), {"at": "2027-01-20T18:00:00Z"})
    assert [(row["number"], row["days_overdue"]) for row in rows] == [(9, 8)]
    view = jerseys.availability(ctx_factory("viewer"), {"team_name": "Northgate U14"})
    assert view["by_garment"]["home_jersey"] == {"total": 2, "available": 1}


def test_laundry_short_batch_and_summary(ctx_factory: Ctx) -> None:
    batch = jerseys.laundry_send(
        ctx_factory("manager"),
        {"sent_at": "2027-01-06T09:00:00Z", "pieces_sent": "40", "vendor": "CleanKit"},
    )
    back = jerseys.laundry_return(
        ctx_factory("manager"),
        {
            "id": str(batch["id"]),
            "returned_at": "2027-01-08T09:00:00Z",
            "pieces_returned": "38",
            "cost_cents": "7600",
        },
    )
    assert back["pieces_missing"] == 2
    report = jerseys.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert report["laundry_cost_cents"] == 7_600
    assert report["laundry_pieces_missing"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "jerseys add")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "jerseys issue")
