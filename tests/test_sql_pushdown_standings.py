"""SQL pushdown: group, subject, and club standings aggregates.

Split verbatim from ``test_sql_pushdown``: the 165k grade found
whole-table and N+1 loads behind group summaries, subject
overdue lists, and chess, angling, and choir standings. These
tests pin the SQL aggregate results, empty cases included,
against the figures the Python filtering produced.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import angling_club as angling
from rinkline import chess_club as chess
from rinkline import choir, group_bookings, subject_access
from rinkline.commands import Context
from rinkline.errors import ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


# -- 165k grade: whole-table/N+1 pushdown equivalence -----------------


def test_group_summary_sql_aggregates_empty_and_live_only(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    empty = group_bookings.group_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert empty == {
        "bookings": 0,
        "by_status": {},
        "skaters_booked": 0,
        "skaters_checked_in": 0,
        "booked_total_cents": 0,
        "collected_cents": 0,
        "outstanding_cents": 0,
    }
    # Direct rows: live booked/confirmed/completed plus a cancelled
    # row inside the window and a live row outside it.
    rows = [
        ("booked", 20, 0, 18_000, 4_500, "2027-02-10T18:00:00Z"),
        ("confirmed", 30, 12, 24_300, 24_300, "2027-02-11T18:00:00Z"),
        ("completed", 10, 10, 9_000, 9_000, "2027-02-12T18:00:00Z"),
        ("cancelled", 40, 0, 28_800, 7_200, "2027-02-13T18:00:00Z"),
        ("booked", 50, 0, 36_000, 0, "2027-03-05T18:00:00Z"),
    ]
    for status_name, skaters, checked, price, paid, starts in rows:
        store.conn.execute(
            "INSERT INTO group_bookings (organiser_name, contact_email, sheet_id,"
            " starts_at, ends_at, skaters, price_cents, deposit_cents, paid_cents,"
            " checked_in, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (
                "Org",
                "org@example.org",
                sheet["id"],
                starts,
                starts,
                skaters,
                price,
                paid,
                checked,
                status_name,
                starts,
                starts,
            ),
        )
    store.conn.commit()
    summary = group_bookings.group_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary == {
        "bookings": 4,
        "by_status": {"booked": 1, "confirmed": 1, "completed": 1, "cancelled": 1},
        "skaters_booked": 60,
        "skaters_checked_in": 22,
        "booked_total_cents": 51_300,
        "collected_cents": 37_800,
        "outstanding_cents": 13_500,
    }


def test_subject_overdue_sql_filter_grouping_and_empty(store: Store) -> None:
    at = datetime(2027, 2, 15, 9, tzinfo=UTC)
    assert subject_access.overdue_requests(store, at) == []
    late = subject_access.lodge_request(store, "Late One", "access", "2027-01-01T09:00:00Z")
    progress = subject_access.lodge_request(store, "Mid One", "erasure", "2026-12-20T09:00:00Z")
    subject_access.verify_identity(store, int(progress["id"]), "2026-12-21T09:00:00Z")
    subject_access.lodge_request(store, "Fresh One", "portability", "2027-02-20T09:00:00Z")
    done = subject_access.lodge_request(store, "Done One", "access", "2026-12-01T09:00:00Z")
    subject_access.verify_identity(store, int(done["id"]), "2026-12-02T09:00:00Z")
    subject_access.fulfil_request(store, int(done["id"]), "2027-01-20T09:00:00Z", 3, "email", "Op")
    overdue = subject_access.overdue_requests(store, at)
    # Received group first even though the in-progress deadline is
    # earlier: the old per-status loop's exact order.
    assert [row["request_id"] for row in overdue] == [late["id"], progress["id"]]
    assert [row["days_overdue"] for row in overdue] == [15, 27]


def test_chess_standings_bound_in_and_empty_night(store: Store) -> None:
    night = store.create(
        "chess_nights",
        {
            "title": "Pushdown night",
            "starts_at": "2027-01-16T19:00:00Z",
            "ends_at": "2027-01-16T22:00:00Z",
            "boards": 4,
            "fee_cents": 300,
        },
    )
    assert chess.night_standings(store, int(night["id"])) == []
    white = store.create(
        "chess_players",
        {
            "name": "White Wren",
            "email": "wren@example.org",
            "rating": 1_600,
            "member_until": "2027-12-31T00:00:00Z",
        },
    )
    black = store.create(
        "chess_players",
        {
            "name": "Black Bex",
            "email": "bex@example.org",
            "rating": 1_500,
            "member_until": "2027-12-31T00:00:00Z",
        },
    )
    chess.record_game(
        store,
        int(night["id"]),
        int(white["id"]),
        int(black["id"]),
        1,
        "caro_kann",
        "white_win",
        37,
        "2027-01-16T20:00:00Z",
    )
    standings = chess.night_standings(store, int(night["id"]))
    assert [
        (row["name"], row["points_bp"], row["average_opponent_rating"]) for row in standings
    ] == [
        ("White Wren", 10_000, 1_485),
        ("Black Bex", 0, 1_614),
    ]
    assert store.get_many("chess_players", []) == {}
    assert set(store.get_many("chess_players", [white["id"], white["id"]])) == {white["id"]}


def test_angling_standings_bound_in_and_empty_match(store: Store) -> None:
    water = store.create(
        "angling_waters",
        {"code": "LAKE-1", "name": "Mill Lake", "kind": "lake", "pegs_count": 10},
    )
    match = angling.schedule_match(
        store, int(water["id"]), "Round 1", "2027-01-10T09:00:00Z", "2027-01-10T15:00:00Z", 1_000
    )
    assert angling.match_standings(store, int(match["id"])) == []
    ann = store.create(
        "angling_members",
        {
            "name": "Angler Ann",
            "email": "ann@example.org",
            "category": "adult",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    bob = store.create(
        "angling_members",
        {
            "name": "Angler Bob",
            "email": "bob@example.org",
            "category": "adult",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    ann_entry = angling.enter_match(store, int(match["id"]), int(ann["id"]), 3)
    bob_entry = angling.enter_match(store, int(match["id"]), int(bob["id"]), 5)
    angling.check_in_entry(store, int(ann_entry["id"]))
    angling.check_in_entry(store, int(bob_entry["id"]))
    angling.start_match(store, int(match["id"]))
    angling.record_catch(
        store, int(ann_entry["id"]), "carp", 9_500, 700, "2027-01-10T10:00:00Z", True
    )
    angling.record_catch(
        store, int(bob_entry["id"]), "pike", 7_200, 900, "2027-01-10T10:30:00Z", True
    )
    table = angling.match_standings(store, int(match["id"]))
    assert [
        (row["member_name"], row["weight_grams"], row["fish"], row["rank"]) for row in table
    ] == [
        ("Angler Ann", 9_500, 1, 1),
        ("Angler Bob", 7_200, 1, 2),
    ]


def test_choir_position_bound_in_and_empty_programme(store: Store) -> None:
    performance = store.create(
        "choir_performances",
        {
            "title": "Winter concert",
            "starts_at": "2027-01-31T19:30:00Z",
            "venue_label": "Hall",
            "base_ticket_cents": 1_000,
            "interval": 1,
        },
    )
    with pytest.raises(ValidationError, match="no programme pieces"):
        choir.performance_position(store, int(performance["id"]))
    singer = choir.register_singer(
        store, "Singer Sue", "sue@example.org", "soprano", 20, 6_000, "2026-09-01T19:00:00Z"
    )
    piece = store.create(
        "choir_pieces",
        {
            "title": "O Salutaris",
            "composer": "Elgar",
            "language": "latin",
            "duration_seconds": 300,
            "difficulty": 2,
            "copies": 5,
        },
    )
    choir.add_programme_piece(store, int(performance["id"]), int(piece["id"]), 1)
    choir.issue_copy(store, int(piece["id"]), int(singer["id"]), "2027-01-10T19:00:00Z")
    position = choir.performance_position(store, int(performance["id"]))
    assert position["pieces"] == 1
    assert position["music_seconds"] == 300
    assert position["copies_issued"] == 1
