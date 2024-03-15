"""SQLite storage: private file permissions, append-only migrations.

Migrations are an ordered tuple that only ever grows. Each applied
migration records a SHA-256 of its SQL; opening a database whose recorded
checksum differs from the shipped SQL (edited history, tampering, or a
downgrade) refuses to proceed instead of guessing.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from pathlib import Path

from rinkline.dates import now_text
from rinkline.errors import MigrationError
from rinkline.migrations import MIGRATIONS, Migration

__all__ = [
    "MIGRATIONS",
    "Migration",
    "apply_migrations",
    "connect",
    "schema_version",
    "table_columns",
]


def _restrict_permissions(path: Path) -> None:
    """The database holds token hashes; keep it owner-only (0600)."""
    # Exotic filesystems: SQLite still works, perms are best-effort.
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def connect(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
        if not db_path.exists():
            db_path.touch(mode=0o600)
        _restrict_permissions(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    apply_migrations(conn)
    if str(db_path) != ":memory:":
        _restrict_permissions(db_path)
    return conn


def apply_migrations(conn: sqlite3.Connection) -> int:
    """Apply pending migrations in order; verify applied ones unchanged."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
        "checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    applied = {
        int(row["version"]): str(row["checksum"])
        for row in conn.execute("SELECT version, checksum FROM schema_migrations")
    }
    known = {migration.version: migration for migration in MIGRATIONS}
    for version, checksum in applied.items():
        shipped = known.get(version)
        if shipped is None:
            raise MigrationError(f"database has unknown migration {version}")
        if shipped.checksum != checksum:
            raise MigrationError(f"migration {version} ({shipped.name}) was altered")
    for migration in MIGRATIONS:
        if migration.version in applied:
            continue
        conn.executescript(migration.sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_at)"
            " VALUES (?, ?, ?, ?)",
            (migration.version, migration.name, migration.checksum, now_text()),
        )
    conn.commit()
    return max(known) if known else 0


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
    return int(row["v"])


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")]
