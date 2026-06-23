"""Go club: ranks, handicap, komi, coordinates, ko, results."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import go_club as go
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-18T19:15:00Z"


def _match(store: Store, black_rank: str = "5k", white_rank: str = "1d") -> tuple[int, int, int]:
    board = go.add_board(store, "BD-1", "Match goban", 19, "kaya")
    black = go.add_player(store, "PLR-1", "Black Bea", "bea@example.org", black_rank)
    white = go.add_player(store, "PLR-2", "White Wes", "wes@example.org", white_rank)
    match = go.schedule_match(
        store,
        int(board["id"]),
        int(black["id"]),
        int(white["id"]),
        START,
        "member",
        60,
        5,
        30,
    )
    return int(match["id"]), int(black["id"]), int(white["id"])


def test_rank_values_and_handicap_stones() -> None:
    assert go.rank_value("30k") == -30
    assert go.rank_value("1k") == -1
    assert go.rank_value("1d") == 1
    assert go.rank_value("9D") == 9
    with pytest.raises(ValidationError, match="rank must look"):
        go.rank_value("pro")
    with pytest.raises(ValidationError, match="kyu ranks"):
        go.rank_value("31k")
    with pytest.raises(ValidationError, match="dan ranks"):
        go.rank_value("10d")
    # One rank apart is an even game; the 1k-to-1d step is two.
    assert go.handicap_stones("5k", "4k") == 0
    assert go.handicap_stones("1k", "1d") == 2
    assert go.handicap_stones("5k", "1d") == 6
    assert go.handicap_stones("20k", "9d") == 9  # capped
    assert go.handicap_stones("1d", "5k") == 0  # black is stronger


def test_komi_first_colour_and_thinking_time() -> None:
    assert go.komi_half_points(0) == 13
    assert go.komi_half_points(4) == 1
    with pytest.raises(ValidationError, match="handicap stones"):
        go.komi_half_points(10)
    assert go.first_colour(0) == "black"
    assert go.first_colour(3) == "white"
    assert go.thinking_seconds(60, 5, 30) == 3_750
    assert go.thinking_seconds(0, 0, 0) == 0
    with pytest.raises(ValidationError, match="period length"):
        go.thinking_seconds(60, 5, 0)


def test_coordinates_skip_the_letter_i() -> None:
    assert go.parse_coordinate("A1", 19) == (0, 0)
    assert go.parse_coordinate("Q16", 19) == (15, 15)
    assert go.parse_coordinate("T19", 19) == (18, 18)
    assert go.parse_coordinate("j10", 13) == (8, 9)
    with pytest.raises(ValidationError, match="column"):
        go.parse_coordinate("I10", 19)
    with pytest.raises(ValidationError, match="off a 9 board"):
        go.parse_coordinate("K1", 9)
    with pytest.raises(ValidationError, match="row must sit"):
        go.parse_coordinate("A20", 19)
    with pytest.raises(ValidationError, match="board_size"):
        go.parse_coordinate("A1", 12)
    assert go.coordinate_name(15, 15, 19) == "Q16"
    with pytest.raises(ValidationError, match="off the board"):
        go.coordinate_name(19, 0, 19)


def test_half_point_scoring_and_winner() -> None:
    assert go.score_half_points(40, 5) == 90
    assert go.score_half_points(40, 5, 13) == 103
    assert go.winner_by_score(103, 90) == ("black", 13)
    assert go.winner_by_score(90, 103) == ("white", 13)
    with pytest.raises(ValidationError, match="komi breaks"):
        go.winner_by_score(90, 90)
    with pytest.raises(ValidationError, match="cannot be negative"):
        go.score_half_points(-1, 0)


def test_fees_refund_and_quote() -> None:
    assert go.match_fee_cents("guest") == 1_100
    with pytest.raises(ValidationError, match="member_kind"):
        go.match_fee_cents("pro")
    refund = go.cancellation_refund_cents(700, START, "2027-01-09T19:00:00Z")
    assert refund == 630
    assert go.quote_go("5k", "1d", "member") == {
        "handicap_stones": 6,
        "komi_half_points": 1,
        "first_colour": "white",
        "fee_cents": 700,
    }
    assert go.quote_go("2k", "1k", "junior")["komi_half_points"] == 13


def test_handicap_match_moves_alternate_from_white(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store)
    match = store.get("go_matches", match_id)
    assert match["handicap_stones"] == 6
    assert match["komi_half_points"] == 1
    assert match["fee_cents"] == 700
    started = go.start_match(store, match_id)
    assert started["first_colour"] == "white"
    with pytest.raises(ValidationError, match="belongs to white"):
        go.record_move(store, match_id, "black", "Q16", 0, "2027-01-18T19:05:00Z")
    first = go.record_move(store, match_id, "white", "Q16", 0, "2027-01-18T19:05:00Z")
    assert (first["move_number"], first["column"], first["row"]) == (1, 15, 15)
    go.record_move(store, match_id, "black", "D4", 0, "2027-01-18T19:06:00Z")
    position = go.match_position(store, match_id)
    assert position["moves_recorded"] == 2
    assert position["last_move"] == "D4"
    assert position["thinking_seconds_each"] == 3_750


def test_ko_recapture_is_refused(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store, "1k", "1k")
    go.start_match(store, match_id)
    go.record_move(store, match_id, "black", "B2", 1, "2027-01-18T19:05:00Z")
    with pytest.raises(ValidationError, match="ko"):
        go.record_move(store, match_id, "white", "B2", 1, "2027-01-18T19:06:00Z")
    # Playing elsewhere first makes the recapture legal again.
    go.record_move(store, match_id, "white", "Q16", 0, "2027-01-18T19:06:00Z")
    go.record_move(store, match_id, "black", "D4", 0, "2027-01-18T19:07:00Z")
    recapture = go.record_move(store, match_id, "white", "B2", 1, "2027-01-18T19:08:00Z")
    assert recapture["captures"] == 1
    position = go.match_position(store, match_id)
    assert position["captures"] == {"black": 1, "white": 1}


def test_scored_result_closes_match_and_credits_winner(store: Store) -> None:
    match_id, black_id, white_id = _match(store, "1k", "1k")
    go.start_match(store, match_id)
    # Black 45 territory + 5 prisoners = 100 half-points; white
    # 42 + 3 plus 13 komi half-points = 103, white by 1.5.
    with pytest.raises(ValidationError, match="gives the game to white"):
        go.record_result(store, match_id, "score", 45, 42, 5, 3, "black", "2027-01-18T22:00:00Z")
    result = go.record_result(
        store, match_id, "score", 45, 42, 5, 3, "white", "2027-01-18T22:00:00Z"
    )
    assert result["black_half_points"] == 100
    assert result["white_half_points"] == 103
    assert result["margin_half_points"] == 3
    assert result["winner_id"] == white_id
    assert store.get("go_matches", match_id)["status"] == "finished"
    assert store.get("go_players", white_id)["wins"] == 1
    assert store.get("go_players", black_id)["wins"] == 0
    with pytest.raises(ConflictError, match="finished"):
        go.record_result(
            store, match_id, "resignation", 0, 0, 0, 0, "black", "2027-01-18T22:05:00Z"
        )


def test_resignation_cancel_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    stones = go.add_stone_set(store, "ST-1", "slate_shell", 221)
    assert stones["diameter_tenths_mm"] == 221
    match_id, black_id, _white_id = _match(store)
    go.start_match(store, match_id)
    result = go.record_result(
        store, match_id, "resignation", 0, 0, 0, 0, "black", "2027-01-18T20:00:00Z"
    )
    assert result["margin_half_points"] == 0
    assert store.get("go_players", black_id)["wins"] == 1
    board = go.add_board(store, "BD-9", "Spare goban", 13, "bamboo")
    player = go.add_player(store, "PLR-8", "Jo", "jo@example.org", "10k")
    opponent = go.add_player(store, "PLR-7", "Sam", "sam@example.org", "9k")
    booked = go.schedule_match(
        store, int(board["id"]), int(player["id"]), int(opponent["id"]), START, "guest", 30, 0, 0
    )
    cancelled = go.cancel_match(store, int(booked["id"]), "2027-01-09T19:00:00Z")
    assert cancelled["refund_cents"] == 990
    summary = go.go_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["matches_finished"] == 1
    assert summary["results_by_kind"]["resignation"] == 1
    assert summary["boards_by_size"] == {"9": 0, "13": 1, "19": 1}
    ladder = go.ladder(store, 2)
    assert ladder[0]["wins"] == 1
    with pytest.raises(ValidationError, match="limit"):
        go.ladder(store, 0)
    require_permission(ctx_factory("viewer").actor, "go quote")
    require_permission(ctx_factory("operator").actor, "go move")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "go players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["go quote"].handler(
        ctx_factory("viewer"),
        {"black_rank": "5k", "white_rank": "1d", "member_kind": "member"},
    )
    assert quote["handicap_stones"] == 6


def test_handicap_placement_and_result_text() -> None:
    assert go.handicap_placement(0, 19) == ()
    assert go.handicap_placement(2, 19) == ("D4", "Q4")
    assert go.handicap_placement(5, 19)[-1] == "K10"
    assert go.handicap_placement(4, 9) == ("C3", "G3", "G7", "C7")
    assert len(go.handicap_placement(9, 13)) == 9
    with pytest.raises(ValidationError, match="board_size"):
        go.handicap_placement(2, 12)
    assert go.result_text("score", "black", 3) == "B+1.5"
    assert go.result_text("score", "white", 14) == "W+7"
    assert go.result_text("resignation", "white", 0) == "W+R"
    assert go.result_text("timeout", "black", 0) == "B+T"
    assert go.result_text("forfeit", "white", 0) == "W+F"
    with pytest.raises(ValidationError, match="kind must"):
        go.result_text("draw", "black", 0)


def test_recent_results_and_board_position(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store, "1k", "1k")
    go.start_match(store, match_id)
    go.record_result(store, match_id, "score", 45, 42, 5, 3, "white", "2027-01-18T22:00:00Z")
    recent = go.recent_results(store, 5)
    assert recent == [
        {
            "match_id": match_id,
            "kind": "score",
            "result": "W+1.5",
            "recorded_at": "2027-01-18T22:00:00Z",
        }
    ]
    board = store.get("go_boards", 1)
    position = go.board_position(store, int(board["id"]))
    assert position["matches_by_status"]["finished"] == 1
    assert position["handicap_matches"] == 0
    player = go.player_position(store, _white_id)
    assert player["matches_finished"] == 1
    assert player["wins"] == 1
    with pytest.raises(ValidationError, match="limit"):
        go.recent_results(store, 0)


def test_void_latest_move_only(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store, "1k", "1k")
    go.start_match(store, match_id)
    first = go.record_move(store, match_id, "black", "Q16", 0, "2027-01-18T19:05:00Z")
    second = go.record_move(store, match_id, "white", "D4", 0, "2027-01-18T19:06:00Z")
    with pytest.raises(ConflictError, match="latest"):
        go.void_move(store, int(first["id"]))
    voided = go.void_move(store, int(second["id"]))
    assert voided["status"] == "void"
    replayed = go.record_move(store, match_id, "white", "D16", 0, "2027-01-18T19:07:00Z")
    assert replayed["move_number"] == 2
    with pytest.raises(ConflictError, match="void"):
        go.void_move(store, int(second["id"]))


def test_results_by_winner_and_cli_surface(store: Store, ctx_factory: Ctx) -> None:
    match_id, _black_id, _white_id = _match(store, "1k", "1k")
    go.start_match(store, match_id)
    go.record_result(store, match_id, "score", 45, 42, 5, 3, "white", "2027-01-18T22:00:00Z")
    grouped = go.results_by_winner(store)
    assert grouped["by_winner"] == {"black": 0, "white": 1}
    assert grouped["by_kind"]["score"] == 1
    assert grouped["margin_half_points"] == 3
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["go catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["board_sizes"] == [9, 13, 19]
    boards = COMMANDS["go boards"].handler(ctx_factory("manager"), {})
    assert [row["code"] for row in boards] == ["BD-1"]
    winners = COMMANDS["go winners"].handler(ctx_factory("manager"), {})
    assert winners["by_winner"]["white"] == 1
    recent = COMMANDS["go recent-results"].handler(ctx_factory("manager"), {"limit": "5"})
    assert recent[0]["result"] == "W+1.5"


def test_territory_share_and_prisoner_swing() -> None:
    assert go.territory_share_bp(361, 19) == 10_000
    assert go.territory_share_bp(0, 19) == 0
    assert go.territory_share_bp(40, 19) == 1_108
    with pytest.raises(ValidationError, match="intersections"):
        go.territory_share_bp(362, 19)
    assert go.prisoner_swing(7, 3) == 4
    assert go.prisoner_swing(3, 7) == -4


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    board = COMMANDS["go board-add"].handler(
        ctx_factory("operator"),
        {"code": "BD-CLI", "name": "CLI goban", "board_size": "13", "wood": "bamboo"},
    )
    assert board["board_size"] == 13
    sidelined = COMMANDS["go board-sideline"].handler(
        ctx_factory("operator"), {"id": str(board["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    returned = COMMANDS["go board-return"].handler(
        ctx_factory("operator"), {"id": str(board["id"])}
    )
    assert returned["status"] == "in_service"
    player = COMMANDS["go player-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI-1", "name": "Cli", "email": "cli@example.org", "rank": "3k"},
    )
    suspended = COMMANDS["go player-suspend"].handler(
        ctx_factory("operator"), {"id": str(player["id"])}
    )
    assert suspended["status"] == "suspended"
    reinstated = COMMANDS["go player-reinstate"].handler(
        ctx_factory("operator"), {"id": str(player["id"])}
    )
    assert reinstated["status"] == "active"
    retired = COMMANDS["go board-retire"].handler(ctx_factory("operator"), {"id": str(board["id"])})
    assert retired["status"] == "retired"


def test_rank_gap_text_margin_band_and_sizes(store: Store) -> None:
    assert go.rank_gap_text("1k", "1k") == "even game, komi to white"
    assert go.rank_gap_text("5k", "1k") == "4 handicap stones to black"
    assert go.score_margin_band(1) == "half_point"
    assert go.score_margin_band(10) == "close"
    assert go.score_margin_band(40) == "clear"
    assert go.score_margin_band(41) == "landslide"
    _match(store, "1k", "1k")
    assert go.matches_by_board_size(store) == {"by_board_size": {"9": 0, "13": 0, "19": 1}}


def test_cli_sizes_and_winners(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    sizes = COMMANDS["go sizes"].handler(ctx_factory("manager"), {})
    assert sizes == {"by_board_size": {"9": 0, "13": 0, "19": 0}}
    winners = COMMANDS["go winners"].handler(ctx_factory("manager"), {})
    assert winners["by_winner"] == {"black": 0, "white": 0}
    assert winners["margin_half_points"] == 0


def test_clock_share() -> None:
    assert go.clock_share_bp(1_800, 60) == 5_000
    assert go.clock_share_bp(7_200, 60) == 10_000
    assert go.clock_share_bp(0, 0) == 0
    assert go.clock_share_bp(10, 0) == 10_000


def test_summary_window_counts(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store, "2k", "2k")
    go.start_match(store, match_id)
    go.record_move(store, match_id, "black", "Q16", 0, "2027-01-18T19:20:00Z")
    summary = go.go_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["moves"] == 1
    assert summary["players_active"] == 2
    assert summary["fees_cents"] == 700


def test_match_position_captures(store: Store) -> None:
    match_id, _black_id, _white_id = _match(store, "3k", "1k")
    go.start_match(store, match_id)
    go.record_move(store, match_id, "white", "D4", 0, "2027-01-18T19:20:00Z")
    go.record_move(store, match_id, "black", "Q16", 2, "2027-01-18T19:21:00Z")
    position = go.match_position(store, match_id)
    assert position["moves_recorded"] == 2
    assert position["captures"] == {"black": 2, "white": 0}
    assert position["last_move"] == "Q16"
    ladder = go.ladder(store, 2)
    assert {row["code"] for row in ladder} == {"PLR-1", "PLR-2"}


def test_cli_quote_handicap_pairing(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["go quote"].handler(
        ctx_factory("viewer"),
        {"black_rank": "5k", "white_rank": "1k", "member_kind": "member"},
    )
    assert quote["handicap_stones"] == 4
    assert quote["komi_half_points"] == 1
    assert quote["first_colour"] == "white"
    assert quote["fee_cents"] == 700


def test_catalogue_names_no_people(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["go catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["board_woods"] == ["kaya", "shin_kaya", "bamboo", "plastic"]
    assert catalogue["result_kinds"] == ["score", "resignation", "timeout", "forfeit"]
    assert "email" not in str(catalogue)
