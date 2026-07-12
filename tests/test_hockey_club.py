"""Hockey club: cards, penalty corners, quarters."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import hockey_club as hoc
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2026, 12, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-16T15:00:00Z"


def _match(store: Store) -> tuple[int, int, int, int, int]:
    pitch = hoc.add_pitch(store, "PCH-1", "Main pitch", "water_based")
    home = hoc.add_team(store, "HOM", "Harbour", "Hattie Home")
    away = hoc.add_team(store, "AWY", "Awayford", "Andy Away")
    home_player = hoc.add_player(
        store, "PLR-1", "Forward Fay", "fay@example.org", int(home["id"]), "forward"
    )
    away_player = hoc.add_player(
        store, "PLR-2", "Midfield Mia", "mia@example.org", int(away["id"]), "midfielder"
    )
    match = hoc.schedule_match(
        store, int(pitch["id"]), START, "member", int(home["id"]), int(away["id"])
    )
    assert match["fee_cents"] == 1_100
    hoc.start_match(store, int(match["id"]))
    match_id = int(match["id"])
    home_id, away_id = int(home["id"]), int(away["id"])
    return match_id, home_id, away_id, int(home_player["id"]), int(away_player["id"])


def _goal(
    store: Store, match_id: int, team_id: int, scorer_id: int, kind: str, minute: int
) -> dict[str, object]:
    return hoc.record_goal(
        store, match_id, team_id, kind, scorer_id, minute, f"2027-01-16T15:{minute:02d}:00Z"
    )


def test_card_return_minutes() -> None:
    assert hoc.card_return_minute("green", 10) == 12
    assert hoc.card_return_minute("yellow", 10) == 15
    assert hoc.card_return_minute("red", 10) == 60
    assert hoc.card_return_minute("yellow", 58) == 60  # capped at the hooter
    assert hoc.card_return_minute("green", 59) == 60
    with pytest.raises(ValidationError, match="kind must"):
        hoc.card_return_minute("blue", 10)
    with pytest.raises(ValidationError, match="card minute"):
        hoc.card_return_minute("green", 60)
    assert hoc.suspension_minutes(2, 1) == 9
    assert hoc.quarter_of(0) == 1
    assert hoc.quarter_of(15) == 2
    assert hoc.quarter_of(59) == 4
    with pytest.raises(ValidationError, match="minute sits"):
        hoc.quarter_of(60)


def test_league_points_fees_refund_quote() -> None:
    assert hoc.league_points(3, 1) == 3
    assert hoc.league_points(2, 2) == 1
    assert hoc.league_points(0, 2) == 0
    assert hoc.match_fee_cents("guest") == 1_600
    # 288 hours of notice is the top tier: 90% of 1100.
    assert hoc.cancellation_refund_cents(1_100, START, "2027-01-04T15:00:00Z") == 990
    # 144 hours is the middle tier: 50% of 1600.
    assert hoc.cancellation_refund_cents(1_600, START, "2027-01-10T15:00:00Z") == 800
    assert hoc.quote_hockey(2, 1, "member") == {
        "suspension_minutes": 9,
        "green_card_minutes": 2,
        "yellow_card_minutes": 5,
        "quarters": 4,
        "fee_cents": 1_100,
    }


def test_goals_corners_and_finish(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    first = _goal(store, match_id, home_id, home_player, "field_goal", 5)
    assert (first["home_goals"], first["quarter"]) == (1, 1)
    _goal(store, match_id, away_id, away_player, "penalty_corner", 20)
    third = _goal(store, match_id, home_id, home_player, "penalty_stroke", 40)
    assert (third["home_goals"], third["away_goals"]) == (2, 1)
    assert store.get("hoc_players", home_player)["goals"] == 2
    hoc.record_corner(store, match_id, home_id, 39, "goal", "2027-01-16T15:39:00Z")
    hoc.record_corner(store, match_id, home_id, 44, "no_goal", "2027-01-16T15:44:00Z")
    hoc.record_corner(store, match_id, away_id, 50, "no_goal", "2027-01-16T15:50:00Z")
    team = hoc.team_position(store, home_id)
    assert team["penalty_corners"] == 2
    assert team["penalty_corners_converted"] == 1
    assert team["penalty_corner_bp"] == 5_000
    finished = hoc.finish_match(store, match_id)
    assert finished["home_league_points"] == 3
    assert finished["away_league_points"] == 0
    table = hoc.league_table(store, 2)
    assert table[0]["code"] == "HOM"
    assert table[0]["goal_difference"] == 1
    position = hoc.match_position(store, match_id)
    assert position["goals_by_kind"] == {
        "field_goal": 1,
        "penalty_corner": 1,
        "penalty_stroke": 1,
    }
    assert position["penalty_corners"] == 3


def test_second_yellow_must_be_red(store: Store) -> None:
    match_id, _home_id, _away_id, home_player, away_player = _match(store)
    yellow = hoc.record_card(
        store, match_id, home_player, "yellow", 10, "stick tackle", "2027-01-16T15:10:00Z"
    )
    assert yellow["return_minute"] == 15
    with pytest.raises(ValidationError, match="second yellow"):
        hoc.record_card(
            store, match_id, home_player, "yellow", 30, "dissent", "2027-01-16T15:30:00Z"
        )
    red = hoc.record_card(
        store, match_id, home_player, "red", 30, "dissent", "2027-01-16T15:30:00Z"
    )
    assert red["return_minute"] == 60
    with pytest.raises(ValidationError, match="sent-off"):
        hoc.record_card(store, match_id, home_player, "green", 40, "late", "2027-01-16T15:40:00Z")
    green = hoc.record_card(
        store, match_id, away_player, "green", 12, "obstruction", "2027-01-16T15:12:00Z"
    )
    assert green["return_minute"] == 14
    player = hoc.player_position(store, home_player)
    assert player["cards_by_kind"] == {"green": 0, "yellow": 1, "red": 1}


def test_goal_rules_and_void(store: Store) -> None:
    match_id, home_id, away_id, home_player, away_player = _match(store)
    first = _goal(store, match_id, home_id, home_player, "field_goal", 5)
    with pytest.raises(ValidationError, match="backwards"):
        _goal(store, match_id, away_id, away_player, "field_goal", 4)
    with pytest.raises(ValidationError, match="scoring team"):
        _goal(store, match_id, home_id, away_player, "field_goal", 9)
    second = _goal(store, match_id, away_id, away_player, "field_goal", 20)
    with pytest.raises(ConflictError, match="latest"):
        hoc.void_goal(store, int(str(first["id"])))
    voided = hoc.void_goal(store, int(str(second["id"])))
    assert (voided["home_goals"], voided["away_goals"]) == (1, 0)
    assert store.get("hoc_players", away_player)["goals"] == 0
    recent = hoc.recent_goals(store, 5)
    assert [row["kind"] for row in recent] == ["field_goal"]
    with pytest.raises(ValidationError, match="limit"):
        hoc.recent_goals(store, 81)


def test_summary_cancel_permissions_rates(store: Store, ctx_factory: Ctx) -> None:
    stick = hoc.add_stick(store, "STK-1", 92, "low_bow")
    assert stick["length_cm"] == 92
    match_id, home_id, away_id, home_player, _away_player = _match(store)
    _goal(store, match_id, home_id, home_player, "penalty_corner", 22)
    pitch = hoc.add_pitch(store, "PCH-9", "Spare pitch", "sand_dressed")
    booked = hoc.schedule_match(store, int(pitch["id"]), START, "guest", home_id, away_id)
    cancelled = hoc.cancel_match(store, int(booked["id"]), "2027-01-10T15:00:00Z")
    assert cancelled["refund_cents"] == 800
    summary = hoc.hockey_summary(store, JAN, FEB)
    assert summary["matches"] == 2
    assert summary["goals"] == 1
    assert summary["goals_by_kind"]["penalty_corner"] == 1
    assert hoc.matches_by_surface(store) == {
        "by_surface": {"water_based": 1, "sand_dressed": 1, "sand_filled": 0}
    }
    assert hoc.goals_by_kind(store)["corners_by_outcome"] == {"goal": 0, "no_goal": 0}
    assert hoc.penalty_corner_bp(1, 4) == 2_500
    assert hoc.corner_goal_share_bp(1, 4) == 2_500
    assert hoc.strike_rate_bp(6, 2) == 30_000
    assert hoc.card_rate_bp(3, 2) == 15_000
    assert hoc.scorer_share_bp(2, 4) == 5_000
    assert hoc.result_band(2, 0) == "shutout_win"
    assert hoc.result_band(0, 0) == "goalless_draw"
    assert hoc.result_band(1, 1) == "draw"
    assert hoc.result_band(0, 2) == "defeat"
    require_permission(ctx_factory("viewer").actor, "hockey quote")
    require_permission(ctx_factory("operator").actor, "hockey corner")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "hockey players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["hockey quote"].handler(
        ctx_factory("viewer"),
        {"green_cards": "2", "yellow_cards": "1", "member_kind": "member"},
    )
    assert quote["suspension_minutes"] == 9
    catalogue = COMMANDS["hockey catalogue"].handler(ctx_factory("viewer"), {})
    assert catalogue["card_kinds"] == ["green", "yellow", "red"]
    assert "email" not in str(catalogue)
    kinds = COMMANDS["hockey kinds"].handler(ctx_factory("manager"), {})
    assert kinds["goals_by_kind"]["penalty_corner"] == 1


def test_cli_registration_and_transitions(ctx_factory: Ctx) -> None:
    from rinkline.cli_registry import COMMANDS

    pitch = COMMANDS["hockey pitch-add"].handler(
        ctx_factory("operator"),
        {"code": "PCH-CLI", "name": "CLI pitch", "surface": "sand_filled"},
    )
    sidelined = COMMANDS["hockey pitch-sideline"].handler(
        ctx_factory("operator"), {"id": str(pitch["id"])}
    )
    assert sidelined["status"] == "out_of_service"
    team = COMMANDS["hockey team-add"].handler(
        ctx_factory("operator"),
        {"code": "CLI", "name": "CLI HC", "captain_name": "Cli Captain"},
    )
    player = COMMANDS["hockey player-add"].handler(
        ctx_factory("operator"),
        {
            "code": "HOC-CLI-1",
            "name": "Hockey Cli",
            "email": "hockey-cli@example.org",
            "team_id": str(team["id"]),
            "position": "goalkeeper",
        },
    )
    assert player["position"] == "goalkeeper"
    stick = COMMANDS["hockey stick-add"].handler(
        ctx_factory("operator"), {"code": "STK-CLI", "length_cm": "95", "bow": "pro_bow"}
    )
    retired = COMMANDS["hockey stick-retire"].handler(
        ctx_factory("operator"), {"id": str(stick["id"])}
    )
    assert retired["status"] == "retired"
