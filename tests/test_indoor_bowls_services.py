"""Indoor bowls: ends, league points, rink fees, coaching (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import indoor_bowls as bowls
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Store
from test_indoor_bowls_domain import _match, _team

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_players_coaching_and_sets(store: Store) -> None:
    team = _team(store, "HOME")
    player = store.create(
        "bowls_players",
        {
            "name": "Player Pam",
            "email": "pam@example.org",
            "team_id": team["id"],
            "handicap": 3,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    coaching = bowls.book_coaching(
        store,
        int(player["id"]),
        "Coach Cole",
        "2027-01-20T18:00:00Z",
        "2027-01-20T19:00:00Z",
        4,
    )
    assert coaching["fee_cents"] == 750
    assert coaching["minutes"] == 60
    held = bowls.hold_coaching(store, int(coaching["id"]))
    assert held["status"] == "held"
    position = bowls.player_position(store, int(player["id"]))
    assert position["adjusted_12_shots"] == 15
    assert position["coaching_fees_cents"] == 750
    bowl_set = store.create(
        "bowls_sets",
        {
            "code": "SET-1",
            "owner_name": "Player Pam",
            "weight_grams": 1_400,
            "bias": "mid",
            "size": 4,
        },
    )
    assert bowls.loan_set(store, int(bowl_set["id"]))["status"] == "on_loan"
    assert bowls.return_set(store, int(bowl_set["id"]))["status"] == "available"
    with pytest.raises(ValidationError, match="legal band"):
        store.create(
            "bowls_sets",
            {
                "code": "SET-2",
                "owner_name": "Player Pam",
                "weight_grams": 900,
                "bias": "mid",
                "size": 4,
            },
        )


def test_abandon_matches_due_and_summary(store: Store) -> None:
    match = _match(store, ends_planned=18)
    due = bowls.matches_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["home_code"] == "HOME"
    assert due[0]["days_left"] == 15
    assert bowls.matches_due(store, JAN, 10) == []
    bowls.start_match(store, int(match["id"]))
    abandoned = bowls.abandon_match(store, int(match["id"]))
    assert abandoned["status"] == "abandoned"
    summary = bowls.bowls_summary(store, JAN, MAR)
    assert summary["matches"] == 1
    assert summary["matches_by_status"]["abandoned"] == 1
    assert summary["teams_by_division"]["premier"] == 2
    assert summary["rinks_by_surface"]["carpet"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "bowls quote")
    require_permission(ctx_factory("operator").actor, "bowls schedule")
    require_permission(ctx_factory("operator").actor, "bowls end-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "bowls players")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "bowls team-position")
    require_permission(ctx_factory("manager").actor, "bowls summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = bowls.bowls_catalogue(ctx_factory("viewer"), {})
    assert "premier" in catalogue["divisions"]
    rink = bowls.bowls_rink_add(
        manager, {"code": "RINK-9", "name": "Rink Nine", "surface": "carpet", "length_m": "37"}
    )
    home = bowls.bowls_team_add(
        manager,
        {
            "code": "HOME",
            "name": "Home Team",
            "division": "premier",
            "captain_name": "Captain Cal",
            "captain_email": "home@example.org",
        },
    )
    away = bowls.bowls_team_add(
        manager,
        {
            "code": "AWAY",
            "name": "Away Team",
            "division": "premier",
            "captain_name": "Captain Kim",
            "captain_email": "away@example.org",
        },
    )
    player = bowls.bowls_player_add(
        manager,
        {
            "name": "Player Pam",
            "email": "pam@example.org",
            "team_id": str(home["id"]),
            "handicap": "3",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    match = bowls.bowls_schedule(
        operator,
        {
            "rink_id": str(rink["id"]),
            "home_team_id": str(home["id"]),
            "away_team_id": str(away["id"]),
            "starts_at": "2027-01-16T14:00:00Z",
            "ends_at": "2027-01-16T16:00:00Z",
            "ends_planned": "2",
        },
    )
    assert match["fee_cents"] == 4_800
    assert bowls.bowls_match_start(operator, {"match_id": str(match["id"])})["status"] == "in_play"
    first = bowls.bowls_end_record(
        operator,
        {
            "match_id": str(match["id"]),
            "home_shots": "3",
            "away_shots": "1",
            "recorded_at": "2027-01-16T14:20:00Z",
        },
    )
    assert first["winner"] == "home"
    bowls.bowls_end_record(
        operator,
        {
            "match_id": str(match["id"]),
            "home_shots": "1",
            "away_shots": "2",
            "recorded_at": "2027-01-16T14:40:00Z",
        },
    )
    finished = bowls.bowls_match_finish(operator, {"match_id": str(match["id"])})
    assert finished["home_points"] == 2
    bowl_set = bowls.bowls_set_add(
        manager,
        {
            "code": "SET-9",
            "owner_name": "Player Pam",
            "weight_grams": "1400",
            "bias": "mid",
            "size": "4",
        },
    )
    assert bowls.bowls_set_loan(operator, {"set_id": str(bowl_set["id"])})["status"] == "on_loan"
    assert (
        bowls.bowls_set_return(operator, {"set_id": str(bowl_set["id"])})["status"] == "available"
    )
    coaching = bowls.bowls_coaching_book(
        operator,
        {
            "player_id": str(player["id"]),
            "coach_name": "Coach Cole",
            "starts_at": "2027-01-20T18:00:00Z",
            "ends_at": "2027-01-20T19:00:00Z",
            "players": "4",
        },
    )
    assert coaching["fee_cents"] == 750
    assert (
        bowls.bowls_coaching_hold(operator, {"coaching_id": str(coaching["id"])})["status"]
        == "held"
    )
    assert len(bowls.bowls_rinks(manager, {"surface": "carpet"})) == 1
    assert len(bowls.bowls_teams(manager, {"division": "premier"})) == 2
    assert len(bowls.bowls_players(manager, {"team_id": str(home["id"])})) == 1
    assert len(bowls.bowls_matches(manager, {"rink_id": str(rink["id"])})) == 1
    assert len(bowls.bowls_ends(manager, {"match_id": str(match["id"])})) == 2
    assert len(bowls.bowls_sets(manager, {"bias": "mid"})) == 1
    assert len(bowls.bowls_coaching(manager, {"status": "held"})) == 1
    assert (
        bowls.bowls_matches_due(manager, {"at": "2027-01-01T09:00:00Z", "within_days": "90"}) == []
    )
    match_pos = bowls.bowls_match_position(manager, {"match_id": str(match["id"])})
    assert match_pos["home_shots"] == 4
    team_pos = bowls.bowls_team_position(manager, {"team_id": str(home["id"])})
    assert team_pos["points"] == 2
    player_pos = bowls.bowls_player_position(manager, {"player_id": str(player["id"])})
    assert player_pos["coaching_fees_cents"] == 750
    summary = bowls.bowls_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["ends"] == 2
    quote = bowls.bowls_quote(
        ctx_factory("viewer"),
        {
            "division": "premier",
            "minutes": "120",
            "home_shots": "18",
            "away_shots": "12",
            "players": "4",
        },
    )
    assert quote["rink_fee_cents"] == 4_800
    second = bowls.bowls_schedule(
        operator,
        {
            "rink_id": str(rink["id"]),
            "home_team_id": str(home["id"]),
            "away_team_id": str(away["id"]),
            "starts_at": "2027-01-23T14:00:00Z",
            "ends_at": "2027-01-23T16:00:00Z",
            "ends_planned": "18",
        },
    )
    bowls.bowls_match_start(operator, {"match_id": str(second["id"])})
    abandoned = bowls.bowls_match_abandon(operator, {"match_id": str(second["id"])})
    assert abandoned["status"] == "abandoned"
