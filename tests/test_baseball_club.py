"""Baseball club: half-innings, walk-offs, mercy, ceilings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import baseball_club as bb
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-16T13:00:00Z"


def _game(store: Store, age_band: str = "senior") -> tuple[int, int, int, int]:
    diamond = bb.add_diamond(store, "DIA-1", "Main diamond", "grass")
    home = bb.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = bb.add_team(store, "AWY", "Awayford", "Andy Away")
    pitcher = bb.add_player(
        store, "PLR-1", "Pitcher Pip", "pip@example.org", int(home["id"]), "pitcher"
    )
    game = bb.schedule_game(
        store,
        int(diamond["id"]),
        int(home["id"]),
        int(away["id"]),
        START,
        "member",
        age_band,
    )
    assert game["fee_cents"] == 1_000
    bb.start_game(store, int(game["id"]))
    return int(game["id"]), int(home["id"]), int(away["id"]), int(pitcher["id"])


def _half(store: Store, game_id: int, runs: int, outs: int = 3) -> dict[str, object]:
    return bb.record_half(store, game_id, runs, runs + 1, outs, "2027-01-16T14:00:00Z")


def test_age_bands_innings_and_pitch_ceilings() -> None:
    assert bb.scheduled_innings("youth") == 6
    assert bb.scheduled_innings("junior") == 7
    assert bb.scheduled_innings("senior") == 9
    with pytest.raises(ValidationError, match="age_band"):
        bb.scheduled_innings("veteran")
    assert bb.pitch_limit("youth") == 75
    assert bb.pitches_left("junior", 90) == 5
    assert bb.pitches_left("junior", 120) == 0
    with pytest.raises(ValidationError, match="negative"):
        bb.pitches_left("senior", -1)


def test_half_labels_and_decided_games() -> None:
    assert bb.half_label(0) == (1, "top")
    assert bb.half_label(1) == (1, "bottom")
    assert bb.half_label(17) == (9, "bottom")
    assert bb.game_decided("senior", 9, "top", 5, 3) == "home_lead"
    assert bb.game_decided("senior", 9, "bottom", 6, 5) == "walk_off"
    assert bb.game_decided("senior", 9, "bottom", 3, 5) == "final"
    assert bb.game_decided("senior", 9, "bottom", 5, 5) is None  # extras
    assert bb.game_decided("senior", 5, "bottom", 12, 1) == "mercy"
    assert bb.game_decided("senior", 4, "bottom", 12, 1) is None
    assert bb.game_decided("youth", 4, "bottom", 0, 10) == "mercy"
    assert bb.game_decided("senior", 3, "bottom", 2, 1) is None


def test_exact_averages_and_pitch_count() -> None:
    assert bb.batting_average_thousandths(3, 10) == 300
    assert bb.batting_average_thousandths(1, 3) == 333
    assert bb.batting_average_thousandths(0, 0) == 0
    with pytest.raises(ValidationError, match="hits sit"):
        bb.batting_average_thousandths(4, 3)
    # Three earned runs over 27 outs is a 3.00 ERA.
    assert bb.era_hundredths(3, 27) == 300
    assert bb.era_hundredths(2, 18) == 300
    assert bb.era_hundredths(0, 0) == 0
    assert bb.count_after_pitch(3, 2, "ball") == (4, 2, "walk")
    assert bb.count_after_pitch(0, 2, "strike") == (0, 3, "strikeout")
    assert bb.count_after_pitch(1, 2, "foul") == (1, 2, "live")
    assert bb.count_after_pitch(1, 1, "foul") == (1, 2, "live")
    with pytest.raises(ValidationError, match="pitch must"):
        bb.count_after_pitch(0, 0, "balk")


def test_fees_refund_and_quote() -> None:
    assert bb.match_fee_cents("guest") == 1_500
    with pytest.raises(ValidationError, match="member_kind"):
        bb.match_fee_cents("pro")
    assert bb.cancellation_refund_cents(1_000, START, "2026-12-30T13:00:00Z") == 900
    assert bb.quote_baseball("junior", "junior") == {
        "scheduled_innings": 7,
        "pitch_limit": 95,
        "mercy_runs": 10,
        "mercy_after_inning": 5,
        "fee_cents": 500,
    }


def test_halves_alternate_and_home_lead_ends_it(store: Store) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store, "youth")
    first = _half(store, game_id, 2)  # top 1st, away scores
    assert (first["inning"], first["half"], first["away_runs"]) == (1, "top", 2)
    second = _half(store, game_id, 3)  # bottom 1st, home answers
    assert (second["inning"], second["half"], second["home_runs"]) == (1, "bottom", 3)
    with pytest.raises(ValidationError, match="three outs"):
        _half(store, game_id, 0, outs=2)
    for _ in range(9):
        _half(store, game_id, 0)
    # Top of the sixth done with home ahead: no bottom half.
    assert store.get("bb_games", game_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        _half(store, game_id, 0)
    position = bb.game_position(store, game_id)
    assert position["halves_recorded"] == 11


def test_walk_off_bottom_half_may_end_short(store: Store) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store, "youth")
    for _ in range(11):
        _half(store, game_id, 1 if _ == 0 else 0)
    # Bottom of the sixth, away leads 1-0; home scores two and
    # the game ends on the walk-off with one out recorded.
    walk_off = _half(store, game_id, 2, outs=1)
    assert walk_off["decided"] == "walk_off"
    assert (walk_off["home_runs"], walk_off["away_runs"]) == (2, 1)
    assert store.get("bb_games", game_id)["status"] == "finished"


def test_mercy_line_ends_a_blowout(store: Store) -> None:
    game_id, home_id, _away_id, _pitcher_id = _game(store)
    for index in range(9):
        _half(store, game_id, 6 if index == 1 else 0)
    mercy = _half(store, game_id, 5)  # bottom 5th, 11-0
    assert mercy["decided"] == "mercy"
    assert mercy["home_runs"] == 11
    team = bb.team_position(store, home_id)
    assert (team["played"], team["won"], team["run_difference"]) == (1, 1, 11)
    table = bb.standings(store, 2)
    assert table[0]["code"] == "HOM"


def test_batting_and_pitching_registers(store: Store) -> None:
    game_id, _home_id, _away_id, pitcher_id = _game(store, "junior")
    line = bb.record_at_bat(store, pitcher_id, 3, 10)
    assert line["batting_average_thousandths"] == 300
    line = bb.record_at_bat(store, pitcher_id, 0, 10)
    assert line["batting_average_thousandths"] == 150
    pitching = bb.record_pitching(store, game_id, pitcher_id, 95, 18, 2, "2027-01-16T16:00:00Z")
    assert pitching["era_hundredths"] == 300
    with pytest.raises(ValidationError, match="ceiling"):
        bb.record_pitching(store, game_id, pitcher_id, 96, 3, 0, "2027-01-16T16:30:00Z")
    player = bb.player_position(store, pitcher_id)
    assert player["pitches"] == 95
    assert player["batting_average_thousandths"] == 150


def test_cancel_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    bat = bb.add_bat(store, "BAT-1", 33, "wood")
    assert bat["length_inches"] == 33
    game_id, home_id, away_id, _pitcher_id = _game(store)
    _half(store, game_id, 1)
    diamond = bb.add_diamond(store, "DIA-9", "Spare diamond", "turf")
    booked = bb.schedule_game(store, int(diamond["id"]), home_id, away_id, START, "guest", "senior")
    cancelled = bb.cancel_game(store, int(booked["id"]), "2026-12-30T13:00:00Z")
    assert cancelled["refund_cents"] == 1_350
    summary = bb.baseball_summary(store, JAN, FEB)
    assert summary["games"] == 2
    assert summary["games_by_age_band"] == {"youth": 0, "junior": 0, "senior": 2}
    assert summary["runs"] == 1
    with pytest.raises(ValidationError, match="limit"):
        bb.standings(store, 0)
    require_permission(ctx_factory("viewer").actor, "baseball quote")
    require_permission(ctx_factory("operator").actor, "baseball half")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "baseball players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["baseball quote"].handler(
        ctx_factory("viewer"), {"age_band": "youth", "member_kind": "member"}
    )
    assert quote["pitch_limit"] == 75


def test_total_bases_slugging_and_win_percentage() -> None:
    assert bb.total_bases(2, 1, 1, 1) == 11
    assert bb.total_bases(0, 0, 0, 0) == 0
    with pytest.raises(ValidationError, match="negative"):
        bb.total_bases(-1, 0, 0, 0)
    assert bb.slugging_thousandths(11, 20) == 550
    assert bb.slugging_thousandths(0, 0) == 0
    assert bb.win_percentage_thousandths(3, 4) == 750
    assert bb.win_percentage_thousandths(0, 0) == 0
    with pytest.raises(ValidationError, match="wins sit"):
        bb.win_percentage_thousandths(5, 4)


def test_recent_games_listing(store: Store) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store)
    for index in range(9):
        _half(store, game_id, 6 if index == 1 else 0)
    _half(store, game_id, 5)
    recent = bb.recent_games(store, 5)
    assert len(recent) == 1
    assert recent[0]["game_id"] == game_id
    assert recent[0]["margin"] == 11
    with pytest.raises(ValidationError, match="limit"):
        bb.recent_games(store, 0)


def test_void_latest_half_reopens_decided_game(store: Store) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store, "youth")
    halves = []
    for _ in range(11):
        halves.append(_half(store, game_id, 1 if _ == 0 else 0))
    walk_off = _half(store, game_id, 2, outs=1)
    assert store.get("bb_games", game_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="latest"):
        bb.void_half(store, int(str(halves[0]["id"])))
    voided = bb.void_half(store, int(str(walk_off["id"])))
    assert voided["home_runs"] == 0
    assert store.get("bb_games", game_id)["status"] == "playing"
    replayed = _half(store, game_id, 1, outs=3)
    assert replayed["decided"] == ""  # level again: extra innings
    assert replayed["game_closed"] == 0


def test_runs_by_half_and_cli_surface(store: Store, ctx_factory: Ctx) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store)
    _half(store, game_id, 2)
    _half(store, game_id, 3)
    _half(store, game_id, 1)
    grouped = bb.runs_by_half(store)
    assert grouped["by_half"] == {"top": 3, "bottom": 3}
    assert grouped["hits_by_half"] == {"top": 5, "bottom": 4}
    assert grouped["games_by_age_band"]["senior"] == 1
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["baseball catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["scheduled_innings"] == {"youth": 6, "junior": 7, "senior": 9}
    runs = COMMANDS["baseball runs"].handler(ctx_factory("manager"), {})
    assert runs["by_half"]["top"] == 3
    standings = COMMANDS["baseball standings"].handler(ctx_factory("manager"), {"limit": "2"})
    assert {row["code"] for row in standings} == {"HOM", "AWY"}


def test_on_base_and_ops() -> None:
    # 30 hits, 10 walks, 2 hit-by-pitch, 100 at-bats, 3 sac flies.
    assert bb.on_base_thousandths(30, 10, 2, 100, 3) == 365
    assert bb.on_base_thousandths(0, 0, 0, 0, 0) == 0
    assert bb.ops_thousandths(365, 550) == 915
    with pytest.raises(ValidationError, match="negative"):
        bb.ops_thousandths(-1, 500)


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    diamond = COMMANDS["baseball diamond-add"].handler(
        ctx_factory("operator"),
        {"code": "DIA-CLI", "name": "CLI diamond", "surface": "turf"},
    )
    sidelined = COMMANDS["baseball diamond-sideline"].handler(
        ctx_factory("operator"), {"id": str(diamond["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    returned = COMMANDS["baseball diamond-return"].handler(
        ctx_factory("operator"), {"id": str(diamond["id"])}
    )
    assert returned["status"] == "in_service"
    team = COMMANDS["baseball team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI BC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["baseball player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "CLI-9",
            "name": "Cli",
            "email": "cli@example.org",
            "team_id": str(team["id"]),
            "position": "catcher",
        },
    )
    assert player["position"] == "catcher"
    suspended = COMMANDS["baseball team-suspend"].handler(
        ctx_factory("operator"), {"id": str(team["id"])}
    )
    assert suspended["status"] == "suspended"
    bat = COMMANDS["baseball bat-add"].handler(
        ctx_factory("operator"),
        {"code": "BAT-CLI", "length_inches": "33", "material": "alloy"},
    )
    retired = COMMANDS["baseball bat-retire"].handler(
        ctx_factory("operator"), {"id": str(bat["id"])}
    )
    assert retired["status"] == "retired"


def test_fielding_run_differential_and_surfaces(store: Store) -> None:
    assert bb.fielding_percentage_thousandths(90, 8, 2) == 980
    assert bb.fielding_percentage_thousandths(0, 0, 0) == 0
    assert bb.run_differential(7, 3) == 4
    assert bb.run_differential(3, 7) == -4
    _game(store)
    assert bb.games_by_surface(store) == {"by_surface": {"grass": 1, "dirt": 0, "turf": 0}}


def test_cli_surfaces_and_runs(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    surfaces = COMMANDS["baseball surfaces"].handler(ctx_factory("manager"), {})
    assert surfaces == {"by_surface": {"grass": 0, "dirt": 0, "turf": 0}}
    runs = COMMANDS["baseball runs"].handler(ctx_factory("manager"), {})
    assert runs["pitching_lines"] == 0
    assert runs["games_by_age_band"]["youth"] == 0


def test_strikeout_share() -> None:
    assert bb.strikeout_share_bp(9, 27) == 3_333
    assert bb.strikeout_share_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="strikeouts"):
        bb.strikeout_share_bp(28, 27)


def test_summary_window_counts(store: Store) -> None:
    game_id, _home_id, _away_id, _pitcher_id = _game(store, "junior")
    _half(store, game_id, 2)
    _half(store, game_id, 1)
    summary = bb.baseball_summary(store, JAN, FEB)
    assert summary["games"] == 1
    assert summary["halves"] == 2
    assert summary["runs"] == 3


def test_game_and_team_positions(store: Store) -> None:
    game_id, home_id, _away_id, pitcher_id = _game(store)
    _half(store, game_id, 2)
    _half(store, game_id, 3)
    position = bb.game_position(store, game_id)
    assert position["halves_recorded"] == 2
    assert position["game"]["home_runs"] == 3
    assert position["game"]["away_runs"] == 2
    team = bb.team_position(store, home_id)
    assert team["played"] == 0
    assert team["runs_for"] == 0
    player = bb.player_position(store, pitcher_id)
    assert player["player"]["team_id"] == home_id


def test_cli_quote_age_band(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["baseball quote"].handler(
        ctx_factory("viewer"), {"age_band": "youth", "member_kind": "member"}
    )
    assert quote["scheduled_innings"] == 6
    assert quote["pitch_limit"] == 75
    assert quote["mercy_after_inning"] == 4


def test_catalogue_names_no_people(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["baseball catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["diamond_surfaces"] == ["grass", "dirt", "turf"]
    assert catalogue["scheduled_innings"]["senior"] == 9
    assert "email" not in str(catalogue)
