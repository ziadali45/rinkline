"""Rugby club: scoring kinds, conversions, bonus points, cards."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import rugby_club as rug
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-16T15:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int, int]:
    pitch = rug.add_pitch(store, "PCH-1", "Main pitch", "grass")
    home = rug.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = rug.add_team(store, "AWY", "Awayford", "Andy Away")
    home_player = rug.add_player(
        store, "PLR-1", "Winger Wren", "wren@example.org", int(home["id"]), "wing"
    )
    away_player = rug.add_player(
        store, "PLR-2", "Flyhalf Fay", "fay@example.org", int(away["id"]), "fly_half"
    )
    match = rug.schedule_match(
        store, int(pitch["id"]), int(home["id"]), int(away["id"]), START, "member"
    )
    assert match["fee_cents"] == 1_200
    rug.start_match(store, int(match["id"]))
    return (
        int(match["id"]),
        int(home["id"]),
        int(away["id"]),
        int(home_player["id"]),
        int(away_player["id"]),
    )


def _score(
    store: Store,
    match_id: int,
    team_id: int,
    player_id: int,
    kind: str,
    minute: int,
) -> dict[str, object]:
    return rug.record_score(
        store,
        match_id,
        team_id,
        player_id,
        kind,
        minute,
        f"2027-01-16T15:{minute:02d}:00Z" if minute < 60 else "2027-01-16T16:20:00Z",
    )


def test_scoring_values_and_try_kinds() -> None:
    assert rug.score_points("try") == 5
    assert rug.score_points("conversion") == 2
    assert rug.score_points("penalty") == 3
    assert rug.score_points("drop_goal") == 3
    assert rug.score_points("penalty_try") == 7
    with pytest.raises(ValidationError, match="kind must"):
        rug.score_points("field_goal")
    assert rug.is_try("try")
    assert rug.is_try("penalty_try")
    assert not rug.is_try("conversion")


def test_league_points_with_both_bonuses() -> None:
    assert rug.league_points(24, 10, 4) == (5, 1, 0)  # win plus try bonus
    assert rug.league_points(10, 24, 1) == (0, 0, 0)
    assert rug.league_points(17, 17, 2) == (2, 0, 0)  # draw
    # A four-try defeat inside seven banks both bonuses.
    assert rug.league_points(26, 31, 4) == (2, 1, 1)
    assert rug.league_points(20, 27, 3) == (1, 0, 1)  # losing bonus only
    assert rug.league_points(20, 28, 3) == (0, 0, 0)  # eight points: nothing
    with pytest.raises(ValidationError, match="cannot be negative"):
        rug.league_points(-1, 0, 0)


def test_sin_bin_and_conversion_window() -> None:
    assert rug.sin_bin_return_minute(25) == 35
    assert rug.sin_bin_return_minute(75) == 85
    with pytest.raises(ValidationError, match="card minute"):
        rug.sin_bin_return_minute(81)
    assert rug.conversion_window_ok(25, 25)
    assert rug.conversion_window_ok(25, 26)
    assert not rug.conversion_window_ok(25, 27)
    assert not rug.conversion_window_ok(25, 24)


def test_fees_refund_and_quote() -> None:
    assert rug.match_fee_cents("guest") == 1_800
    with pytest.raises(ValidationError, match="member_kind"):
        rug.match_fee_cents("pro")
    assert rug.cancellation_refund_cents(1_200, START, "2026-12-30T15:00:00Z") == 1_080
    assert rug.quote_rugby(3, "junior") == {
        "try_bonus_at": 4,
        "tries_to_bonus": 1,
        "sin_bin_minutes": 10,
        "fee_cents": 600,
    }


def test_scores_restate_totals_and_credit_scorer(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    first = _score(store, match_id, home_id, home_player, "try", 10)
    assert (first["home_points"], first["home_tries"]) == (5, 1)
    second = _score(store, match_id, home_id, home_player, "conversion", 11)
    assert second["home_points"] == 7
    third = _score(store, match_id, away_id, away_player, "penalty", 20)
    assert (third["home_points"], third["away_points"]) == (7, 3)
    assert store.get("rug_players", home_player)["tries"] == 1
    position = rug.match_position(store, match_id)
    assert position["scores_by_kind"]["try"] == 1
    assert position["scores_recorded"] == 3


def test_conversion_rules_are_enforced(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    with pytest.raises(ValidationError, match="follows a try"):
        _score(store, match_id, home_id, home_player, "conversion", 5)
    _score(store, match_id, home_id, home_player, "try", 10)
    with pytest.raises(ValidationError, match="try-scoring team"):
        _score(store, match_id, away_id, away_player, "conversion", 11)
    with pytest.raises(ValidationError, match="within a minute"):
        _score(store, match_id, home_id, home_player, "conversion", 13)
    _score(store, match_id, home_id, home_player, "conversion", 11)
    # A penalty try carries seven and no conversion follows it.
    _score(store, match_id, away_id, away_player, "penalty_try", 30)
    with pytest.raises(ValidationError, match="follows a try"):
        _score(store, match_id, away_id, away_player, "conversion", 31)
    with pytest.raises(ValidationError, match="backwards"):
        _score(store, match_id, home_id, home_player, "penalty", 25)
    with pytest.raises(ValidationError, match="scoring team"):
        _score(store, match_id, home_id, away_player, "penalty", 40)


def test_finish_settles_bonus_points(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    minute = 5
    for _ in range(4):
        _score(store, match_id, home_id, home_player, "try", minute)
        _score(store, match_id, home_id, home_player, "conversion", minute + 1)
        minute += 10
    _score(store, match_id, away_id, away_player, "try", 50)
    _score(store, match_id, away_id, away_player, "conversion", 51)
    _score(store, match_id, away_id, away_player, "penalty", 60)
    finished = rug.finish_match(store, match_id)
    assert (finished["home_points"], finished["away_points"]) == (28, 10)
    assert finished["home_league_points"] == 5
    assert finished["home_try_bonus"] == 1
    assert finished["away_league_points"] == 0
    assert store.get("rug_matches", match_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        rug.finish_match(store, match_id)
    table = rug.league_table(store, 2)
    assert table[0]["code"] == "HOM"
    assert table[0]["league_points"] == 5
    assert table[0]["points_difference"] == 18


def test_card_cancel_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    ball = rug.add_ball(store, "BAL-1", 5, "wet_weather")
    assert ball["size"] == 5
    match_id, home_id, _away_id, home_player, _away_player = _match(store)
    card = rug.record_card(store, match_id, home_player, 25, "high tackle", "2027-01-16T15:25:00Z")
    assert card["return_minute"] == 35
    pitch = rug.add_pitch(store, "PCH-9", "Spare pitch", "hybrid")
    booked = rug.schedule_match(store, int(pitch["id"]), home_id, int(_away_id), START, "guest")
    cancelled = rug.cancel_match(store, int(booked["id"]), "2026-12-30T15:00:00Z")
    assert cancelled["refund_cents"] == 1_620
    summary = rug.rugby_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["cards"] == 1
    team = rug.team_position(store, home_id)
    assert team["played"] == 0  # nothing finished yet
    player = rug.player_position(store, home_player)
    assert player["cards"] == 1
    with pytest.raises(ValidationError, match="limit"):
        rug.league_table(store, 0)
    require_permission(ctx_factory("viewer").actor, "rugby quote")
    require_permission(ctx_factory("operator").actor, "rugby score")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "rugby players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["rugby quote"].handler(
        ctx_factory("viewer"), {"home_tries": "2", "member_kind": "member"}
    )
    assert quote["tries_to_bonus"] == 2


def test_conversion_try_rates_and_margin_band() -> None:
    assert rug.conversion_success_bp(3, 4) == 7_500
    assert rug.conversion_success_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="conversions made"):
        rug.conversion_success_bp(5, 4)
    assert rug.try_rate_bp(8, 2) == 40_000
    assert rug.try_rate_bp(0, 0) == 0
    assert rug.margin_band(24, 10) == "win"
    assert rug.margin_band(17, 17) == "draw"
    assert rug.margin_band(20, 27) == "losing_bonus"
    assert rug.margin_band(20, 28) == "defeat"


def test_recent_scores_listing(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    _score(store, match_id, home_id, home_player, "try", 10)
    _score(store, match_id, home_id, home_player, "conversion", 11)
    _score(store, match_id, away_id, away_player, "penalty", 21)
    recent = rug.recent_scores(store, 2)
    assert [row["kind"] for row in recent] == ["penalty", "conversion"]
    assert recent[0]["points"] == 3
    with pytest.raises(ValidationError, match="limit"):
        rug.recent_scores(store, 101)


def test_void_latest_score_restates_totals(store: Store) -> None:
    match_id, home_id, _away_id, home_player, _away_player = _match(store)
    try_row = _score(store, match_id, home_id, home_player, "try", 10)
    conversion = _score(store, match_id, home_id, home_player, "conversion", 11)
    with pytest.raises(ConflictError, match="latest"):
        rug.void_score(store, int(str(try_row["id"])))
    voided = rug.void_score(store, int(str(conversion["id"])))
    assert voided["home_points"] == 5
    voided_try = rug.void_score(store, int(str(try_row["id"])))
    assert voided_try["home_points"] == 0
    assert voided_try["home_tries"] == 0
    assert store.get("rug_players", home_player)["tries"] == 0


def test_scores_by_kind_and_cli_surface(store: Store, ctx_factory: Ctx) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    _score(store, match_id, home_id, home_player, "try", 10)
    _score(store, match_id, home_id, home_player, "conversion", 11)
    _score(store, match_id, away_id, away_player, "penalty", 20)
    grouped = rug.scores_by_kind(store)
    assert grouped["by_kind"]["try"] == 1
    assert grouped["points_by_kind"] == {
        "try": 5,
        "conversion": 2,
        "penalty": 3,
        "drop_goal": 0,
        "penalty_try": 0,
    }
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["rugby catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["score_points"]["penalty_try"] == 7
    kinds = COMMANDS["rugby kinds"].handler(ctx_factory("manager"), {})
    assert kinds["by_kind"]["conversion"] == 1
    table = COMMANDS["rugby table"].handler(ctx_factory("manager"), {"limit": "2"})
    assert {row["code"] for row in table} == {"HOM", "AWY"}


def test_scoring_share_and_points_per_match() -> None:
    assert rug.scoring_share_bp(20, 28) == 7_142
    assert rug.scoring_share_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="kind points"):
        rug.scoring_share_bp(30, 28)
    assert rug.points_per_match_bp(48, 2) == 240_000
    assert rug.points_per_match_bp(0, 0) == 0


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    pitch = COMMANDS["rugby pitch-add"].handler(
        ctx_factory("operator"),
        {"code": "PCH-CLI", "name": "CLI pitch", "surface": "hybrid"},
    )
    sidelined = COMMANDS["rugby pitch-sideline"].handler(
        ctx_factory("operator"), {"id": str(pitch["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    returned = COMMANDS["rugby pitch-return"].handler(
        ctx_factory("operator"), {"id": str(pitch["id"])}
    )
    assert returned["status"] == "in_service"
    team = COMMANDS["rugby team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI RFC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["rugby player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "CLI-1",
            "name": "Cli",
            "email": "cli@example.org",
            "team_id": str(team["id"]),
            "position": "wing",
        },
    )
    assert player["position"] == "wing"
    suspended = COMMANDS["rugby team-suspend"].handler(
        ctx_factory("operator"), {"id": str(team["id"])}
    )
    assert suspended["status"] == "suspended"
    ball = COMMANDS["rugby ball-add"].handler(
        ctx_factory("operator"), {"code": "BAL-CLI", "size": "5", "grip": "standard"}
    )
    retired = COMMANDS["rugby ball-retire"].handler(
        ctx_factory("operator"), {"id": str(ball["id"])}
    )
    assert retired["status"] == "retired"


def test_kick_points_try_share_and_surfaces(store: Store) -> None:
    assert rug.kick_points(3, 2, 1) == 15
    assert rug.kick_points(0, 0, 0) == 0
    with pytest.raises(ValidationError, match="kick counts"):
        rug.kick_points(-1, 0, 0)
    assert rug.try_share_bp(4, 28) == 7_142
    _match(store)
    assert rug.matches_by_surface(store) == {
        "by_surface": {"grass": 1, "hybrid": 0, "artificial": 0}
    }


def test_cli_surfaces_and_kinds(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    surfaces = COMMANDS["rugby surfaces"].handler(ctx_factory("manager"), {})
    assert surfaces == {"by_surface": {"grass": 0, "hybrid": 0, "artificial": 0}}
    kinds = COMMANDS["rugby kinds"].handler(ctx_factory("manager"), {})
    assert kinds["cards"] == 0
    assert kinds["points_by_kind"]["try"] == 0


def test_card_rate() -> None:
    assert rug.card_rate_bp(1, 2) == 5_000
    assert rug.card_rate_bp(0, 0) == 0
    with pytest.raises(ValidationError, match="cards"):
        rug.card_rate_bp(-1, 2)


def test_summary_window_counts(store: Store) -> None:
    match_id, home_id, _away_id, home_player, _away_player = _match(store)
    _score(store, match_id, home_id, home_player, "try", 12)
    summary = rug.rugby_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["scores"] == 1
    assert summary["scores_by_kind"]["try"] == 1


def test_match_and_team_positions(store: Store) -> None:
    match_id, home_id, _away_id, home_player, _away_player = _match(store)
    _score(store, match_id, home_id, home_player, "try", 9)
    _score(store, match_id, home_id, home_player, "conversion", 10)
    position = rug.match_position(store, match_id)
    assert position["match"]["home_points"] == 7
    assert position["scores_recorded"] == 2
    team = rug.team_position(store, home_id)
    assert team["played"] == 0
    assert team["points_for"] == 0
    player = rug.player_position(store, home_player)
    assert player["tries"] == 1


def test_cli_quote_try_bonus(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["rugby quote"].handler(
        ctx_factory("viewer"), {"home_tries": "3", "member_kind": "member"}
    )
    assert quote["try_bonus_at"] == 4
    assert quote["tries_to_bonus"] == 1
    assert quote["sin_bin_minutes"] == 10


def test_catalogue_names_no_people(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    catalogue = COMMANDS["rugby catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["pitch_surfaces"] == ["grass", "hybrid", "artificial"]
    assert catalogue["score_points"]["try"] == 5
    assert "email" not in str(catalogue)
