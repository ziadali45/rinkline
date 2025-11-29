"""Darts league: checkout solver, busts, legs, standings, fines."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import darts_league as darts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _board(store: Store, code: str = "BOARD-1") -> Record:
    return store.create("darts_boards", {"code": code, "name": f"Board {code}", "kind": "bristle"})


def _player(store: Store, name: str, email: str, division: str = "premier") -> Record:
    return store.create(
        "darts_players",
        {"name": name, "email": email, "division": division, "joined_at": "2026-09-01T09:00:00Z"},
    )


def _match(
    store: Store,
    board_id: int,
    home_id: int,
    away_id: int,
    *,
    starts: str = "2027-01-10T19:00:00Z",
    legs_to_win: int = 1,
) -> Record:
    return darts.schedule_match(
        store, board_id, home_id, away_id, starts, "2027-01-10T22:00:00Z", 301, legs_to_win
    )


def _visit(
    store: Store,
    leg_id: int,
    player_id: int,
    segments: tuple[int, ...],
    multipliers: tuple[int, ...],
    *,
    double: bool = False,
) -> Record:
    return darts.record_visit(
        store, leg_id, player_id, "2027-01-10T19:05:00Z", segments, multipliers, double
    )


def test_dart_arithmetic_and_checkout_solver_exact() -> None:
    assert darts.dart_points(20, 3) == 60
    assert darts.dart_points(25, 2) == 50
    assert darts.dart_points(0, 1) == 0
    assert darts.dart_label(20, 3) == "T20"
    assert darts.dart_label(16, 2) == "D16"
    assert darts.dart_label(25, 2) == "Bull"
    assert darts.checkout_route(170) == ("T20", "T20", "Bull")
    assert darts.checkout_route(167) == ("T20", "T19", "Bull")
    assert darts.checkout_route(40) == ("D20",)
    assert darts.checkout_route(2) == ("D1",)
    assert darts.checkout_possible(159) is False
    assert darts.checkout_possible(171) is False
    assert darts.checkout_possible(1) is False
    with pytest.raises(ValidationError, match="no three-dart checkout"):
        darts.checkout_route(169)
    with pytest.raises(ValidationError, match="bull scores"):
        darts.dart_points(25, 3)
    with pytest.raises(ValidationError, match="segment must"):
        darts.dart_points(21, 1)
    assert darts.visit_outcome(121, 180, False) == (121, True, False)
    assert darts.visit_outcome(41, 40, False) == (41, True, False)
    assert darts.visit_outcome(40, 40, False) == (40, True, False)
    assert darts.visit_outcome(40, 40, True) == (0, False, True)
    assert darts.visit_outcome(100, 60, False) == (40, False, False)
    assert darts.average_x100(301, 3) == 10_033
    assert darts.match_fee_cents("premier", 3) == 2_000
    assert darts.match_fee_cents("second", 1) == 800
    assert darts.board_geometry_ok(1_730, 2_370) is True
    assert darts.board_geometry_ok(1_700, 2_370) is False
    quote = darts.quote_darts(170, "first", 2)
    assert quote["route"] == ["T20", "T20", "Bull"]
    assert quote["match_fee_cents"] == 1_300
    assert darts.quote_darts(159, "first", 2)["route"] == []


def test_match_played_to_a_checkout(store: Store) -> None:
    board = _board(store)
    home = _player(store, "Home Hank", "hank@example.org")
    away = _player(store, "Away Ada", "ada@example.org")
    match = _match(store, int(board["id"]), int(home["id"]), int(away["id"]))
    assert match["fee_cents"] == 1_800
    started = darts.start_match(store, int(match["id"]))
    leg_id = int(started["leg_id"])
    row = _visit(store, leg_id, int(home["id"]), (20, 20, 20), (3, 3, 3))
    assert (row["total"], row["remaining_after"], row["bust"]) == (180, 121, False)
    with pytest.raises(ConflictError, match="belongs to player"):
        _visit(store, leg_id, int(home["id"]), (20, 20, 20), (3, 3, 3))
    _visit(store, leg_id, int(away["id"]), (20, 20, 20), (3, 1, 1))
    row = _visit(store, leg_id, int(home["id"]), (20, 20, 1), (3, 1, 1))
    assert row["remaining_after"] == 40
    assert row["suggested_route"] == ["D20"]
    _visit(store, leg_id, int(away["id"]), (20, 20, 20), (3, 3, 3))
    row = _visit(store, leg_id, int(home["id"]), (20, 0, 0), (2, 1, 1), double=True)
    assert row["checkout"] is True
    assert row["match_winner_id"] == home["id"]
    assert row["legs_won"] == 1
    position = darts.match_position(store, int(match["id"]))
    assert position["status"] == "completed"
    assert (position["home_legs"], position["away_legs"], position["visits"]) == (1, 0, 5)
    player = darts.player_position(store, int(home["id"]))
    assert player["matches_won"] == 1
    assert player["match_average_x100"] == 10_033
    table = darts.standings(store, "premier")
    assert [(row["name"], row["points"], row["rank"]) for row in table] == [
        ("Home Hank", 2, 1),
        ("Away Ada", 0, 2),
    ]


def test_busts_stand_and_leg_starters_alternate(store: Store) -> None:
    board = _board(store)
    home = _player(store, "Home Hank", "hank@example.org")
    away = _player(store, "Away Ada", "ada@example.org")
    match = _match(store, int(board["id"]), int(home["id"]), int(away["id"]), legs_to_win=2)
    leg_id = int(darts.start_match(store, int(match["id"]))["leg_id"])
    _visit(store, leg_id, int(home["id"]), (20, 20, 20), (3, 3, 3))
    _visit(store, leg_id, int(away["id"]), (20, 20, 20), (3, 3, 3))
    bust = _visit(store, leg_id, int(home["id"]), (20, 20, 20), (3, 3, 3))
    assert (bust["bust"], bust["remaining_after"]) == (True, 121)
    # 121 taken out without a closing double busts too.
    bust = _visit(store, leg_id, int(away["id"]), (20, 19, 4), (3, 3, 1))
    assert (bust["total"], bust["bust"], bust["remaining_after"]) == (121, True, 121)
    _visit(store, leg_id, int(home["id"]), (20, 20, 1), (3, 1, 1))
    _visit(store, leg_id, int(away["id"]), (20, 20, 1), (3, 1, 1))
    row = _visit(store, leg_id, int(home["id"]), (20, 0, 0), (2, 1, 1), double=True)
    next_leg = store.get("darts_legs", int(row["next_leg_id"]))
    assert next_leg["leg_number"] == 2
    assert next_leg["starter_id"] == away["id"]
    assert next_leg["home_remaining"] == 301
    abandoned = darts.abandon_leg(store, int(next_leg["id"]))
    assert abandoned["status"] == "abandoned"
    with pytest.raises(ValidationError, match="exactly three"):
        _visit(store, leg_id, int(home["id"]), (20, 20), (3, 3))


def test_scheduling_refusals(store: Store) -> None:
    board = _board(store)
    home = _player(store, "Home Hank", "hank@example.org")
    away = _player(store, "Away Ada", "ada@example.org")
    third = _player(store, "Third Theo", "theo@example.org")
    _match(store, int(board["id"]), int(home["id"]), int(away["id"]))
    with pytest.raises(ConflictError, match="board already in match"):
        _match(store, int(board["id"]), int(third["id"]), int(away["id"]))
    with pytest.raises(ValidationError, match="play themselves"):
        _match(
            store,
            int(board["id"]),
            int(home["id"]),
            int(home["id"]),
            starts="2027-01-11T19:00:00Z",
        )
    store.transition("darts_players", int(third["id"]), "suspended")
    spare = _board(store, "BOARD-2")
    with pytest.raises(ConflictError, match="is suspended"):
        darts.schedule_match(
            store,
            int(spare["id"]),
            int(third["id"]),
            int(away["id"]),
            "2027-01-12T19:00:00Z",
            "2027-01-12T22:00:00Z",
            501,
            3,
        )


def test_inspection_practice_and_fines(store: Store) -> None:
    board = _board(store)
    home = _player(store, "Home Hank", "hank@example.org")
    away = _player(store, "Away Ada", "ada@example.org")
    failed = darts.inspect_board(
        store, int(board["id"]), "2027-01-09T09:00:00Z", "Checker Cal", 5_000, 1_730, 2_370
    )
    assert (failed["passed"], failed["board_status"]) == (0, "under_repair")
    passed = darts.inspect_board(
        store, int(board["id"]), "2027-01-09T10:00:00Z", "Checker Cal", 8_000, 1_735, 2_365
    )
    assert (passed["passed"], passed["board_status"]) == (1, "available")
    practice = darts.record_practice(
        store, int(home["id"]), "2027-01-09T11:00:00Z", 20, 1_200, 7, 10
    )
    assert practice["average_x100"] == 6_000
    with pytest.raises(ValidationError, match="180 per visit"):
        darts.record_practice(store, int(home["id"]), "2027-01-09T12:00:00Z", 2, 400, 0, 0)
    with pytest.raises(ValidationError, match="cannot exceed"):
        darts.record_practice(store, int(home["id"]), "2027-01-09T12:00:00Z", 2, 100, 3, 2)
    match = _match(store, int(board["id"]), int(home["id"]), int(away["id"]))
    fine = darts.issue_fine(
        store, int(match["id"]), int(away["id"]), "no-show", 1_500, "2027-01-10T23:00:00Z"
    )
    assert darts.player_position(store, int(away["id"]))["fines_open_cents"] == 1_500
    settled = darts.settle_fine(store, int(fine["id"]), "paid")
    assert settled["status"] == "paid"
    with pytest.raises(ValidationError, match="paid or waived"):
        darts.settle_fine(store, int(fine["id"]), "ignored")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    board = _board(store)
    home = _player(store, "Home Hank", "hank@example.org")
    away = _player(store, "Away Ada", "ada@example.org")
    match = _match(store, int(board["id"]), int(home["id"]), int(away["id"]))
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "darts catalogue")
    require_permission(viewer, "darts quote")
    require_permission(operator, "darts visit")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "darts visit")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "darts players")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "darts fine-issue")
    require_permission(ctx_factory("manager").actor, "darts standings")
    summary = darts.darts_summary(store, JAN, MAR)
    assert summary["boards_by_kind"] == {"bristle": 1, "electronic": 0}
    assert summary["players_by_division"]["premier"] == 2
    assert summary["matches"] == 1
    assert summary["matches_by_status"]["scheduled"] == 1
    due = darts.matches_due(store, JAN, 90)
    assert [row["id"] for row in due] == [match["id"]]
    assert due[0]["board_code"] == "BOARD-1"
    quote = darts.darts_quote(
        ctx_factory("viewer"), {"remaining": "40", "division": "premier", "legs_to_win": "1"}
    )
    assert quote["route"] == ["D20"]
    started = darts.darts_match_start(ctx_factory("operator"), {"match_id": str(match["id"])})
    visit = darts.darts_visit(
        ctx_factory("operator"),
        {
            "leg_id": str(started["leg_id"]),
            "player_id": str(home["id"]),
            "thrown_at": "2027-01-10T19:05:00Z",
            "segments": "20,20,20",
            "multipliers": "3,3,3",
            "checkout_double": "false",
        },
    )
    assert visit["remaining_after"] == 121
    boards = darts.darts_boards(ctx_factory("manager"), {"kind": "bristle"})
    assert len(boards) == 1
