"""Chess club: Elo table, boards, puzzles, fees, standings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import chess_club as chess
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _player(store: Store, email: str, rating: int = 1_600) -> Record:
    return store.create(
        "chess_players",
        {
            "name": "Player Pat",
            "email": email,
            "rating": rating,
            "member_until": "2027-12-31T00:00:00Z",
        },
    )


def _night(store: Store, boards: int = 4) -> Record:
    return store.create(
        "chess_nights",
        {
            "title": "Club night",
            "starts_at": "2027-01-15T19:00:00Z",
            "ends_at": "2027-01-15T22:00:00Z",
            "boards": boards,
            "fee_cents": 300,
        },
    )


def test_elo_table_k_factor_and_bands_exact() -> None:
    assert chess.expected_score_bp(1_600, 1_500) == 6_400
    assert chess.expected_score_bp(1_500, 1_600) == 3_600
    assert chess.expected_score_bp(1_600, 1_600) == 5_000
    assert chess.expected_score_bp(2_000, 1_500) == 9_200
    assert chess.elo_delta(1_600, 1_500, 10_000, 0) == 14
    assert chess.elo_delta(1_500, 1_600, 0, 0) == -15
    assert chess.elo_delta(1_600, 1_600, 5_000, 50) == 0
    assert chess.k_factor(1_600, 0) == 40
    assert chess.k_factor(1_600, 30) == 20
    assert chess.k_factor(2_500, 30) == 10
    assert chess.rating_band(2_250) == "master"
    assert chess.rating_band(1_100) == "novice"
    assert chess.night_capacity(4) == 8
    assert chess.time_control_class(5, 3) == "blitz"
    assert chess.time_control_class(15, 10) == "rapid"
    assert chess.time_control_class(90, 30) == "classical"
    assert chess.puzzle_delta(1_200, 1_400, True) == 18
    with pytest.raises(ValidationError, match="score_bp"):
        chess.elo_delta(1_600, 1_600, 7_500, 0)
    quote = chess.quote_chess(1_600, 1_500, 10_000, 0)
    assert quote["new_rating"] == 1_614


def test_record_game_moves_both_ratings_and_board_is_single(store: Store) -> None:
    night = _night(store)
    white = _player(store, "white@example.org", 1_600)
    black = _player(store, "black@example.org", 1_500)
    game = chess.record_game(
        store,
        int(night["id"]),
        int(white["id"]),
        int(black["id"]),
        1,
        "sicilian",
        "white_win",
        42,
        "2027-01-15T20:00:00Z",
    )
    assert game["white_delta"] == 14
    assert game["black_delta"] == -15
    assert store.get("chess_players", int(white["id"]))["rating"] == 1_614
    assert store.get("chess_players", int(black["id"]))["games_played"] == 1
    with pytest.raises(ConflictError, match="board 1 already"):
        chess.record_game(
            store,
            int(night["id"]),
            int(black["id"]),
            int(white["id"]),
            1,
            "french",
            "draw",
            30,
            "2027-01-15T20:30:00Z",
        )
    with pytest.raises(ValidationError, match="both colours"):
        chess.record_game(
            store,
            int(night["id"]),
            int(white["id"]),
            int(white["id"]),
            2,
            "french",
            "draw",
            30,
            "2027-01-15T20:30:00Z",
        )


def test_puzzle_attempt_and_fee_once(store: Store) -> None:
    night = _night(store)
    player = _player(store, "pat@example.org")
    puzzle = store.create(
        "chess_puzzles",
        {"code": "PZ-1", "theme": "fork", "rating": 1_400, "solution_moves": 3},
    )
    attempt = chess.attempt_puzzle(
        store, int(puzzle["id"]), int(player["id"]), "2027-01-15T19:30:00Z", True, 95
    )
    assert attempt["delta"] == 18
    assert attempt["puzzle_rating"] == 1_218
    paid = chess.pay_night_fee(
        store, int(player["id"]), int(night["id"]), 300, "2027-01-15T19:05:00Z"
    )
    assert paid["paid_cents"] == 300
    with pytest.raises(ConflictError, match="already paid"):
        chess.pay_night_fee(store, int(player["id"]), int(night["id"]), 300, "2027-01-15T19:06:00Z")
    with pytest.raises(ValidationError, match="night fee"):
        chess.pay_night_fee(store, int(player["id"]), int(night["id"]), 250, "2027-01-15T19:06:00Z")


def test_standings_position_due_and_summary(store: Store) -> None:
    night = _night(store)
    white = _player(store, "white@example.org", 1_600)
    black = _player(store, "black@example.org", 1_500)
    chess.record_game(
        store,
        int(night["id"]),
        int(white["id"]),
        int(black["id"]),
        1,
        "sicilian",
        "white_win",
        42,
        "2027-01-15T20:00:00Z",
    )
    chess.pay_night_fee(store, int(white["id"]), int(night["id"]), 300, "2027-01-15T19:05:00Z")
    standings = chess.night_standings(store, int(night["id"]))
    assert standings[0]["player_id"] == white["id"]
    assert standings[0]["points_bp"] == 10_000
    assert standings[0]["average_opponent_rating"] == 1_485
    position = chess.night_position(store, int(night["id"]))
    assert position["capacity"] == 8
    assert position["white_wins"] == 1
    assert position["fees_cents"] == 300
    assert position["games_by_opening"]["sicilian"] == 1
    due = chess.members_due(store, datetime(2027, 12, 1, tzinfo=UTC), 60)
    assert len(due) == 2
    assert due[0]["days_left"] == 30
    summary = chess.chess_summary(store, JAN, FEB)
    assert summary["games"] == 1
    assert summary["moves"] == 42
    assert summary["fees_cents"] == 300


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "chess quote")
    require_permission(ctx_factory("operator").actor, "chess game-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "chess players")
    require_permission(ctx_factory("manager").actor, "chess summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = chess.chess_catalogue(ctx_factory("viewer"), {})
    assert "sicilian" in catalogue["openings"]
    night = chess.chess_night_add(
        manager,
        {
            "title": "Club night",
            "starts_at": "2027-01-15T19:00:00Z",
            "ends_at": "2027-01-15T22:00:00Z",
            "boards": "4",
            "fee_cents": "300",
        },
    )
    assert night["boards"] == 4
    assert chess.basis_points(1, 4, "games") == 2_500
    with pytest.raises(ValidationError, match="games_played"):
        chess.elo_delta(1_600, 1_600, 5_000, -1)
    assert Decimal("1.5") * 1_000 == Decimal("1500")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "chess club",
        [
            manager(
                chess.chess_player_add,
                {
                    "name": "White Wren",
                    "email": "wren@example.org",
                    "rating": "1600",
                    "puzzle_rating": "1200",
                    "member_until": "2027-12-31T00:00:00Z",
                },
                save="white",
            ),
            manager(
                chess.chess_player_add,
                {
                    "name": "Black Bram",
                    "email": "bram@example.org",
                    "rating": "1500",
                    "puzzle_rating": "1200",
                    "member_until": "2027-12-31T00:00:00Z",
                },
                save="black",
            ),
            manager(
                chess.chess_night_add,
                {
                    "title": "Club night",
                    "starts_at": "2027-01-15T19:00:00Z",
                    "ends_at": "2027-01-15T22:00:00Z",
                    "boards": "4",
                    "fee_cents": "300",
                },
                save="night",
            ),
            operator(
                chess.chess_game_record,
                {
                    "night_id": ref("night"),
                    "white_id": ref("white"),
                    "black_id": ref("black"),
                    "board": "1",
                    "opening": "sicilian",
                    "result": "white_win",
                    "moves": "42",
                    "played_at": "2027-01-15T20:00:00Z",
                },
                save="game",
                checks=(("white_delta", 14),),
            ),
            manager(
                chess.chess_puzzle_add,
                {"code": "PZ-9", "theme": "mate", "rating": "1400", "solution_moves": "2"},
                save="puzzle",
            ),
            operator(
                chess.chess_puzzle_attempt,
                {
                    "puzzle_id": ref("puzzle"),
                    "player_id": ref("white"),
                    "attempted_at": "2027-01-15T19:30:00Z",
                    "solved": "true",
                    "seconds": "60",
                },
                save="attempt",
                checks=(("delta", 18),),
            ),
            manager(
                chess.chess_pay,
                {
                    "player_id": ref("white"),
                    "night_id": ref("night"),
                    "amount_cents": "300",
                    "paid_at": "2027-01-15T19:05:00Z",
                },
                save="paid",
                checks=(("amount_cents", 300),),
            ),
            manager(chess.chess_players, {"status": "active"}, checks=(("len", 2),)),
            manager(chess.chess_nights, {}, checks=(("len", 1),)),
            manager(chess.chess_games, {"opening": "sicilian"}, checks=(("len", 1),)),
            manager(chess.chess_puzzles, {"theme": "mate"}, checks=(("len", 1),)),
            manager(chess.chess_payments, {"night_id": ref("night")}, checks=(("len", 1),)),
            manager(
                chess.chess_standings,
                {"night_id": ref("night")},
                save="standings",
                checks=(("0.points_bp", 10000),),
            ),
            manager(
                chess.chess_position,
                {"night_id": ref("night")},
                save="position",
                checks=(("games", 1),),
            ),
            manager(
                chess.chess_members_due,
                {"at": "2027-12-01T00:00:00Z", "within_days": "60"},
                save="due",
                checks=(("len", 2),),
            ),
            manager(
                chess.chess_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("games", 1),),
            ),
            viewer(
                chess.chess_quote,
                {
                    "rating": "1600",
                    "opponent_rating": "1500",
                    "score_bp": "10000",
                    "games_played": "0",
                },
                save="quote",
                checks=(("delta", 14),),
            ),
        ],
    )


def test_rating_edges_and_refusals(store: Store) -> None:
    assert chess.expected_score_bp(1_501, 1_500) == 5_100
    assert chess.expected_score_bp(1_500, 1_501) == 4_900
    assert chess.expected_score_bp(1_550, 1_500) == 5_700
    assert chess.expected_score_bp(1_700, 1_500) == 7_600
    assert chess.expected_score_bp(1_800, 1_500) == 8_500
    assert chess.elo_delta(1_600, 1_600, 10_000, 100) == 10
    assert chess.elo_delta(1_600, 1_600, 0, 100) == -10
    assert chess.elo_delta(2_500, 2_500, 10_000, 100) == 5
    assert chess.rating_band(1_200) == "class_d"
    assert chess.rating_band(1_400) == "class_c"
    assert chess.rating_band(1_600) == "class_b"
    assert chess.rating_band(1_800) == "class_a"
    assert chess.rating_band(2_000) == "expert"
    assert chess.puzzle_delta(1_400, 1_200, False) == -19
    assert chess.time_control_class(3, 2) == "blitz"
    assert chess.time_control_class(60, 0) == "classical"
    with pytest.raises(ValidationError, match="rating must sit"):
        chess.expected_score_bp(99, 1_500)
    with pytest.raises(ValidationError, match="boards must be positive"):
        chess.night_capacity(0)
    night = _night(store)
    player = _player(store, "solo@example.org")
    with pytest.raises(ValidationError, match="board must sit"):
        chess.record_game(
            store,
            int(night["id"]),
            int(player["id"]),
            int(_player(store, "other@example.org")["id"]),
            9,
            "english",
            "draw",
            20,
            "2027-01-15T20:00:00Z",
        )
    with pytest.raises(ValidationError, match="within_days"):
        chess.members_due(store, JAN, 366)
