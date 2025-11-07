"""Indoor bowls: ends, league points, rink fees, coaching."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import indoor_bowls as bowls
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _rink(store: Store, code: str = "RINK-1") -> Record:
    return store.create(
        "bowls_rinks",
        {"code": code, "name": f"Rink {code}", "surface": "carpet", "length_m": 37},
    )


def _team(store: Store, code: str, division: str = "premier") -> Record:
    return store.create(
        "bowls_teams",
        {
            "code": code,
            "name": f"Team {code}",
            "division": division,
            "captain_name": "Captain Cal",
            "captain_email": f"{code.lower()}@example.org",
        },
    )


def _match(store: Store, ends_planned: int = 4) -> Record:
    rink = _rink(store)
    home = _team(store, "HOME")
    away = _team(store, "AWAY")
    return bowls.schedule_match(
        store,
        int(rink["id"]),
        int(home["id"]),
        int(away["id"]),
        "2027-01-16T14:00:00Z",
        "2027-01-16T16:00:00Z",
        ends_planned,
    )


def test_scoring_points_fees_and_weights_exact() -> None:
    assert bowls.end_winner(3, 1) == "home"
    assert bowls.end_winner(0, 2) == "away"
    assert bowls.end_winner(2, 2) == "tied"
    assert bowls.shot_difference(18, 12) == 6
    assert bowls.shot_difference(9, 14) == -5
    assert bowls.match_points(18, 12, 11, 7) == (3, 0)
    assert bowls.match_points(12, 18, 11, 7) == (1, 2)
    assert bowls.match_points(15, 15, 9, 9) == (1, 1)
    assert bowls.match_points(15, 15, 10, 8) == (2, 1)
    assert bowls.handicap_adjusted(12, 3) == 15
    assert bowls.rink_fee_cents(120, "premier") == 4_800
    assert bowls.rink_fee_cents(120, "social") == 1_600
    assert bowls.coaching_fee_cents(60, 4) == 750
    assert bowls.match_minutes("2027-01-16T14:00:00Z", "2027-01-16T16:00:00Z") == 120
    assert bowls.bowl_weight_ok(1_400, "mid") is True
    assert bowls.bowl_weight_ok(900, "mid") is False
    assert bowls.ends_share_bp(11, 18) == 6_111
    assert bowls.grams_from_kg(Decimal("1.4")) == 1_400
    quote = bowls.quote_bowls("premier", 120, 18, 12, 4)
    assert quote["rink_fee_cents"] == 4_800
    assert quote["home_points"] == 3
    assert quote["coaching_fee_cents"] == 1_500
    with pytest.raises(ValidationError, match="home_shots"):
        bowls.end_winner(9, 0)
    with pytest.raises(ValidationError, match="division must be"):
        bowls.rink_fee_cents(60, "elite")
    with pytest.raises(ValidationError, match="bias must be"):
        bowls.bowl_weight_ok(1_400, "banana")


def test_schedule_fee_clashes_and_self_play(store: Store) -> None:
    rink = _rink(store)
    home = _team(store, "HOME")
    away = _team(store, "AWAY")
    third = _team(store, "THIRD", division="first")
    match = bowls.schedule_match(
        store,
        int(rink["id"]),
        int(home["id"]),
        int(away["id"]),
        "2027-01-16T14:00:00Z",
        "2027-01-16T16:00:00Z",
        18,
    )
    assert match["fee_cents"] == 4_800
    assert match["minutes"] == 120
    with pytest.raises(ConflictError, match="rink already hosts"):
        bowls.schedule_match(
            store,
            int(rink["id"]),
            int(third["id"]),
            int(away["id"]),
            "2027-01-16T15:00:00Z",
            "2027-01-16T17:00:00Z",
            18,
        )
    other_rink = _rink(store, code="RINK-2")
    with pytest.raises(ConflictError, match="already plays"):
        bowls.schedule_match(
            store,
            int(other_rink["id"]),
            int(home["id"]),
            int(third["id"]),
            "2027-01-16T15:00:00Z",
            "2027-01-16T17:00:00Z",
            18,
        )
    with pytest.raises(ValidationError, match="play itself"):
        bowls.schedule_match(
            store,
            int(other_rink["id"]),
            int(home["id"]),
            int(home["id"]),
            "2027-01-17T14:00:00Z",
            "2027-01-17T16:00:00Z",
            18,
        )


def test_ends_sequence_finish_and_points(store: Store) -> None:
    match = _match(store, ends_planned=4)
    started = bowls.start_match(store, int(match["id"]))
    assert started["status"] == "in_play"
    first = bowls.record_end(store, int(match["id"]), 3, 1, "2027-01-16T14:20:00Z")
    assert first["winner"] == "home"
    assert first["home_total"] == 3
    assert first["ends_left"] == 3
    bowls.record_end(store, int(match["id"]), 0, 2, "2027-01-16T14:40:00Z")
    bowls.record_end(store, int(match["id"]), 2, 2, "2027-01-16T15:00:00Z")
    with pytest.raises(ConflictError, match="holds 3 of 4"):
        bowls.finish_match(store, int(match["id"]))
    bowls.record_end(store, int(match["id"]), 4, 0, "2027-01-16T15:20:00Z")
    with pytest.raises(ConflictError, match="already holds"):
        bowls.record_end(store, int(match["id"]), 1, 0, "2027-01-16T15:40:00Z")
    finished = bowls.finish_match(store, int(match["id"]))
    assert finished["status"] == "completed"
    assert finished["home_shots"] == 9
    assert finished["away_shots"] == 5
    assert finished["home_ends"] == 2
    assert finished["away_ends"] == 1
    assert finished["home_points"] == 3
    assert finished["away_points"] == 0
    assert finished["shot_difference"] == 4
    position = bowls.match_position(store, int(match["id"]))
    assert position["ends_played"] == 4
    assert position["home_ends_share_bp"] == 5_000


def test_team_position_after_completed_match(store: Store) -> None:
    match = _match(store, ends_planned=2)
    bowls.record_end(store, int(match["id"]), 3, 1, "2027-01-16T14:20:00Z")
    bowls.record_end(store, int(match["id"]), 1, 2, "2027-01-16T14:40:00Z")
    bowls.finish_match(store, int(match["id"]))
    home = store.list("bowls_teams", where={"code": "HOME"})[0]
    away = store.list("bowls_teams", where={"code": "AWAY"})[0]
    home_pos = bowls.team_position(store, int(home["id"]))
    assert home_pos["matches_completed"] == 1
    assert home_pos["wins"] == 1
    assert home_pos["points"] == 2
    assert home_pos["shots_for"] == 4
    assert home_pos["shot_difference"] == 1
    away_pos = bowls.team_position(store, int(away["id"]))
    assert away_pos["wins"] == 0
    assert away_pos["points"] == 0
    assert away_pos["shot_difference"] == -1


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
