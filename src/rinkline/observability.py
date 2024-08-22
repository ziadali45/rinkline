"""Structured logging, health, Prometheus metrics, optional Sentry.

Sentry is env-only: it activates solely when ``SENTRY_DSN`` is set in the
environment and the SDK is installed. Events are scrubbed of anything
that looks like a credential before they leave the process.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from rinkline import __version__
from rinkline.db import MIGRATIONS, quote_identifier, schema_version

_SENSITIVE = ("token", "password", "secret", "authorization", "dsn", "cookie")
_configured = False


def scrub(value: Any) -> Any:
    """Recursively redact credential-looking keys from log/event payloads."""
    if isinstance(value, dict):
        return {
            key: "[redacted]" if any(word in key.lower() for word in _SENSITIVE) else scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    return value


def _scrub_processor(_logger: Any, _method: str, event: MutableMapping[str, Any]) -> dict[str, Any]:
    return {key: scrub(item) for key, item in event.items()}


def configure_logging() -> structlog.stdlib.BoundLogger:
    global _configured
    if not _configured:
        structlog.configure(
            processors=[
                structlog.contextvars.merge_contextvars,
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
                _scrub_processor,
                structlog.processors.JSONRenderer(),
            ],
            logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
            cache_logger_on_first_use=True,
        )
        _configured = True
    logger: structlog.stdlib.BoundLogger = structlog.get_logger("rinkline")
    return logger


def init_sentry() -> bool:
    """Enable Sentry only from the environment; return whether it is on."""
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        configure_logging().warning("sentry_dsn_set_but_sdk_missing")
        return False

    def before_send(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
        scrubbed: dict[str, Any] = scrub(event)
        return scrubbed

    sentry_sdk.init(dsn=dsn, release=f"rinkline@{__version__}", before_send=before_send)
    return True


def record_audit(
    conn: sqlite3.Connection, actor: str, command: str, outcome: str, detail: str = ""
) -> None:
    from rinkline.dates import now_text

    conn.execute(
        "INSERT INTO audit_log (actor, command, outcome, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (actor, command, outcome, detail[:200], now_text()),
    )
    conn.commit()


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def health(conn: sqlite3.Connection) -> dict[str, Any]:
    """Liveness/readiness report behind ``rinkline system health``.

    The container HEALTHCHECK runs this command; it is also the first
    thing to check after a deploy or a restore.
    """
    integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    version = schema_version(conn)
    expected = max(migration.version for migration in MIGRATIONS)
    tables = _tables(conn)
    checks = {
        "database_integrity": integrity == "ok",
        "schema_current": version == expected,
        "audit_writable": "audit_log" in tables,
    }
    return {
        "status": "ok" if all(checks.values()) else "degraded",
        "version": __version__,
        "schema_version": version,
        "expected_schema_version": expected,
        "integrity": integrity,
        "checks": checks,
        "tables": tables,
    }


def render_metrics(conn: sqlite3.Connection) -> str:
    """Prometheus text exposition built from live table/audit counts."""
    lines = [
        "# HELP rinkline_schema_version Applied migration version.",
        "# TYPE rinkline_schema_version gauge",
        f"rinkline_schema_version {schema_version(conn)}",
        "# HELP rinkline_records Records per domain table.",
        "# TYPE rinkline_records gauge",
    ]
    # Every domain table present in the schema, so new slices appear in
    # metrics without editing this module. Internal tables are excluded.
    for table in _tables(conn):
        if table in ("schema_migrations", "audit_log"):
            continue
        count = int(conn.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()[0])
        lines.append(f'rinkline_records{{table="{table}"}} {count}')
    lines += [
        "# HELP rinkline_commands_total CLI commands by outcome.",
        "# TYPE rinkline_commands_total counter",
    ]
    rows = conn.execute(
        "SELECT command, outcome, COUNT(*) AS n FROM audit_log"
        " GROUP BY command, outcome ORDER BY command, outcome"
    ).fetchall()
    for row in rows:
        lines.append(
            f'rinkline_commands_total{{command="{row["command"]}",'
            f'outcome="{row["outcome"]}"}} {int(row["n"])}'
        )
    lines += [
        "# HELP rinkline_open_incidents Incidents not yet resolved.",
        "# TYPE rinkline_open_incidents gauge",
    ]
    open_incidents = int(
        conn.execute("SELECT COUNT(*) FROM safety_incidents WHERE status != 'resolved'").fetchone()[
            0
        ]
    )
    lines.append(f"rinkline_open_incidents {open_incidents}")
    return "\n".join(lines) + "\n"
