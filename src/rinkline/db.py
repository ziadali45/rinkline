"""SQLite storage: private file permissions, append-only migrations.

Migrations are an ordered tuple that only ever grows. Each applied
migration records a SHA-256 of its SQL; opening a database whose recorded
checksum differs from the shipped SQL (edited history, tampering, or a
downgrade) refuses to proceed instead of guessing.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from rinkline.dates import now_text
from rinkline.errors import MigrationError


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


# Append only: never edit or reorder an entry once it has shipped.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "actors_and_audit",
        """
        CREATE TABLE actors (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL,
            command TEXT NOT NULL,
            outcome TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    Migration(
        2,
        "ice_sheets_and_resurfacing",
        """
        CREATE TABLE ice_sheets (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            length_m REAL NOT NULL,
            width_m REAL NOT NULL,
            current_thickness_mm REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            last_resurfaced_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE resurfacing_logs (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            operator TEXT NOT NULL,
            thickness_before_mm REAL NOT NULL,
            thickness_after_mm REAL NOT NULL,
            water_litres REAL NOT NULL,
            blade_changed INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    Migration(
        3,
        "sessions_and_admissions",
        """
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            title TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            base_price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE admissions (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            skater_name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'adult',
            price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'admitted',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    Migration(
        4,
        "skate_pairs_and_rentals",
        """
        CREATE TABLE skate_pairs (
            id INTEGER PRIMARY KEY,
            label TEXT NOT NULL UNIQUE,
            size_eu REAL NOT NULL,
            condition TEXT NOT NULL DEFAULT 'good',
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE rentals (
            id INTEGER PRIMARY KEY,
            pair_id INTEGER NOT NULL REFERENCES skate_pairs(id),
            customer_name TEXT NOT NULL,
            deposit_cents INTEGER NOT NULL,
            rented_at TEXT NOT NULL,
            due_at TEXT NOT NULL,
            returned_at TEXT,
            late_fee_cents INTEGER NOT NULL DEFAULT 0,
            damage_fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    Migration(
        5,
        "safety_incidents",
        """
        CREATE TABLE safety_incidents (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER REFERENCES ice_sheets(id),
            category TEXT NOT NULL,
            severity INTEGER NOT NULL,
            description TEXT NOT NULL,
            reported_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reported',
            follow_up_required INTEGER NOT NULL DEFAULT 0,
            triaged_by TEXT,
            resolution_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
)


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
