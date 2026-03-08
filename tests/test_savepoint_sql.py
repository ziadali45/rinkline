"""Savepoint rollback and SQL aggregate helpers, split from audit hardening."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import incidents, leagues_ops, snowpit
from rinkline.commands import Context
from rinkline.errors import (
    ConflictError,
    ValidationError,
)
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def test_savepoint_rollback_discards_inner_writes_only(store: Store) -> None:
    outer = store.create(
        "ice_sheets",
        {"name": "Outer", "length_m": 60, "width_m": 30, "current_thickness_mm": 35},
    )
    with pytest.raises(ConflictError, match="inner refusal"), store.transaction():
        store.create(
            "ice_sheets",
            {"name": "Inner", "length_m": 40, "width_m": 20, "current_thickness_mm": 30},
        )
        raise ConflictError("inner refusal")
    names = [row["name"] for row in store.list("ice_sheets", order="name")]
    assert names == ["Outer"]
    assert store.get("ice_sheets", int(outer["id"]))["name"] == "Outer"
    # Depth was restored by token: a fresh transaction still commits.
    store.create(
        "ice_sheets",
        {"name": "After", "length_m": 50, "width_m": 25, "current_thickness_mm": 32},
    )
    assert store.count("ice_sheets") == 2


def test_nested_savepoint_rollback_keeps_outer_writes(store: Store) -> None:
    with store.transaction():
        store.create(
            "ice_sheets",
            {"name": "Kept", "length_m": 60, "width_m": 30, "current_thickness_mm": 35},
        )
        with pytest.raises(ConflictError), store.transaction():
            store.create(
                "ice_sheets",
                {"name": "Dropped", "length_m": 40, "width_m": 20, "current_thickness_mm": 30},
            )
            raise ConflictError("drop only this")
    names = [row["name"] for row in store.list("ice_sheets", order="name")]
    assert names == ["Kept"]


def test_sql_aggregate_helpers_exact(store: Store) -> None:
    for name, thickness in (("A", 30), ("B", 40), ("C", 40)):
        store.create(
            "ice_sheets",
            {"name": name, "length_m": 60, "width_m": 30, "current_thickness_mm": thickness},
        )
    start = datetime(2000, 1, 1, tzinfo=UTC)
    end = datetime(2100, 1, 1, tzinfo=UTC)
    assert store.count_between("ice_sheets", "created_at", start, end) == 3
    assert store.sum_between("ice_sheets", "current_thickness_mm", "created_at", start, end) == 110
    grouped = store.group_counts(
        "ice_sheets", "current_thickness_mm", window=("created_at", start, end)
    )
    assert grouped == {"30": 1, "40": 2}
    seeded = store.group_counts("ice_sheets", "status", choices=("active", "closed"))
    assert seeded["active"] == 3
    assert seeded["closed"] == 0
    assert [row["name"] for row in store.list_lower("ice_sheets", "name", "b")] == ["B"]
    with pytest.raises(ValidationError, match="cannot group"):
        store.group_counts("ice_sheets", "nope")
    with pytest.raises(ValidationError, match="cannot sum"):
        store.sum_between("ice_sheets", "nope", "created_at", start, end)


def _incident(store: Store, severity: int, description: str) -> Record:
    return store.create(
        "safety_incidents",
        {
            "category": "fall",
            "severity": severity,
            "description": description,
            "reported_by": "operator-one",
        },
    )


def test_min_severity_filters_in_sql_before_limit(store: Store, ctx_factory: Ctx) -> None:
    # Five minor incidents fill the first page; the severe ones sit
    # past it. Filtering after LIMIT returned none of them.
    for index in range(5):
        _incident(store, 1, f"Minor slip number {index} on the concourse")
    for index in range(3):
        _incident(store, 5, f"Major fall number {index} needing an ambulance")
    ctx = ctx_factory("viewer")
    page = incidents.list_incidents(ctx, {"min_severity": "4", "limit": "2"})
    assert len(page) == 2
    assert [row["severity"] for row in page] == [5, 5]
    assert [row["band"] for row in page] == ["major", "major"]
    with pytest.raises(ValidationError, match="severity must be 1-5"):
        incidents.list_incidents(ctx, {"min_severity": "9"})


def test_overdue_actions_and_summary_count_in_sql(store: Store) -> None:
    incident = _incident(store, 4, "Board gate failed during a match")
    for title, due in (
        ("Replace the gate hinge", "2027-01-05T09:00:00Z"),
        ("Inspect the other gates", "2027-01-20T09:00:00Z"),
        ("Repaint the gate frame", "2027-01-25T09:00:00Z"),
    ):
        incidents.open_action(
            store,
            int(incident["id"]),
            title,
            "Owner Olga",
            due,
            "normal",
            "2027-01-01T09:00:00Z",
        )
    at = datetime(2027, 1, 10, tzinfo=UTC)
    overdue = incidents.overdue_actions(store, at)
    assert [row["title"] for row in overdue] == ["Replace the gate hinge"]
    assert overdue[0]["days_overdue"] == 4
    summary = incidents.incident_summary(
        store, datetime(2026, 1, 1, tzinfo=UTC), datetime(2028, 1, 1, tzinfo=UTC), at
    )
    assert summary["actions_overdue"] == 1
    assert summary["actions_open"] == 3


def test_snowpit_balance_and_summary_aggregate_in_sql(store: Store) -> None:
    for dumped, snow, melt, energy in (
        ("2027-01-02T09:00:00Z", 3_000, 1_000, 93_000),
        ("2027-01-03T09:00:00Z", 6_000, 2_000, 186_000),
    ):
        store.create(
            "snowpit_loads",
            {
                "dumped_at": dumped,
                "machine": "resurfacer_1",
                "snow_litres": snow,
                "meltwater_litres": melt,
                "energy_wh": energy,
                "dumped_by": "operator-one",
            },
        )
    void = store.create(
        "snowpit_loads",
        {
            "dumped_at": "2027-01-04T09:00:00Z",
            "machine": "resurfacer_2",
            "snow_litres": 9_000,
            "meltwater_litres": 3_000,
            "energy_wh": 279_000,
            "dumped_by": "operator-one",
        },
    )
    store.transition("snowpit_loads", int(void["id"]), "void")
    assert snowpit.unmelted_litres(store) == 6_000
    summary = snowpit.snowpit_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)
    )
    assert summary["loads"] == 2
    assert summary["snow_litres"] == 9_000
    assert summary["meltwater_litres"] == 3_000
    assert summary["energy_wh"] == 279_000
    assert summary["unmelted_litres"] == 6_000


def test_league_roster_reschedule_and_withdraw_count_in_sql(store: Store, ctx_factory: Ctx) -> None:
    league = store.create(
        "leagues",
        {
            "name": "Winter League",
            "division": "adult",
            "season_starts_at": "2027-01-01T09:00:00Z",
            "season_ends_at": "2027-03-31T09:00:00Z",
        },
    )
    teams = {}
    for name in ("Foxes", "Wolves", "Bears"):
        teams[name] = store.create(
            "teams",
            {
                "league_id": league["id"],
                "name": name,
                "captain_name": f"Captain {name}",
                "roster_size": 10,
            },
        )
    foxes = int(teams["Foxes"]["id"])
    for name, position, jersey in (
        ("Goalie Gail", "goalie", 1),
        ("Forward Fred", "forward", 9),
        ("Defence Dana", "defence", 4),
    ):
        store.create(
            "team_players",
            {
                "team_id": foxes,
                "player_name": name,
                "position": position,
                "jersey_number": jersey,
                "registered_at": "2027-01-02T09:00:00Z",
            },
        )
    injured = store.list("team_players", where={"team_id": foxes})[2]
    store.transition("team_players", int(injured["id"]), "injured")
    ctx = ctx_factory("manager")
    roster = leagues_ops.roster(ctx, {"team_id": str(foxes)})
    assert roster["registered"] == 3
    assert roster["active"] == 2
    assert roster["injured"] == 1
    assert roster["active_goalies"] == 1
    assert roster["needs_goalie"] is False
    assert [row["jersey_number"] for row in roster["players"]] == [1, 4, 9]
    game = store.create(
        "games",
        {
            "league_id": league["id"],
            "home_team_id": foxes,
            "away_team_id": teams["Wolves"]["id"],
            "starts_at": "2027-01-10T19:00:00Z",
        },
    )
    other = store.create(
        "games",
        {
            "league_id": league["id"],
            "home_team_id": teams["Bears"]["id"],
            "away_team_id": foxes,
            "starts_at": "2027-01-17T19:00:00Z",
        },
    )
    with pytest.raises(ConflictError, match="already plays game"):
        leagues_ops.reschedule_game(
            ctx, {"id": str(other["id"]), "starts_at": "2027-01-10T21:00:00Z"}
        )
    moved = leagues_ops.reschedule_game(
        ctx, {"id": str(other["id"]), "starts_at": "2027-01-18T19:00:00Z"}
    )
    assert moved["starts_at"] == "2027-01-18T19:00:00Z"
    with pytest.raises(ConflictError, match="2 scheduled game"):
        leagues_ops.withdraw_team(ctx, {"id": str(foxes)})
    store.transition("games", int(game["id"]), "cancelled")
    store.transition("games", int(other["id"]), "cancelled")
    withdrawn = leagues_ops.withdraw_team(ctx, {"id": str(foxes)})
    assert withdrawn["status"] == "withdrawn"
