"""Backgammon club: pips, cube, gammon kinds, Crawford."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import backgammon_club as bg
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-18T19:30:00Z"
OPENING = "24:2,13:5,8:3,6:5"


def _match(store: Store, target: int = 5) -> tuple[int, int, int]:
    board = bg.add_board(store, "BD-1", "Match board", "leather")
    player = bg.add_player(store, "PLR-1", "Cube Cara", "cara@example.org", 1_650)
    opponent = bg.add_player(store, "PLR-2", "Drop Dan", "dan@example.org", 1_520)
    match = bg.schedule_match(
        store, int(board["id"]), int(player["id"]), int(opponent["id"]), START, "member", target
    )
    assert match["fee_cents"] == 600
    bg.start_match(store, int(match["id"]))
    return int(match["id"]), int(player["id"]), int(opponent["id"])


def test_cube_ladder_and_doubling() -> None:
    assert bg.cube_ok(1)
    assert bg.cube_ok(64)
    assert not bg.cube_ok(3)
    assert bg.doubled_cube(1) == 2
    assert bg.doubled_cube(32) == 64
    with pytest.raises(ValidationError, match="already at 64"):
        bg.doubled_cube(64)
    with pytest.raises(ValidationError, match="cube value"):
        bg.doubled_cube(3)


def test_game_points_and_kind_from_loser_checkers() -> None:
    assert bg.game_points("single", 4) == 4
    assert bg.game_points("gammon", 4) == 8
    assert bg.game_points("backgammon", 2) == 6
    with pytest.raises(ValidationError, match="kind must"):
        bg.game_points("double", 2)
    assert bg.kind_for(1, 0, 0) == "single"
    assert bg.kind_for(15, 0, 0) == "single"
    assert bg.kind_for(0, 0, 0) == "gammon"
    assert bg.kind_for(0, 1, 0) == "backgammon"
    assert bg.kind_for(0, 0, 2) == "backgammon"
    with pytest.raises(ValidationError, match="fifteen"):
        bg.kind_for(16, 0, 0)


def test_pip_count_from_position_spelling() -> None:
    assert bg.opening_pip_count() == 167
    assert bg.pip_count(OPENING) == 167
    assert bg.pip_count("bar:1,6:5,5:3,4:3,3:2,off:1") == 25 + 30 + 15 + 12 + 6
    assert bg.pip_count("1:15") == 15
    assert bg.parse_position("off:15") == {0: 15}
    with pytest.raises(ValidationError, match="15 checkers"):
        bg.pip_count("24:2,13:5")
    with pytest.raises(ValidationError, match="named twice"):
        bg.pip_count("6:5,6:5,5:5")
    with pytest.raises(ValidationError, match="point must"):
        bg.pip_count("25:15")
    with pytest.raises(ValidationError, match="look like"):
        bg.pip_count("six-five")


def test_dice_moves_and_crawford_line() -> None:
    assert bg.dice_moves(3, 5) == (3, 5)
    assert bg.dice_moves(4, 4) == (4, 4, 4, 4)
    with pytest.raises(ValidationError, match="dice show"):
        bg.dice_moves(0, 6)
    assert bg.is_crawford(4, 2, 5)
    assert bg.is_crawford(2, 4, 5)
    assert not bg.is_crawford(3, 2, 5)
    assert not bg.is_crawford(0, 0, 5)


def test_fees_refund_and_quote() -> None:
    assert bg.match_fee_cents("guest") == 1_000
    with pytest.raises(ValidationError, match="member_kind"):
        bg.match_fee_cents("pro")
    assert bg.cancellation_refund_cents(600, START, "2027-01-09T19:00:00Z") == 540
    assert bg.quote_backgammon(7, "junior") == {
        "target_points": 7,
        "crawford_at": 6,
        "opening_pip_count": 167,
        "fee_cents": 350,
    }
    with pytest.raises(ValidationError, match="target_points"):
        bg.quote_backgammon(26, "member")


def test_roll_records_pips_and_moves(store: Store) -> None:
    match_id, player_id, _opponent_id = _match(store)
    roll = bg.record_roll(store, match_id, player_id, 6, 6, OPENING, "2027-01-18T19:05:00Z")
    assert roll["moves"] == 4
    assert roll["pip_count"] == 167
    outsider = bg.add_player(store, "PLR-9", "Watching Wes", "wes@example.org", 1_400)
    with pytest.raises(ValidationError, match="only the two match players"):
        bg.record_roll(store, match_id, int(outsider["id"]), 3, 1, OPENING, "2027-01-18T19:06:00Z")
    position = bg.player_position(store, player_id)
    assert position["rolls"] == 1


def test_cube_offer_taken_and_dropped(store: Store) -> None:
    match_id, _player_id, _opponent_id = _match(store)
    taken = bg.offer_cube(store, match_id, 2, 1)
    assert taken["doubled_cube"] == 4
    assert taken["playing_for"] == 4
    assert taken["drop_points"] == 0
    dropped = bg.offer_cube(store, match_id, 2, 0)
    assert dropped["playing_for"] == 2
    assert dropped["drop_points"] == 2
    with pytest.raises(ValidationError, match="taken is"):
        bg.offer_cube(store, match_id, 2, 2)


def test_games_score_and_close_the_match(store: Store) -> None:
    match_id, player_id, opponent_id = _match(store, target=5)
    first = bg.record_game(store, match_id, player_id, 2, 0, 0, 0, "2027-01-18T19:40:00Z")
    assert first["kind"] == "gammon"
    assert first["points"] == 4
    assert (first["player_points"], first["match_closed"]) == (4, 0)
    # Player is one short of the target: Crawford, cube dead.
    position = bg.match_position(store, match_id)
    assert position["next_is_crawford"] == 1
    assert position["points_to_target"] == {"player": 1, "opponent": 5}
    with pytest.raises(ValidationError, match="Crawford"):
        bg.record_game(store, match_id, opponent_id, 2, 3, 0, 0, "2027-01-18T20:10:00Z")
    with pytest.raises(ConflictError, match="Crawford"):
        bg.offer_cube(store, match_id, 1, 1)
    second = bg.record_game(store, match_id, opponent_id, 1, 3, 0, 0, "2027-01-18T20:10:00Z")
    assert second["crawford"] == 1
    assert second["points"] == 1
    # Crawford played; doubling is live again and a backgammon
    # at cube 2 overshoots the target and closes the match.
    third = bg.record_game(store, match_id, player_id, 2, 0, 1, 0, "2027-01-18T20:45:00Z")
    assert third["kind"] == "backgammon"
    assert third["points"] == 6
    assert third["match_closed"] == 1
    assert store.get("bg_matches", match_id)["status"] == "finished"
    assert store.get("bg_players", player_id)["matches_won"] == 1
    with pytest.raises(ConflictError, match="finished"):
        bg.record_game(store, match_id, player_id, 1, 3, 0, 0, "2027-01-18T21:00:00Z")


def test_cancel_summary_leaderboard_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    dice = bg.add_dice(store, "DICE-1", 1, 159)
    assert dice["precision"] == 1
    match_id, player_id, _opponent_id = _match(store, target=3)
    bg.record_game(store, match_id, player_id, 2, 0, 0, 0, "2027-01-18T19:40:00Z")
    board = bg.add_board(store, "BD-9", "Spare board", "cork")
    player = bg.add_player(store, "PLR-8", "Jo", "jo@example.org", 1_500)
    opponent = bg.add_player(store, "PLR-7", "Sam", "sam@example.org", 1_500)
    booked = bg.schedule_match(
        store, int(board["id"]), int(player["id"]), int(opponent["id"]), START, "guest", 5
    )
    cancelled = bg.cancel_match(store, int(booked["id"]), "2027-01-09T19:00:00Z")
    assert cancelled["refund_cents"] == 900
    summary = bg.backgammon_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["matches_finished"] == 1
    assert summary["games_by_kind"] == {"single": 0, "gammon": 1, "backgammon": 0}
    board_position = bg.board_position(store, int(board["id"]))
    assert board_position["matches_by_status"]["cancelled"] == 1
    leaders = bg.leaderboard(store, 1)
    assert leaders[0]["matches_won"] == 1
    with pytest.raises(ValidationError, match="limit"):
        bg.leaderboard(store, 101)
    require_permission(ctx_factory("viewer").actor, "backgammon quote")
    require_permission(ctx_factory("operator").actor, "backgammon game")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "backgammon players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["backgammon quote"].handler(
        ctx_factory("viewer"), {"target_points": "7", "member_kind": "member"}
    )
    assert quote["crawford_at"] == 6


def test_made_points_prime_and_race_lead() -> None:
    assert bg.made_points(OPENING) == (24, 13, 8, 6)
    assert bg.prime_length(OPENING) == 1
    assert bg.prime_length("6:2,5:2,4:2,3:2,2:2,1:2,off:3") == 6
    assert bg.prime_length("bar:2,13:5,8:3,6:5") == 1
    assert bg.race_lead(120, 167) == 47
    assert bg.race_lead(167, 120) == -47
    with pytest.raises(ValidationError, match="negative"):
        bg.race_lead(-1, 10)


def test_recent_games_listing(store: Store) -> None:
    match_id, player_id, opponent_id = _match(store, target=9)
    bg.record_game(store, match_id, player_id, 1, 3, 0, 0, "2027-01-18T19:40:00Z")
    bg.record_game(store, match_id, opponent_id, 2, 0, 0, 0, "2027-01-18T20:10:00Z")
    recent = bg.recent_games(store, 1)
    assert recent[0]["kind"] == "gammon"
    assert recent[0]["points"] == 4
    assert recent[0]["winner_id"] == opponent_id
    both = bg.recent_games(store, 10)
    assert [row["game_number"] for row in both] == [2, 1]
    with pytest.raises(ValidationError, match="limit"):
        bg.recent_games(store, 0)


def test_void_roll_correction(store: Store) -> None:
    match_id, player_id, _opponent_id = _match(store)
    roll = bg.record_roll(store, match_id, player_id, 3, 1, OPENING, "2027-01-18T19:05:00Z")
    voided = bg.void_roll(store, int(roll["id"]))
    assert voided["status"] == "void"
    assert bg.player_position(store, player_id)["rolls"] == 0
    with pytest.raises(ConflictError, match="void"):
        bg.void_roll(store, int(roll["id"]))


def test_games_by_cube_and_cli_surface(store: Store, ctx_factory: Ctx) -> None:
    match_id, player_id, opponent_id = _match(store, target=9)
    bg.record_game(store, match_id, player_id, 1, 3, 0, 0, "2027-01-18T19:40:00Z")
    bg.record_game(store, match_id, opponent_id, 2, 0, 0, 0, "2027-01-18T20:10:00Z")
    grouped = bg.games_by_cube(store)
    assert grouped["by_cube"]["1"] == 1
    assert grouped["by_cube"]["2"] == 1
    assert grouped["by_cube"]["64"] == 0
    assert grouped["points_scored"] == 5
    assert grouped["crawford_games"] == 0
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["backgammon catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["cube_values"] == [1, 2, 4, 8, 16, 32, 64]
    cubes = COMMANDS["backgammon cubes"].handler(ctx_factory("manager"), {})
    assert cubes["by_kind"] == {"single": 1, "gammon": 1, "backgammon": 0}
    recent = COMMANDS["backgammon recent-games"].handler(ctx_factory("manager"), {"limit": "1"})
    assert recent[0]["kind"] == "gammon"


def test_blots_and_anchors() -> None:
    assert bg.blot_count(OPENING) == 0
    assert bg.blot_count("24:1,13:5,8:3,6:5,bar:1") == 1
    assert bg.anchor_points(OPENING) == (24,)
    assert bg.anchor_points("24:2,23:2,13:5,6:5,off:1") == (24, 23)
    assert bg.anchor_points("6:5,5:5,4:5") == ()


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    board = COMMANDS["backgammon board-add"].handler(
        ctx_factory("operator"),
        {"code": "BD-CLI", "name": "CLI board", "material": "cork"},
    )
    sidelined = COMMANDS["backgammon board-sideline"].handler(
        ctx_factory("operator"), {"id": str(board["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    returned = COMMANDS["backgammon board-return"].handler(
        ctx_factory("operator"), {"id": str(board["id"])}
    )
    assert returned["status"] == "in_service"
    player = COMMANDS["backgammon player-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI-1", "name": "Cli", "email": "cli@example.org", "rating": "1600"},
    )
    assert player["rating"] == 1_600
    suspended = COMMANDS["backgammon player-suspend"].handler(
        ctx_factory("operator"), {"id": str(player["id"])}
    )
    assert suspended["status"] == "suspended"
    dice = COMMANDS["backgammon dice-add"].handler(
        ctx_factory("operator"),
        {"code": "DICE-CLI", "precision": "1", "diameter_tenths_mm": "159"},
    )
    retired = COMMANDS["backgammon dice-retire"].handler(
        ctx_factory("operator"), {"id": str(dice["id"])}
    )
    assert retired["status"] == "retired"


def test_bearoff_share_cube_dead_and_targets(store: Store) -> None:
    assert bg.bearoff_share_bp(0) == 0
    assert bg.bearoff_share_bp(15) == 10_000
    assert bg.bearoff_share_bp(3) == 2_000
    with pytest.raises(ValidationError, match="borne off"):
        bg.bearoff_share_bp(16)
    assert bg.cube_dead(9, 8, 3) is True
    assert bg.cube_dead(9, 9, 3) is True
    assert bg.cube_dead(9, 4, 3) is False
    _match(store, target=9)
    grouped = bg.matches_by_target(store)
    assert grouped["by_target"]["9"] == 1
    assert grouped["by_status"]["playing"] == 1


def test_cli_targets_and_cubes(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    targets = COMMANDS["backgammon targets"].handler(ctx_factory("manager"), {})
    assert targets["by_target"]["25"] == 0
    assert targets["by_status"]["finished"] == 0
    cubes = COMMANDS["backgammon cubes"].handler(ctx_factory("manager"), {})
    assert cubes["points_scored"] == 0
    assert cubes["crawford_games"] == 0


def test_gammon_share() -> None:
    assert bg.gammon_share_bp(1, 4) == 2_500
    assert bg.gammon_share_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="gammons"):
        bg.gammon_share_bp(5, 4)


def test_summary_window_counts(store: Store) -> None:
    match_id, player_id, _opponent_id = _match(store, target=7)
    bg.record_roll(store, match_id, player_id, 6, 1, OPENING, "2027-01-18T19:35:00Z")
    summary = bg.backgammon_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["rolls"] == 1
    assert summary["players_active"] == 2
    assert summary["fees_cents"] == 600


def test_match_position_and_leaderboard(store: Store) -> None:
    match_id, player_id, _opponent_id = _match(store, target=5)
    bg.record_game(store, match_id, player_id, 1, 0, 0, 0, "2027-01-18T19:50:00Z")
    position = bg.match_position(store, match_id)
    assert position["games_recorded"] == 1
    assert position["match"]["player_points"] == 2
    board = bg.leaderboard(store, 2)
    assert {row["code"] for row in board} == {"PLR-1", "PLR-2"}
    player = bg.player_position(store, player_id)
    assert player["matches"] == 1
    assert player["games_won"] == 1


def test_cli_quote_match_length(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["backgammon quote"].handler(
        ctx_factory("viewer"), {"target_points": "9", "member_kind": "member"}
    )
    assert quote["opening_pip_count"] == 167
    assert quote["crawford_at"] == 8
    assert quote["fee_cents"] == 600


def test_catalogue_names_no_people(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["backgammon catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["game_kinds"] == ["single", "gammon", "backgammon"]
    assert catalogue["cube_values"] == [1, 2, 4, 8, 16, 32, 64]
    assert "email" not in str(catalogue)
