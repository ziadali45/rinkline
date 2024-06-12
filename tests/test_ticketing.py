"""Ticketing: section capacity, group discounts, gate check-in."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ticketing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def make_game(store: Store) -> Record:
    league = store.create(
        "leagues",
        {
            "name": "City league",
            "division": "adult",
            "season_starts_at": "2027-01-01T00:00:00Z",
            "season_ends_at": "2027-04-01T00:00:00Z",
        },
    )
    teams = [
        store.create(
            "teams",
            {
                "league_id": league["id"],
                "name": name,
                "captain_name": "Cap",
                "roster_size": 15,
            },
        )
        for name in ("Home", "Away")
    ]
    return store.create(
        "games",
        {
            "league_id": league["id"],
            "home_team_id": teams[0]["id"],
            "away_team_id": teams[1]["id"],
            "starts_at": "2027-02-20T19:00:00Z",
        },
    )


def order(ctx: Ctx, game: Record, section: str = "centre", seats: str = "2") -> Record:
    return ticketing.order(
        ctx("operator"),
        {
            "game_id": str(game["id"]),
            "buyer_name": "Sam Fan",
            "buyer_email": "sam@example.com",
            "section": section,
            "seats": seats,
            "ordered_at": "2027-02-01T10:00:00Z",
        },
    )


def test_group_discount_arithmetic() -> None:
    assert ticketing.order_total_cents("centre", 2) == (2_500, 5_000, 0)
    assert ticketing.order_total_cents("centre", 10) == (2_500, 22_500, 10)
    assert ticketing.order_total_cents("standing", 20) == (900, 15_300, 15)
    with pytest.raises(ValidationError, match="section must be one of"):
        ticketing.order_total_cents("roof", 2)


def test_order_pay_confirm_and_availability(ctx_factory: Ctx, store: Store) -> None:
    game = make_game(store)
    entry = order(ctx_factory, game, seats="10")
    assert entry["total_cents"] == 22_500
    assert entry["status"] == "reserved"
    paid = ticketing.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "22500", "at": "2027-02-02T10:00:00Z"},
    )
    assert paid["status"] == "confirmed"
    assert paid["balance_cents"] == 0
    availability = ticketing.availability(ctx_factory("viewer"), {"game_id": str(game["id"])})
    centre = next(row for row in availability if row["section"] == "centre")
    assert centre["sold"] == 10
    assert centre["seats_left"] == 190


def test_section_capacity_is_seats_not_orders(ctx_factory: Ctx, store: Store) -> None:
    game = make_game(store)
    for _ in range(4):
        order(ctx_factory, game, section="hospitality", seats="10")
    with pytest.raises(ConflictError, match="0 seats left"):
        order(ctx_factory, game, section="hospitality", seats="1")
    # Cancelling frees seats immediately, refund by notice.
    orders = ticketing.list_orders(ctx_factory("manager"), {"game_id": str(game["id"])})
    ticketing.pay(
        ctx_factory("operator"),
        {"id": str(orders[0]["id"]), "amount_cents": "54000", "at": "2027-02-02T10:00:00Z"},
    )
    cancelled = ticketing.cancel(
        ctx_factory("operator"),
        {"id": str(orders[0]["id"]), "cancelled_at": "2027-02-10T10:00:00Z"},
    )
    assert cancelled["refund_cents"] == 54_000
    assert cancelled["seats_freed"] == 10
    order(ctx_factory, game, section="hospitality", seats="10")


def test_check_in_tranches_and_window(ctx_factory: Ctx, store: Store) -> None:
    game = make_game(store)
    entry = order(ctx_factory, game, seats="4")
    with pytest.raises(ConflictError, match="not admitted"):
        ticketing.check_in(
            ctx_factory("operator"),
            {"order_id": str(entry["id"]), "seats": "2", "at": "2027-02-20T18:00:00Z"},
        )
    ticketing.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "10000", "at": "2027-02-02T10:00:00Z"},
    )
    with pytest.raises(ValidationError, match="check-in opens"):
        ticketing.check_in(
            ctx_factory("operator"),
            {"order_id": str(entry["id"]), "seats": "2", "at": "2027-02-20T16:00:00Z"},
        )
    first = ticketing.check_in(
        ctx_factory("operator"),
        {"order_id": str(entry["id"]), "seats": "3", "at": "2027-02-20T18:30:00Z"},
    )
    assert first["admitted_total"] == 3
    assert first["seats_remaining"] == 1
    with pytest.raises(ConflictError, match="already admitted"):
        ticketing.check_in(
            ctx_factory("operator"),
            {"order_id": str(entry["id"]), "seats": "2", "at": "2027-02-20T18:45:00Z"},
        )
    summary = ticketing.gate_summary(ctx_factory("manager"), {"game_id": str(game["id"])})
    assert summary["seats_sold"] == 4
    assert summary["seats_admitted"] == 3
    assert summary["collected_cents"] == 10_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "tickets list")
