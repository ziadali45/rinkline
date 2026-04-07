"""SQLite storage: private file permissions, append-only migrations.

Migrations are an ordered tuple that only ever grows. Each applied
migration records a SHA-256 of its SQL; opening a database whose recorded
checksum differs from the shipped SQL (edited history, tampering, or a
downgrade) refuses to proceed instead of guessing.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from rinkline.dates import now_text
from rinkline.errors import MigrationError
from rinkline.migrations import MIGRATIONS, Migration
from rinkline.store_spec import IDENTIFIER_RE

__all__ = [
    "MIGRATIONS",
    "Migration",
    "all_table_columns",
    "apply_migrations",
    "connect",
    "quote_identifier",
    "schema_version",
    "table_columns",
]

# SQL identifiers cannot be bound parameters, so they are never taken
# from input: every table/column name the store interpolates must
# match IDENTIFIER_RE (declared once in store_spec) and is then
# double-quoted. Anything else refuses.


def quote_identifier(name: str) -> str:
    """Double-quote a whitelisted SQL identifier, refusing the rest."""
    if not IDENTIFIER_RE.fullmatch(name):
        raise MigrationError(f"unsafe SQL identifier {name!r}")
    return f'"{name}"'


_LOG = logging.getLogger(__name__)


def _restrict_permissions(path: Path) -> None:
    """The database holds token hashes; keep it owner-only (0600).

    On an exotic filesystem chmod may fail while SQLite still
    works, so the failure is not fatal — but it is never silent:
    a database that could not be restricted is logged at warning
    level with the path and the OS error, so an operator can see
    that token hashes may be readable beyond the owner.
    """
    try:
        os.chmod(path, 0o600)
    except OSError as exc:
        _LOG.warning(
            "could not restrict database permissions to 0600 for %s: %s",
            path,
            exc,
        )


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
    quoted = quote_identifier(table)
    return [str(row["name"]) for row in conn.execute(f"PRAGMA table_info({quoted})")]


def all_table_columns(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Every table's columns in one query, for schema verification.

    ``Store`` checks each spec against the live schema on every
    command; doing that with one ``pragma_table_info`` join instead
    of a PRAGMA per table keeps startup flat as slices are added,
    with no cache that could go stale under a swapped file.
    """
    columns: dict[str, list[str]] = {}
    rows = conn.execute(
        "SELECT m.name AS tbl, p.name AS col FROM sqlite_master AS m"
        " JOIN pragma_table_info(m.name) AS p"
        " WHERE m.type = 'table' ORDER BY m.name, p.cid"
    )
    for row in rows:
        columns.setdefault(str(row["tbl"]), []).append(str(row["col"]))
    return columns
