"""Programme slices that had no tests: league outcomes, speed
skating, ice dance, power skating, scouting, and appeals.

Assertions pin each module's derived arithmetic at its flip
points, its lifecycle refusals, and who may see named registers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import ice_dance, leagues_ops, speed_skating
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _league(store: Store) -> tuple[Record, dict[str, Record]]:
    league = store.create(
        "leagues",
        {
            "name": "Winter League",
            "division": "adult",
            "season_starts_at": "2027-01-01T00:00:00Z",
            "season_ends_at": "2027-03-31T23:59:59Z",
        },
    )
    teams = {
        name: store.create(
            "teams",
            {
                "league_id": league["id"],
                "name": name,
                "captain_name": f"Cap {name}",
                "roster_size": 6,
            },
        )
        for name in ("Alpha", "Bravo", "Charlie", "Delta")
    }
    return league, teams


def _game(
    store: Store,
    league: Record,
    home: Record,
    away: Record,
    at: str,
    score: tuple[int, int] | None = None,
) -> Record:
    game = store.create(
        "games",
        {
            "league_id": league["id"],
            "home_team_id": home["id"],
            "away_team_id": away["id"],
            "starts_at": at,
        },
    )
    if score is not None:
        game = store.transition(
            "games",
            int(game["id"]),
            "played",
            {"home_goals": score[0], "away_goals": score[1]},
        )
    return game


def test_league_table_points_tiebreaks_form_and_playoff_seeds(
    ctx_factory: Ctx, store: Store
) -> None:
    league, teams = _league(store)
    a, b, c, d = (teams[name] for name in ("Alpha", "Bravo", "Charlie", "Delta"))
    _game(store, league, a, b, "2027-01-05T19:00:00Z", (3, 0))
    _game(store, league, c, d, "2027-01-06T19:00:00Z", (1, 1))
    _game(store, league, a, c, "2027-01-12T19:00:00Z", (2, 2))
    _game(store, league, b, d, "2027-01-13T19:00:00Z", (1, 0))
    pending = _game(store, league, a, d, "2027-01-20T19:00:00Z")
    ctx = ctx_factory("viewer")
    table = leagues_ops.standings(ctx, {"league_id": str(league["id"])})
    assert [row["team"] for row in table] == ["Alpha", "Bravo", "Charlie", "Delta"]
    alpha = table[0]
    assert (alpha["points"], alpha["goal_difference"], alpha["form"]) == (4, 3, "WD")
    assert (alpha["home_points"], alpha["away_points"], alpha["clean_sheets"]) == (4, 0, 1)
    assert table[1]["points"] == 3 and table[1]["form"] == "LW"
    assert table[3]["points"] == 1 and table[3]["clean_sheets"] == 0
    # Playoffs refuse while a fixture can still move the table.
    with pytest.raises(ConflictError, match="1 scheduled game"):
        leagues_ops.playoffs(ctx, {"league_id": str(league["id"])})
    store.transition("games", int(pending["id"]), "cancelled")
    playoffs = leagues_ops.playoffs(ctx, {"league_id": str(league["id"])})
    assert playoffs["champion_seed"] == "Alpha"
    assert [(s["semifinal"], s["home_team"], s["away_team"]) for s in playoffs["semifinals"]] == [
        ("1v4", "Alpha", "Delta"),
        ("2v3", "Bravo", "Charlie"),
    ]


def test_league_roster_health_reschedule_rules_and_withdrawal(
    ctx_factory: Ctx, store: Store
) -> None:
    league, teams = _league(store)
    alpha, bravo, charlie, delta = (teams[name] for name in ("Alpha", "Bravo", "Charlie", "Delta"))
    players = []
    for name, position, jersey in (
        ("Gail Goalie", "goalie", 1),
        ("Fred Forward", "forward", 9),
        ("Dee Defence", "defence", 4),
    ):
        players.append(
            store.create(
                "team_players",
                {
                    "team_id": alpha["id"],
                    "player_name": name,
                    "position": position,
                    "jersey_number": jersey,
                    "registered_at": "2027-01-02T09:00:00Z",
                },
            )
        )
    store.transition("team_players", int(players[0]["id"]), "injured")
    store.transition("team_players", int(players[2]["id"]), "released")
    roster = leagues_ops.roster(ctx_factory("operator"), {"team_id": str(alpha["id"])})
    assert roster["registered"] == 2  # released players free the place
    assert roster["places_left"] == 4
    assert (roster["active"], roster["injured"], roster["released"]) == (1, 1, 1)
    assert roster["active_goalies"] == 0
    assert roster["needs_goalie"] is True
    assert [p["jersey_number"] for p in roster["players"]] == [1, 4, 9]
    game = _game(store, league, alpha, bravo, "2027-02-01T19:00:00Z")
    _game(store, league, charlie, alpha, "2027-02-03T19:00:00Z")
    manager = ctx_factory("manager")
    with pytest.raises(ValidationError, match="outside the league season"):
        leagues_ops.reschedule_game(
            manager, {"id": str(game["id"]), "starts_at": "2027-04-01T19:00:00Z"}
        )
    with pytest.raises(ConflictError, match="already plays game"):
        leagues_ops.reschedule_game(
            manager, {"id": str(game["id"]), "starts_at": "2027-02-03T21:00:00Z"}
        )
    moved = leagues_ops.reschedule_game(
        manager, {"id": str(game["id"]), "starts_at": "2027-02-05T19:00:00Z"}
    )
    assert moved["starts_at"] == "2027-02-05T19:00:00Z"
    delta_game = _game(store, league, delta, charlie, "2027-02-10T19:00:00Z")
    with pytest.raises(ConflictError, match="still has 1 scheduled game"):
        leagues_ops.withdraw_team(manager, {"id": str(delta["id"])})
    store.transition("games", int(delta_game["id"]), "cancelled")
    assert leagues_ops.withdraw_team(manager, {"id": str(delta["id"])})["status"] == "withdrawn"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "teams withdraw")
    require_permission(ctx_factory("viewer").actor, "leagues standings")


def test_speed_skating_laps_speed_and_split_refusals(store: Store, sheet: Record) -> None:
    assert [speed_skating.laps_for(d) for d in (500, 1000, 1500, 3000, 5000, 10000)] == [
        2,
        3,
        4,
        8,
        13,
        25,
    ]
    with pytest.raises(ValidationError, match="distance_m must be one of"):
        speed_skating.laps_for(750)
    # 500 m in 70 s is 25.7 km/h, reported in tenths.
    assert speed_skating.speed_tenths_kmh(500, 70_000) == 257
    skater = store.create(
        "transponders",
        {"code": "TP-1", "kind": "ankle", "athlete_name": "Ann Fast", "battery_pct": 15},
    )
    race = store.create(
        "speed_races",
        {"sheet_id": sheet["id"], "distance_m": 1000, "starts_at": "2027-01-10T10:00:00Z"},
    )
    rid, tid = int(race["id"]), int(skater["id"])
    with pytest.raises(ValidationError, match="split_ms must be 20000-90000"):
        speed_skating.record_lap(store, rid, tid, 1, 19_999, "2027-01-10T10:01:00Z")
    with pytest.raises(ValidationError, match="lap_number must be 1-3"):
        speed_skating.record_lap(store, rid, tid, 4, 30_000, "2027-01-10T10:01:00Z")
    speed_skating.record_lap(store, rid, tid, 1, 30_000, "2027-01-10T10:01:00Z")
    assert store.get("speed_races", rid)["status"] == "running"
    with pytest.raises(ConflictError, match="already recorded"):
        speed_skating.record_lap(store, rid, tid, 1, 29_000, "2027-01-10T10:02:00Z")
    with pytest.raises(ConflictError, match="result needs 3 laps, 1 recorded"):
        speed_skating.race_result(store, rid, tid)
    speed_skating.record_lap(store, rid, tid, 2, 28_000, "2027-01-10T10:02:00Z")
    speed_skating.record_lap(store, rid, tid, 3, 29_000, "2027-01-10T10:03:00Z")
    result = speed_skating.race_result(store, rid, tid)
    assert result["total_ms"] == 87_000
    assert result["fastest_lap_ms"] == 28_000
    assert result["speed_tenths_kmh"] == 413
    assert [row["code"] for row in speed_skating.low_battery(store, 20)] == ["TP-1"]
    assert speed_skating.low_battery(store, 14) == []
    with pytest.raises(ValidationError, match="floor_pct must be 0-100"):
        speed_skating.low_battery(store, 101)


def test_speed_skating_personal_best_pairs_odd_field_alone(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    totals = {"Ann Fast": 70_000, "Bea Quick": 72_000, "Cat Slow": 74_000}
    ids = {}
    for index, (name, total) in enumerate(totals.items(), start=1):
        skater = store.create(
            "transponders",
            {"code": f"TP-{index}", "kind": "ankle", "athlete_name": name, "battery_pct": 90},
        )
        ids[name] = int(skater["id"])
        race = store.create(
            "speed_races",
            {
                "sheet_id": sheet["id"],
                "distance_m": 500,
                "starts_at": f"2027-01-1{index}T10:00:00Z",
            },
        )
        half = total // 2
        speed_skating.record_lap(store, int(race["id"]), ids[name], 1, half, "2027-01-10T10:01:00Z")
        speed_skating.record_lap(
            store, int(race["id"]), ids[name], 2, total - half, "2027-01-10T10:02:00Z"
        )
    best = speed_skating.personal_best(store, ids["Bea Quick"], 500)
    assert best["total_ms"] == 72_000
    with pytest.raises(ConflictError, match="no complete 1000 m result"):
        speed_skating.personal_best(store, ids["Bea Quick"], 1000)
    seeded = speed_skating.seed_pairs(store, 500)
    assert seeded["pairs"] == [{"pair": 1, "inner": "Ann Fast", "outer": "Bea Quick"}]
    assert seeded["skating_alone"] == "Cat Slow"
    summary = speed_skating.speed_summary(store, JAN, MAR)
    assert summary["races"] == 3
    assert summary["laps_recorded"] == 6
    assert summary["transponders_active"] == 3
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "speedskating result")
    require_permission(ctx_factory("operator").actor, "speedskating lap")
    require_permission(ctx_factory("viewer").actor, "speedskating quote")


def test_ice_dance_tempo_marks_and_pairing_gaps(ctx_factory: Ctx, store: Store) -> None:
    # Dutch waltz: 48 beats at 138 bpm; two repeats take 41.7 s.
    assert ice_dance.dance_seconds_tenths("dutch_waltz", 2) == 417
    assert ice_dance.dance_seconds_tenths("canasta_tango", 1) == 161
    with pytest.raises(ValidationError, match="unknown pattern dance"):
        ice_dance.dance_seconds_tenths("moonwalk", 1)
    # Three judges offer 180 tenths; 108 is exactly the 60% pass.
    assert ice_dance.pass_bps(108, 3) == 6000
    assert ice_dance.pass_bps(107, 3) == 5944
    with pytest.raises(ValidationError, match="must be 0-180"):
        ice_dance.pass_bps(181, 3)
    lead = store.create(
        "dance_partners",
        {"skater_name": "Larry Lead", "role": "lead", "level": "bronze", "height_cm": 180},
    )
    gold = store.create(
        "dance_partners",
        {"skater_name": "Gina Gold", "role": "follow", "level": "gold", "height_cm": 165},
    )
    with pytest.raises(ConflictError, match="are 4 apart"):
        ice_dance.pair_partners(
            store, int(lead["id"]), int(gold["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    tall = store.create(
        "dance_partners",
        {"skater_name": "Tess Tall", "role": "follow", "level": "bronze", "height_cm": 149},
    )
    with pytest.raises(ConflictError, match="height gap 31 cm"):
        ice_dance.pair_partners(
            store, int(lead["id"]), int(tall["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    follow = store.create(
        "dance_partners",
        {"skater_name": "Fay Follow", "role": "follow", "level": "pre_silver", "height_cm": 165},
    )
    with pytest.raises(ConflictError, match="registered as a follow"):
        ice_dance.pair_partners(
            store, int(follow["id"]), int(gold["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    pairing = ice_dance.pair_partners(
        store, int(lead["id"]), int(follow["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
    )
    assert pairing["status"] == "active"
    assert [row["skater_name"] for row in ice_dance.unpaired_partners(store, "follow")] == [
        "Gina Gold",
        "Tess Tall",
    ]
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "icedance partners")
    require_permission(ctx_factory("operator").actor, "icedance pair")


def test_ice_dance_pass_promotes_only_partner_at_dance_level(store: Store) -> None:
    lead = store.create(
        "dance_partners",
        {"skater_name": "Larry Lead", "role": "lead", "level": "bronze", "height_cm": 180},
    )
    follow = store.create(
        "dance_partners",
        {"skater_name": "Fay Follow", "role": "follow", "level": "pre_silver", "height_cm": 165},
    )
    pairing = ice_dance.pair_partners(
        store, int(lead["id"]), int(follow["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
    )
    pid = int(pairing["id"])
    retry = ice_dance.record_test(store, pid, "willow_waltz", "2027-01-20T09:00:00Z", 3, 107)
    assert retry["verdict"] == "retry"
    assert retry["promoted"] == []
    passed = ice_dance.record_test(store, pid, "willow_waltz", "2027-02-03T09:00:00Z", 3, 108)
    assert passed["pass_bps"] == 6000
    assert passed["verdict"] == "pass"
    # Willow waltz is a bronze dance: the bronze lead promotes, the
    # pre-silver follow is already past it and stays.
    assert passed["promoted"] == ["Larry Lead"]
    assert store.get("dance_partners", int(lead["id"]))["level"] == "pre_silver"
    assert store.get("dance_partners", int(follow["id"]))["level"] == "pre_silver"
    position = ice_dance.partner_position(store, "Larry Lead")
    assert position["tests"] == 2
    assert position["tests_passed"] == 1
    assert position["best_pass_bps"] == 6000
    summary = ice_dance.dance_summary(store, JAN, MAR)
    assert summary["tests"] == 2
    assert summary["pass_rate_bps"] == 5000
    assert summary["by_dance"]["willow_waltz"] == 2
    with pytest.raises(ConflictError, match="no dance partner named"):
        ice_dance.partner_position(store, "Nobody Here")
