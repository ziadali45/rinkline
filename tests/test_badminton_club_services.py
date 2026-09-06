"""Badminton services: bookings, matches, games, rackets."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface
from rinkline import badminton_club as badminton
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T18:00:00Z"
END = "2027-01-10T19:00:00Z"


def make_court(store: Store, code: str = "CRT-1") -> int:
    court = badminton.add_court(store, code, "Hall Court", "mat", 1_550)
    return int(court["id"])


def make_match(store: Store) -> int:
    court_id = make_court(store)
    booking = badminton.book_court(store, court_id, "Sam", START, END)
    match = badminton.start_match(store, int(booking["id"]), "singles", "Sam", "Jo")
    return int(match["id"])


def test_court_net_height_band(store: Store) -> None:
    court = badminton.add_court(store, "CRT-9", "Low", "wood", 1_524)
    assert court["status"] == "in_service"
    with pytest.raises(ValidationError, match="playing band"):
        badminton.add_court(store, "CRT-10", "High", "wood", 1_600)


def test_booking_peak_fee_and_overlap(store: Store) -> None:
    court_id = make_court(store)
    booking = badminton.book_court(store, court_id, "Sam", START, END)
    assert booking["fee_cents"] == 1_800
    assert booking["peak_band"] == "peak"
    with pytest.raises(ConflictError, match="already booked"):
        badminton.book_court(store, court_id, "Jo", "2027-01-10T18:30:00Z", END)
    morning = badminton.book_court(
        store, court_id, "Jo", "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z"
    )
    assert morning["fee_cents"] == 1_000


def test_cancel_booking_refund(store: Store) -> None:
    court_id = make_court(store)
    booking = badminton.book_court(store, court_id, "Sam", START, END)
    cancelled = badminton.cancel_booking(store, int(booking["id"]), "2027-01-08T18:00:00Z")
    assert cancelled["refund_cents"] == 1_620
    position = badminton.court_position(store, court_id)
    assert position["refunds_cents"] == 1_620
    assert position["fees_cents"] == 0


def test_match_two_games_settle(store: Store) -> None:
    match_id = make_match(store)
    first = badminton.record_game(store, match_id, 1, 21, 15)
    assert first["match_status"] == "playing"
    second = badminton.record_game(store, match_id, 2, 22, 20)
    assert second["match_status"] == "completed"
    assert second["games_won_by_winner"] == 2
    with pytest.raises(ConflictError, match="is completed"):
        badminton.record_game(store, match_id, 3, 21, 10)
    position = badminton.match_position(store, match_id)
    assert position["home_games"] == 2
    assert position["home_points"] == 43
    assert position["home_ladder_points"] == 28


def test_three_game_match_and_illegal_scores(store: Store) -> None:
    match_id = make_match(store)
    with pytest.raises(ValidationError, match="no winner"):
        badminton.record_game(store, match_id, 1, 21, 20)
    with pytest.raises(ValidationError, match="not a finished"):
        badminton.record_game(store, match_id, 1, 25, 20)
    with pytest.raises(ConflictError, match="out of order"):
        badminton.record_game(store, match_id, 2, 21, 15)
    badminton.record_game(store, match_id, 1, 21, 15)
    badminton.record_game(store, match_id, 2, 18, 21)
    decider = badminton.record_game(store, match_id, 3, 30, 29)
    assert decider["match_status"] == "completed"
    position = badminton.match_position(store, match_id)
    assert position["away_games"] == 1
    assert position["home_ladder_points"] == 20


def test_one_match_per_booking_and_self_play(store: Store) -> None:
    court_id = make_court(store)
    booking = badminton.book_court(store, court_id, "Sam", START, END)
    with pytest.raises(ValidationError, match="play itself"):
        badminton.start_match(store, int(booking["id"]), "singles", "Sam", "Sam")
    badminton.start_match(store, int(booking["id"]), "doubles", "Sam and Jo", "Kit and Rue")
    with pytest.raises(ConflictError, match="already hosts"):
        badminton.start_match(store, int(booking["id"]), "singles", "Sam", "Jo")


def test_shuttles_and_racket_tension(store: Store) -> None:
    match_id = make_match(store)
    badminton.record_game(store, match_id, 1, 21, 15)
    badminton.record_game(store, match_id, 2, 21, 15)
    used = badminton.use_shuttles(store, match_id, 6)
    assert used["shuttles_grams"] == 30
    racket = badminton.add_racket(store, "RKT-1", "Sam", "club", 26, "2027-01-02T09:00:00Z")
    assert racket["tension_lbs"] == 26
    with pytest.raises(ValidationError, match="outside the social band"):
        badminton.add_racket(store, "RKT-2", "Jo", "social", 30, "2027-01-02T09:00:00Z")
    restrung = badminton.restring_racket(store, int(racket["id"]), 24, "2027-01-20T09:00:00Z")
    assert restrung["tension_lbs"] == 24


def test_summary_window(store: Store) -> None:
    match_id = make_match(store)
    badminton.record_game(store, match_id, 1, 21, 15)
    badminton.record_game(store, match_id, 2, 21, 15)
    badminton.use_shuttles(store, match_id, 4)
    summary = badminton.badminton_summary(store, JAN, FEB)
    assert summary["courts_by_surface"]["mat"] == 1
    assert summary["bookings"] == 1
    assert summary["matches_completed"] == 1
    assert summary["fees_cents"] == 1_800
    assert summary["shuttles_used"] == 4


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "badminton quote")
    require_permission(ctx_factory("operator").actor, "badminton game")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "badminton matches")
    require_permission(ctx_factory("manager").actor, "badminton summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "badminton club",
        [
            manager(
                badminton.court_add,
                {"code": "CRT-C", "name": "Cli Court", "surface": "mat", "net_height_mm": "1550"},
                save="court",
            ),
            operator(
                badminton.book,
                {"court_id": ref("court"), "booked_by": "Sam", "starts_at": START, "ends_at": END},
                save="booking",
            ),
            operator(badminton.checkin, {"id": ref("booking")}, checks=(("status", "checked_in"),)),
            operator(
                badminton.match_start,
                {
                    "booking_id": ref("booking"),
                    "match_format": "singles",
                    "home_name": "Sam",
                    "away_name": "Jo",
                },
                save="match",
            ),
            operator(
                badminton.game,
                {
                    "match_id": ref("match"),
                    "game_number": "1",
                    "home_points": "21",
                    "away_points": "15",
                },
                save="game",
                checks=(("winner", "home"),),
            ),
            manager(
                badminton.quote,
                {"starts_at": START, "minutes": "60", "temp_tenths_c": "200"},
                save="quote",
                checks=(("fee_cents", 1800),),
            ),
            manager(
                badminton.list_courts,
                {"surface": "mat"},
                save="courts",
                checks=(("list:code", ["CRT-C"]),),
            ),
            manager(
                badminton.summary,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("bookings", 1),),
            ),
        ],
    )


def test_player_matches_either_side(store: Store) -> None:
    match_id = make_match(store)
    badminton.record_game(store, match_id, 1, 21, 15)
    badminton.record_game(store, match_id, 2, 21, 15)
    sam = badminton.player_matches(store, "sam")
    assert sam["home_matches"] == 1
    assert sam["away_matches"] == 0
    assert sam["completed"] == 1
    jo = badminton.player_matches(store, "Jo")
    assert jo["away_matches"] == 1
    nobody = badminton.player_matches(store, "Nobody")
    assert nobody["matches"] == []


def test_walkover_awards_match(store: Store) -> None:
    match_id = make_match(store)
    walked = store.transition("badminton_matches", match_id, "walkover", {"winner": "away"})
    assert walked["winner"] == "away"
    with pytest.raises(ConflictError, match="walkover uses no shuttles"):
        badminton.use_shuttles(store, match_id, 2)
    with pytest.raises(ConflictError, match="is walkover"):
        badminton.record_game(store, match_id, 1, 21, 10)


def test_sideline_court_refuses_booking(store: Store) -> None:
    court_id = make_court(store)
    store.transition("badminton_courts", court_id, "out_of_service")
    with pytest.raises(ConflictError, match="is out_of_service"):
        badminton.book_court(store, court_id, "Sam", START, END)


def test_voided_game_can_be_replayed(store: Store) -> None:
    match_id = make_match(store)
    game = badminton.record_game(store, match_id, 1, 21, 15)
    store.transition("badminton_games", int(game["id"]), "void")
    replay = badminton.record_game(store, match_id, 1, 21, 18)
    assert replay["winner"] == "home"
    position = badminton.match_position(store, match_id)
    assert position["home_points"] == 21


def test_cli_court_lifecycle_and_player_matches(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    court = badminton.court_add(
        manager,
        {
            "code": "CRT-L",
            "name": "Lifecycle Hall",
            "surface": "synthetic",
            "net_height_mm": "1540",
        },
    )
    court_id = str(court["id"])
    assert badminton.court_sideline(manager, {"id": court_id})["status"] == "out_of_service"
    assert badminton.court_return(manager, {"id": court_id})["status"] == "in_service"
    racket = badminton.racket_add(
        operator,
        {
            "code": "RKT-L",
            "owner_name": "Sam",
            "grade": "club",
            "tension_lbs": "26",
            "strung_at": "2027-01-02T09:00:00Z",
        },
    )
    racket_id = str(racket["id"])
    assert badminton.racket_sideline(operator, {"id": racket_id})["status"] == "out_of_service"
    assert badminton.racket_return(operator, {"id": racket_id})["status"] == "in_service"
    player = badminton.player(manager, {"player_name": "Sam"})
    assert player["matches"] == []
    assert badminton.court_retire(manager, {"id": court_id})["status"] == "retired"


def test_booking_noshow_keeps_fee(store: Store) -> None:
    court_id = make_court(store)
    booking = badminton.book_court(store, court_id, "Sam", START, END)
    store.transition("badminton_bookings", int(booking["id"]), "no_show")
    position = badminton.court_position(store, court_id)
    assert position["bookings"] == 0
    assert position["refunds_cents"] == 0


def test_booking_too_short_refused(store: Store) -> None:
    court_id = make_court(store)
    with pytest.raises(ValidationError, match="thirty minutes"):
        badminton.book_court(store, court_id, "Sam", START, "2027-01-10T18:15:00Z")
