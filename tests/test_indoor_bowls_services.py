"""Indoor bowls: ends, league points, rink fees, coaching (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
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
    run_cli_surface(
        ctx_factory,
        "indoor bowls",
        [
            viewer(
                bowls.bowls_catalogue,
                {},
                save="catalogue",
                checks=(("contains:divisions", "premier"),),
            ),
            manager(
                bowls.bowls_rink_add,
                {"code": "RINK-9", "name": "Rink Nine", "surface": "carpet", "length_m": "37"},
                save="rink",
            ),
            manager(
                bowls.bowls_team_add,
                {
                    "code": "HOME",
                    "name": "Home Team",
                    "division": "premier",
                    "captain_name": "Captain Cal",
                    "captain_email": "home@example.org",
                },
                save="home",
            ),
            manager(
                bowls.bowls_team_add,
                {
                    "code": "AWAY",
                    "name": "Away Team",
                    "division": "premier",
                    "captain_name": "Captain Kim",
                    "captain_email": "away@example.org",
                },
                save="away",
            ),
            manager(
                bowls.bowls_player_add,
                {
                    "name": "Player Pam",
                    "email": "pam@example.org",
                    "team_id": ref("home"),
                    "handicap": "3",
                    "joined_at": "2026-09-01T09:00:00Z",
                },
                save="player",
            ),
            operator(
                bowls.bowls_schedule,
                {
                    "rink_id": ref("rink"),
                    "home_team_id": ref("home"),
                    "away_team_id": ref("away"),
                    "starts_at": "2027-01-16T14:00:00Z",
                    "ends_at": "2027-01-16T16:00:00Z",
                    "ends_planned": "2",
                },
                save="match",
                checks=(("fee_cents", 4800),),
            ),
            operator(
                bowls.bowls_match_start, {"match_id": ref("match")}, checks=(("status", "in_play"),)
            ),
            operator(
                bowls.bowls_end_record,
                {
                    "match_id": ref("match"),
                    "home_shots": "3",
                    "away_shots": "1",
                    "recorded_at": "2027-01-16T14:20:00Z",
                },
                save="first",
                checks=(("winner", "home"),),
            ),
            operator(
                bowls.bowls_end_record,
                {
                    "match_id": ref("match"),
                    "home_shots": "1",
                    "away_shots": "2",
                    "recorded_at": "2027-01-16T14:40:00Z",
                },
            ),
            operator(
                bowls.bowls_match_finish,
                {"match_id": ref("match")},
                save="finished",
                checks=(("home_points", 2),),
            ),
            manager(
                bowls.bowls_set_add,
                {
                    "code": "SET-9",
                    "owner_name": "Player Pam",
                    "weight_grams": "1400",
                    "bias": "mid",
                    "size": "4",
                },
                save="bowl_set",
            ),
            operator(
                bowls.bowls_set_loan, {"set_id": ref("bowl_set")}, checks=(("status", "on_loan"),)
            ),
            operator(
                bowls.bowls_set_return,
                {"set_id": ref("bowl_set")},
                checks=(("status", "available"),),
            ),
            operator(
                bowls.bowls_coaching_book,
                {
                    "player_id": ref("player"),
                    "coach_name": "Coach Cole",
                    "starts_at": "2027-01-20T18:00:00Z",
                    "ends_at": "2027-01-20T19:00:00Z",
                    "players": "4",
                },
                save="coaching",
                checks=(("fee_cents", 750),),
            ),
            operator(
                bowls.bowls_coaching_hold,
                {"coaching_id": ref("coaching")},
                checks=(("status", "held"),),
            ),
            manager(bowls.bowls_rinks, {"surface": "carpet"}, checks=(("len", 1),)),
            manager(bowls.bowls_teams, {"division": "premier"}, checks=(("len", 2),)),
            manager(bowls.bowls_players, {"team_id": ref("home")}, checks=(("len", 1),)),
            manager(bowls.bowls_matches, {"rink_id": ref("rink")}, checks=(("len", 1),)),
            manager(bowls.bowls_ends, {"match_id": ref("match")}, checks=(("len", 2),)),
            manager(bowls.bowls_sets, {"bias": "mid"}, checks=(("len", 1),)),
            manager(bowls.bowls_coaching, {"status": "held"}, checks=(("len", 1),)),
            manager(
                bowls.bowls_matches_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                checks=(("", []),),
            ),
            manager(
                bowls.bowls_match_position,
                {"match_id": ref("match")},
                save="match_pos",
                checks=(("home_shots", 4),),
            ),
            manager(
                bowls.bowls_team_position,
                {"team_id": ref("home")},
                save="team_pos",
                checks=(("points", 2),),
            ),
            manager(
                bowls.bowls_player_position,
                {"player_id": ref("player")},
                save="player_pos",
                checks=(("coaching_fees_cents", 750),),
            ),
            manager(
                bowls.bowls_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
                save="summary",
                checks=(("ends", 2),),
            ),
            viewer(
                bowls.bowls_quote,
                {
                    "division": "premier",
                    "minutes": "120",
                    "home_shots": "18",
                    "away_shots": "12",
                    "players": "4",
                },
                save="quote",
                checks=(("rink_fee_cents", 4800),),
            ),
            operator(
                bowls.bowls_schedule,
                {
                    "rink_id": ref("rink"),
                    "home_team_id": ref("home"),
                    "away_team_id": ref("away"),
                    "starts_at": "2027-01-23T14:00:00Z",
                    "ends_at": "2027-01-23T16:00:00Z",
                    "ends_planned": "18",
                },
                save="second",
            ),
            operator(bowls.bowls_match_start, {"match_id": ref("second")}),
            operator(
                bowls.bowls_match_abandon,
                {"match_id": ref("second")},
                save="abandoned",
                checks=(("status", "abandoned"),),
            ),
        ],
    )
