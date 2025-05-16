"""Audit completeness, savepoint rollback, and SQL aggregate helpers.

The grade found three holes: authentication failures were never
audited, unexpected exceptions escaped as bare tracebacks with no
audit row, and no test exercised the savepoint rollback path.
These tests pin all three, plus the retention floor on pruning.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rinkline import cli, cli_registry, observability
from rinkline.auth import require_permission
from rinkline.commands import Args, Context
from rinkline.errors import (
    AuthError,
    ConflictError,
    InternalError,
    PermissionDeniedError,
    ValidationError,
)
from rinkline.store import Store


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
