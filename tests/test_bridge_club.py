"""Bridge club: duplicate scoring, vulnerability cycle, matchpoints."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import bridge_club as bridge
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _member(store: Store, number: int) -> Record:
    return store.create(
        "bridge_members",
        {
            "name": f"Member {number}",
            "email": f"member{number}@example.org",
            "grade": "club",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _pair(store: Store, code: str, first: int) -> Record:
    return store.create(
        "bridge_pairs",
        {
            "code": code,
            "first_member_id": int(_member(store, first)["id"]),
            "second_member_id": int(_member(store, first + 1)["id"]),
        },
    )


def _session(store: Store, boards: int = 2) -> Record:
    return bridge.schedule_session(
        store,
        "Friday duplicates",
        "mitchell",
        "2027-01-08T19:00:00Z",
        "2027-01-08T22:30:00Z",
        2,
        boards,
    )


def test_contract_scoring_exact() -> None:
    assert bridge.contract_score(3, "no_trump", "undoubled", 9, False) == 400
    assert bridge.contract_score(4, "spades", "undoubled", 10, True) == 620
    assert bridge.contract_score(2, "hearts", "undoubled", 8, False) == 110
    assert bridge.contract_score(6, "hearts", "undoubled", 12, False) == 980
    assert bridge.contract_score(7, "no_trump", "undoubled", 13, True) == 2_220
    assert bridge.contract_score(1, "no_trump", "redoubled", 8, False) == 760
    assert bridge.contract_score(4, "hearts", "doubled", 11, False) == 690
    assert bridge.contract_score(2, "clubs", "doubled", 6, True) == -500
    assert bridge.contract_score(3, "spades", "undoubled", 7, True) == -200
    assert bridge.contract_score(5, "diamonds", "doubled", 8, False) == -500
    assert bridge.score_for_ns(4, "spades", "undoubled", 10, "ew", "ns") == -420
    assert bridge.score_for_ns(4, "spades", "undoubled", 10, "ns", "ns") == 620
    with pytest.raises(ValidationError, match="level must"):
        bridge.contract_score(8, "spades", "undoubled", 13, False)
    with pytest.raises(ValidationError, match="strain must"):
        bridge.contract_score(4, "bananas", "undoubled", 10, False)


def test_cycle_matchpoints_and_imps_exact() -> None:
    assert [bridge.dealer_for_board(n) for n in range(1, 6)] == [
        "north",
        "east",
        "south",
        "west",
        "north",
    ]
    assert [bridge.vulnerability_for_board(n) for n in range(1, 9)] == [
        "none",
        "ns",
        "ew",
        "both",
        "ns",
        "ew",
        "both",
        "none",
    ]
    assert bridge.vulnerability_for_board(17) == "none"
    assert bridge.matchpoints_x2([400, 400, 110], 400) == 3
    assert bridge.matchpoints_x2([400, 400, 110], 110) == 0
    assert bridge.percentage_bp(3, 4) == 7_500
    assert bridge.imps_for_difference(430) == 10
    assert bridge.imps_for_difference(19) == 0
    assert bridge.imps_for_difference(-90) == -3
    assert bridge.session_fee_cents("barometer", 30) == 860
    quote = bridge.quote_bridge(3, "no_trump", "undoubled", 9, False)
    assert quote["score"] == 400
    assert quote["imps_vs_zero"] == 9


def test_session_played_and_ranked(store: Store) -> None:
    ns1 = _pair(store, "NS-1", 1)
    ns2 = _pair(store, "NS-2", 3)
    ew1 = _pair(store, "EW-1", 5)
    ew2 = _pair(store, "EW-2", 7)
    session = _session(store)
    assert session["fee_cents"] == 500
    for pair, direction, table in (
        (ns1, "north_south", 1),
        (ns2, "north_south", 2),
        (ew1, "east_west", 1),
        (ew2, "east_west", 2),
    ):
        bridge.enter_pair(store, int(session["id"]), int(pair["id"]), direction, table)
    with pytest.raises(ConflictError, match="already entered"):
        bridge.enter_pair(store, int(session["id"]), int(ns1["id"]), "north_south", 1)
    started = bridge.start_session(store, int(session["id"]))
    assert started["boards"] == 2
    deals = store.list(
        "bridge_deals", where={"session_id": int(session["id"])}, order="board_number"
    )
    assert [(d["dealer"], d["vulnerability"]) for d in deals] == [
        ("north", "none"),
        ("east", "ns"),
    ]
    board1, board2 = int(deals[0]["id"]), int(deals[1]["id"])
    row = bridge.record_result(
        store, board1, int(ns1["id"]), int(ew1["id"]), 3, "no_trump", "undoubled", "ns", 9
    )
    assert row["score_ns"] == 400
    bridge.record_result(
        store, board1, int(ns2["id"]), int(ew2["id"]), 3, "no_trump", "undoubled", "ns", 8
    )
    bridge.record_result(
        store, board2, int(ns1["id"]), int(ew2["id"]), 4, "spades", "undoubled", "ns", 10
    )
    with pytest.raises(ConflictError, match="boards still have no result"):
        bridge.complete_session(store, int(session["id"]))
    bridge.record_result(
        store, board2, int(ns2["id"]), int(ew1["id"]), 4, "spades", "undoubled", "ew", 10
    )
    completed = bridge.complete_session(store, int(session["id"]))
    assert completed["status"] == "completed"
    standings = bridge.session_standings(store, int(session["id"]))
    assert [(row["code"], row["percentage_bp"], row["rank"]) for row in standings] == [
        ("NS-1", 10_000, 1),
        ("EW-1", 5_000, 2),
        ("EW-2", 5_000, 3),
        ("NS-2", 0, 4),
    ]
    position = bridge.pair_position(store, int(ns1["id"]))
    assert position["boards_played"] == 2
    assert position["average_score"] == 510
    assert position["best_score"] == 620


def test_entry_and_result_refusals(store: Store) -> None:
    ns1 = _pair(store, "NS-1", 1)
    ns2 = _pair(store, "NS-2", 3)
    ns3 = _pair(store, "NS-3", 5)
    ew1 = _pair(store, "EW-1", 7)
    session = _session(store, boards=1)
    bridge.enter_pair(store, int(session["id"]), int(ns1["id"]), "north_south", 1)
    bridge.enter_pair(store, int(session["id"]), int(ns2["id"]), "north_south", 2)
    with pytest.raises(ConflictError, match="field is full"):
        bridge.enter_pair(store, int(session["id"]), int(ns3["id"]), "north_south", 1)
    with pytest.raises(ValidationError, match="exceeds the session"):
        bridge.enter_pair(store, int(session["id"]), int(ew1["id"]), "east_west", 9)
    bridge.enter_pair(store, int(session["id"]), int(ew1["id"]), "east_west", 1)
    bridge.start_session(store, int(session["id"]))
    deal = store.list("bridge_deals", where={"session_id": int(session["id"])})[0]
    with pytest.raises(ValidationError, match="not entered east_west"):
        bridge.record_result(
            store,
            int(deal["id"]),
            int(ns1["id"]),
            int(ns2["id"]),
            3,
            "no_trump",
            "undoubled",
            "ns",
            9,
        )
    bridge.record_result(
        store, int(deal["id"]), int(ns1["id"]), int(ew1["id"]), 3, "no_trump", "undoubled", "ns", 9
    )
    with pytest.raises(ConflictError, match="already has a result"):
        bridge.record_result(
            store,
            int(deal["id"]),
            int(ns1["id"]),
            int(ew1["id"]),
            2,
            "hearts",
            "undoubled",
            "ns",
            8,
        )


def test_deck_inspection_quarantine(store: Store) -> None:
    deck = store.create("bridge_decks", {"code": "DECK-1", "pattern": "blue diamonds"})
    failed = bridge.inspect_deck(
        store, int(deck["id"]), "2027-01-08T18:00:00Z", "Checker Cal", 51, 0
    )
    assert (failed["passed"], failed["deck_status"]) == (0, "quarantined")
    passed = bridge.inspect_deck(
        store, int(deck["id"]), "2027-01-08T18:30:00Z", "Checker Cal", 52, 0
    )
    assert (passed["passed"], passed["deck_status"]) == (1, "available")
    marked = bridge.inspect_deck(
        store, int(deck["id"]), "2027-01-08T19:00:00Z", "Checker Cal", 52, 2
    )
    assert marked["deck_status"] == "quarantined"


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    session = _session(store)
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "bridge catalogue")
    require_permission(viewer, "bridge quote")
    require_permission(operator, "bridge result")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "bridge result")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "bridge members")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "bridge session-complete")
    require_permission(ctx_factory("manager").actor, "bridge standings")
    summary = bridge.bridge_summary(store, JAN, MAR)
    assert summary["sessions"] == 1
    assert summary["sessions_by_movement"]["mitchell"] == 1
    assert summary["fees_cents"] == 500
    due = bridge.sessions_due(store, JAN, 90)
    assert [row["id"] for row in due] == [session["id"]]
    quote = bridge.bridge_quote(
        ctx_factory("viewer"),
        {
            "level": "4",
            "strain": "spades",
            "double_state": "undoubled",
            "tricks_taken": "10",
            "vulnerable": "true",
        },
    )
    assert quote["score"] == 620
    sessions = bridge.bridge_sessions(ctx_factory("manager"), {"movement": "mitchell"})
    assert len(sessions) == 1
