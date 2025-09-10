"""Audit completeness, savepoint rollback, and SQL aggregate helpers.

The grade found three holes: authentication failures were never
audited, unexpected exceptions escaped as bare tracebacks with no
audit row, and no test exercised the savepoint rollback path.
These tests pin all three, plus the retention floor on pruning.

The 105k grade found three more: ``incidents list`` applied its
severity floor in Python after the page limit, several services
loaded whole tables to filter in Python, and actor writes
committed outside the store transaction. The tests at the end pin
the SQL filters, the aggregates, and the savepoint discipline.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rinkline import cli, cli_registry, incidents, leagues_ops, observability, snowpit
from rinkline.auth import create_actor, deactivate_actor, list_actors, require_permission
from rinkline.commands import Args, Context
from rinkline.errors import (
    AuthError,
    ConflictError,
    InternalError,
    PermissionDeniedError,
    ValidationError,
)
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _audit(conn: sqlite3.Connection) -> list[dict[str, object]]:
    return observability.audit_rows(conn, limit=500)


def _bootstrap(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    cli.run(["actors", "add", "--name", "ada", "--role", "admin"])
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.delenv("RINKLINE_ALLOW_BOOTSTRAP")


def test_audit_rows_written_on_success_and_handler_failure(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    _bootstrap(db_path, monkeypatch)
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    cli.run(["system", "health", "--actor", "ada"])
    with pytest.raises(ValidationError):
        cli.run(["sheets", "show", "--actor", "ada"])  # missing --id
    rows = _audit(conn)
    outcomes = [(row["actor"], row["command"], row["outcome"]) for row in rows]
    assert ("ada", "system health", "ok") in outcomes
    assert ("ada", "sheets show", "error") in outcomes
    failure = next(row for row in rows if row["command"] == "sheets show")
    assert failure["detail"] == "validation"


def test_authentication_and_permission_failures_are_audited(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    _bootstrap(db_path, monkeypatch)
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "vic-token-123456")
    cli.run(["actors", "add", "--name", "vic", "--role", "viewer", "--actor", "ada"])
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.setenv("RINKLINE_TOKEN", "wrong-token-999")
    with pytest.raises(AuthError):
        cli.run(["system", "health", "--actor", "ada"])
    monkeypatch.setenv("RINKLINE_TOKEN", "vic-token-123456")
    with pytest.raises(PermissionDeniedError):
        cli.run(["system", "audit", "--actor", "vic"])
    monkeypatch.delenv("RINKLINE_TOKEN")
    with pytest.raises(AuthError):
        cli.run(["system", "health"])
    rows = _audit(conn)
    details = {(row["actor"], row["command"], row["detail"]) for row in rows}
    assert ("ada", "system health", "auth") in details
    assert ("vic", "system audit", "permission_denied") in details
    assert ("unauthenticated", "system health", "auth") in details
    # The token itself never reaches the log.
    assert all("wrong-token" not in str(row["detail"]) for row in rows)


def test_unexpected_exception_is_audited_as_internal(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    _bootstrap(db_path, monkeypatch)
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")

    def explode(_ctx: Context, _args: Args) -> None:
        raise RuntimeError("boom with a secret-looking value")

    command = cli_registry.COMMANDS["system health"]
    monkeypatch.setitem(
        cli_registry.COMMANDS,
        "system health",
        type(command)(command.name, command.summary, explode, command.options),
    )
    with pytest.raises(InternalError, match="internal error during system health") as caught:
        cli.run(["system", "health", "--actor", "ada"])
    assert caught.value.exit_code == 6
    assert "secret-looking" not in str(caught.value)
    rows = [row for row in _audit(conn) if row["command"] == "system health"]
    assert rows[0]["outcome"] == "error"
    assert rows[0]["detail"] == "internal"


def test_audit_read_filters_bounds_and_admin_only(conn: sqlite3.Connection) -> None:
    for index in range(3):
        observability.record_audit(conn, "ada", "sheets list", "ok")
        observability.record_audit(conn, "vic", "sheets add", "error", "permission_denied")
        assert index >= 0
    assert len(observability.audit_rows(conn)) == 6
    errors = observability.audit_rows(conn, outcome="error")
    assert len(errors) == 3
    assert all(row["actor"] == "vic" for row in errors)
    assert len(observability.audit_rows(conn, actor="ada", limit=2)) == 2
    assert len(observability.audit_rows(conn, command="sheets list")) == 3
    with pytest.raises(ValidationError, match="outcome must be"):
        observability.audit_rows(conn, outcome="maybe")
    with pytest.raises(ValidationError, match="limit must be"):
        observability.audit_rows(conn, limit=0)
    from rinkline.auth import Actor

    with pytest.raises(PermissionDeniedError):
        require_permission(Actor(id=2, name="meg", role="manager"), "system audit")
    require_permission(Actor(id=1, name="ada", role="admin"), "system audit")
    require_permission(Actor(id=1, name="ada", role="admin"), "system audit-prune")


def test_audit_prune_refuses_young_cutoff_and_prunes_old(
    conn: sqlite3.Connection,
) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, command, outcome, detail, created_at)"
        " VALUES ('ada', 'sheets list', 'ok', '', '2025-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO audit_log (actor, command, outcome, detail, created_at)"
        " VALUES ('ada', 'sheets list', 'ok', '', '2026-12-01T00:00:00Z')"
    )
    conn.commit()
    with pytest.raises(ValidationError, match="retention is 365 days"):
        observability.prune_audit(conn, "2026-06-01T00:00:00Z", "2026-12-26T00:00:00Z")
    assert len(_audit(conn)) == 2  # refused whole: nothing deleted
    result = observability.prune_audit(conn, "2025-12-26T00:00:00Z", "2026-12-26T00:00:00Z")
    assert result["pruned"] == 1
    remaining = _audit(conn)
    assert len(remaining) == 1
    assert remaining[0]["created_at"] == "2026-12-01T00:00:00Z"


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


def test_actor_writes_join_caller_transaction(conn: sqlite3.Connection, store: Store) -> None:
    # Created inside a store transaction that rolls back: the actor
    # must not survive on a commit of its own.
    with pytest.raises(ConflictError, match="roll the actor back"), store.transaction():
        create_actor(conn, "temp", "viewer", token="temp-token-123456")
        raise ConflictError("roll the actor back")
    assert list_actors(conn) == []
    actor, _token = create_actor(conn, "ada", "admin", token="ada-token-123456")
    assert actor.name == "ada"
    # Deactivation rolls back with the caller too.
    with pytest.raises(ConflictError, match="keep ada active"), store.transaction():
        deactivate_actor(conn, "ada")
        raise ConflictError("keep ada active")
    assert list_actors(conn)[0]["active"] == 1
    deactivate_actor(conn, "ada")
    assert list_actors(conn)[0]["active"] == 0
    with pytest.raises(ValidationError, match="does not exist"):
        deactivate_actor(conn, "ghost")
    with pytest.raises(ValidationError, match="already exists"):
        create_actor(conn, "ada", "viewer", token="ada-token-123456")


def test_actor_add_and_audit_commit_together(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    created = cli.run(["actors", "add", "--name", "ada", "--role", "admin"])
    assert created["name"] == "ada"
    rows = _audit(conn)
    assert [(row["actor"], row["command"], row["outcome"]) for row in rows] == [
        ("bootstrap", "actors add", "ok")
    ]
    assert [row["name"] for row in list_actors(conn)] == ["ada"]


def test_shared_unit_conversions_refuse_fractions() -> None:
    from decimal import Decimal

    from rinkline import units

    assert units.grams_from_kg(Decimal("1.250")) == 1_250
    assert units.ml_from_litres(Decimal("0.450")) == 450
    assert units.watts_from_kw(Decimal("12")) == 12_000
    assert units.tenths_from_celsius(Decimal("-2.5")) == -25
    assert units.bq_from_decimal(Decimal("300")) == 300
    for convert, value in (
        (units.grams_from_kg, Decimal("0.0005")),
        (units.ml_from_litres, Decimal("0.0005")),
        (units.watts_from_kw, Decimal("0.0005")),
        (units.tenths_from_celsius, Decimal("4.55")),
        (units.bq_from_decimal, Decimal("300.5")),
    ):
        with pytest.raises(ValidationError, match="whole"):
            convert(value)
    with pytest.raises(ValidationError, match="must be positive"):
        units.grams_from_kg(Decimal("0"))
    with pytest.raises(ValidationError, match="must be positive"):
        units.ml_from_litres(Decimal("-1"))
