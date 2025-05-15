"""Structured logging, health, Prometheus metrics, optional Sentry.

Sentry is env-only: it activates solely when ``SENTRY_DSN`` is set in the
environment and the SDK is installed. Events are scrubbed of anything
that looks like a credential before they leave the process.
"""

from __future__ import annotations

import os
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from rinkline import __version__
from rinkline.audit_log import (
    AUDIT_OUTCOMES,
    AUDIT_PAGE_MAX,
    AUDIT_RETENTION_DAYS,
    audit_rows,
    health,
    prune_audit,
    record_audit,
    render_metrics,
)

__all__ = [
    "AUDIT_OUTCOMES",
    "AUDIT_PAGE_MAX",
    "AUDIT_RETENTION_DAYS",
    "audit_rows",
    "configure_logging",
    "health",
    "init_sentry",
    "prune_audit",
    "record_audit",
    "render_metrics",
    "scrub",
]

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
