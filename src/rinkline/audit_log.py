"""Audit log, health, and metrics: the database describing itself.

Split from ``observability`` so structured logging and Sentry
setup read separately from the audit trail. Audit rows join the
caller's transaction when one is open and commit only their own
insert otherwise; pruning honours a retention floor against an
explicit operator date; health and metrics are bounded SQL reads
with identifiers quoted, never interpolated from input.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from rinkline import __version__
from rinkline.db import MIGRATIONS, quote_identifier, schema_version


def record_audit(
    conn: sqlite3.Connection, actor: str, command: str, outcome: str, detail: str = ""
) -> None:
    from rinkline.dates import now_text

    # Commit only our own insert. If the caller already holds a
    # transaction, the audit row joins it and commits or rolls
    # back with the work it describes; committing here would
    # silently publish half-finished caller writes.
    caller_transaction = conn.in_transaction
    conn.execute(
        "INSERT INTO audit_log (actor, command, outcome, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (actor, command, outcome, detail[:200], now_text()),
    )
    if not caller_transaction:
        conn.commit()


AUDIT_OUTCOMES = ("ok", "error")
# Retention floor: audit rows younger than this many days before the
# operator's explicit cutoff are never pruned, whatever date is
# passed, so a mistyped year cannot erase the recent record.
AUDIT_RETENTION_DAYS = 365
AUDIT_PAGE_MAX = 500


def audit_rows(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    outcome: str | None = None,
    actor: str | None = None,
    command: str | None = None,
) -> list[dict[str, Any]]:
    """Newest audit rows first, filtered and bounded in SQL.

    The audit log names actors and the commands they ran, so the
    read command is admin-only (see the permission map); this
    function only bounds and filters. ``limit`` is clamped to
    ``AUDIT_PAGE_MAX`` so one call cannot dump the whole log.
    """
    from rinkline.errors import ValidationError

    if outcome is not None and outcome not in AUDIT_OUTCOMES:
        raise ValidationError(f"outcome must be one of {AUDIT_OUTCOMES}: {outcome!r}")
    if limit < 1:
        raise ValidationError(f"limit must be >= 1: {limit}")
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (("outcome", outcome), ("actor", actor), ("command", command)):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    sql = "SELECT id, actor, command, outcome, detail, created_at FROM audit_log"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(min(limit, AUDIT_PAGE_MAX))
    return [dict(row) for row in conn.execute(sql, params)]


def prune_audit(conn: sqlite3.Connection, before: str, at: str) -> dict[str, Any]:
    """Delete audit rows older than an explicit retention cutoff.

    Both dates are explicit operator timestamps: ``before`` is the
    requested cutoff and ``at`` is when the prune runs. The cutoff
    must sit at least ``AUDIT_RETENTION_DAYS`` before ``at``; a
    younger cutoff is refused whole, deleting nothing, rather than
    silently clamped. The prune itself is audited by the caller.
    """
    from datetime import timedelta

    from rinkline.dates import format_ts, parse_ts
    from rinkline.errors import ValidationError

    cutoff = parse_ts(before, "before")
    run_at = parse_ts(at, "at")
    floor = run_at - timedelta(days=AUDIT_RETENTION_DAYS)
    if cutoff > floor:
        raise ValidationError(
            f"audit retention is {AUDIT_RETENTION_DAYS} days: cutoff {before} "
            f"is younger than {format_ts(floor)}"
        )
    # Join the caller's transaction when one is open (the CLI runs
    # the prune and its audit row in one store transaction);
    # committing here would publish the delete before the audit row
    # describing it exists. Standalone, commit our own delete.
    caller_transaction = conn.in_transaction
    cursor = conn.execute("DELETE FROM audit_log WHERE created_at < ?", (format_ts(cutoff),))
    if not caller_transaction:
        conn.commit()
    return {"pruned": int(cursor.rowcount), "before": format_ts(cutoff), "at": format_ts(run_at)}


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
