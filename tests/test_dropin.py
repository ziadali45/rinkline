"""Drop-in hockey: separate walls, early bird, snake-draft balance."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import dropin
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_session(ctx: Ctx, sheet: Record, **overrides: str) -> Record:
    args = {
        "sheet_id": str(sheet["id"]),
        "starts_at": "2027-02-20T20:00:00Z",
        "ends_at": "2027-02-20T21:30:00Z",
        "capacity": "4",
        "goalie_spots": "1",
        "price_cents": "1500",
    }
    args.update(overrides)
    return dropin.add_session(ctx("manager"), args)


def register(
    ctx: Ctx,
    session: Record,
    name: str,
    position: str = "skater",
    rating: str = "5",
    registered_at: str = "2027-02-15T10:00:00Z",
) -> Record:
    return dropin.register(
        ctx("operator"),
        {
            "session_id": str(session["id"]),
            "player_name": name,
            "position": position,
            "rating": rating,
            "registered_at": registered_at,
        },
    )


def test_snake_draft_balances_ratings() -> None:
    players = [
        {"id": n, "player_name": f"P{n}", "rating": rating}
        for n, rating in enumerate((10, 9, 8, 7, 6, 5), start=1)
    ]
    team_a, team_b = dropin.snake_draft(players)
    assert [row["rating"] for row in team_a] == [10, 7, 6]
    assert [row["rating"] for row in team_b] == [9, 8, 5]
    assert sum(int(row["rating"]) for row in team_a) == 23
    assert sum(int(row["rating"]) for row in team_b) == 22


def test_early_bird_and_goalie_free(ctx_factory: Ctx, sheet: Record) -> None:
    session = add_session(ctx_factory, sheet)
    early = register(ctx_factory, session, "Early", registered_at="2027-02-01T10:00:00Z")
    assert early["price_cents"] == 1_200
    late = register(ctx_factory, session, "Late")
    assert late["price_cents"] == 1_500
    goalie = register(ctx_factory, session, "Goalie", position="goalie")
    assert goalie["price_cents"] == 0


def test_separate_walls_and_waitlist_promotion(ctx_factory: Ctx, sheet: Record) -> None:
    session = add_session(ctx_factory, sheet)
    skaters = [register(ctx_factory, session, f"Skater {n}") for n in range(4)]
    waiting = register(ctx_factory, session, "Waiting")
    assert waiting["status"] == "waitlisted"
    goalie = register(ctx_factory, session, "Goalie", position="goalie")
    assert goalie["status"] == "registered"
    second_goalie = register(ctx_factory, session, "Goalie Two", position="goalie")
    assert second_goalie["status"] == "waitlisted"
    dropin.pay(
        ctx_factory("operator"),
        {"id": str(skaters[0]["id"]), "amount_cents": "1500", "at": "2027-02-16T10:00:00Z"},
    )
    cancelled = dropin.cancel(
        ctx_factory("operator"),
        {"id": str(skaters[0]["id"]), "cancelled_at": "2027-02-17T10:00:00Z"},
    )
    assert cancelled["refund_cents"] == 1_500
    assert cancelled["promoted_player_id"] == waiting["id"]
    shown = dropin.show_session(ctx_factory("viewer"), {"id": str(session["id"])})
    assert shown["skater_places_left"] == 0
    assert shown["goalie_places_left"] == 0


def test_check_in_needs_payment_and_window(ctx_factory: Ctx, sheet: Record) -> None:
    session = add_session(ctx_factory, sheet)
    player = register(ctx_factory, session, "Sam", rating="8")
    with pytest.raises(ConflictError, match="still owes 1500"):
        dropin.check_in(
            ctx_factory("operator"),
            {"id": str(player["id"]), "at": "2027-02-20T19:45:00Z"},
        )
    dropin.pay(
        ctx_factory("operator"),
        {"id": str(player["id"]), "amount_cents": "1500", "at": "2027-02-16T10:00:00Z"},
    )
    with pytest.raises(ValidationError, match="check-in runs"):
        dropin.check_in(
            ctx_factory("operator"),
            {"id": str(player["id"]), "at": "2027-02-20T18:00:00Z"},
        )
    checked = dropin.check_in(
        ctx_factory("operator"), {"id": str(player["id"]), "at": "2027-02-20T19:45:00Z"}
    )
    assert checked["status"] == "checked_in"


def test_teams_report_and_summary(ctx_factory: Ctx, sheet: Record) -> None:
    session = add_session(ctx_factory, sheet, capacity="6", goalie_spots="2")
    for n, rating in enumerate((10, 9, 8, 7, 6, 5)):
        register(ctx_factory, session, f"P{n}", rating=str(rating))
    register(ctx_factory, session, "Goalie", position="goalie")
    teams = dropin.teams(ctx_factory("operator"), {"session_id": str(session["id"])})
    assert teams["team_a_rating"] == 23
    assert teams["team_b_rating"] == 22
    assert teams["rating_gap"] == 1
    assert teams["goalies"] == ["Goalie"]
    summary = dropin.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert summary["players"] == 7
    assert summary["booked_cents"] == 9_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "dropin players")
