"""Typed errors. Every failure a caller can act on is a RinklineError.

The CLI renders these as ``error: <code>: <message>`` and exits with the
error's exit code, so scripts can branch on the code instead of prose.
"""

from __future__ import annotations


class RinklineError(Exception):
    """Base class carrying a stable machine-readable code."""

    code = "error"
    exit_code = 1

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def render(self) -> str:
        return f"error: {self.code}: {self.message}"


class ValidationError(RinklineError):
    """A field value broke a rule the operator can fix and retry."""

    code = "validation"
    exit_code = 2


class NotFoundError(RinklineError):
    code = "not_found"
    exit_code = 3


class ConflictError(RinklineError):
    """The request clashes with current state (capacity, overlap, dupes)."""

    code = "conflict"
    exit_code = 4


class TransitionError(RinklineError):
    """A status change the lifecycle does not allow from here."""

    code = "transition"
    exit_code = 4


class AuthError(RinklineError):
    """Missing, unknown, or wrong credentials. Always fail closed."""

    code = "auth"
    exit_code = 5


class PermissionDeniedError(RinklineError):
    code = "permission_denied"
    exit_code = 5


class ConfigError(RinklineError):
    """Environment/configuration problem; retrying unchanged will not help."""

    code = "config"
    exit_code = 6


class StorageError(RinklineError):
    """The database itself failed; the command was audited as an error."""

    code = "storage"
    exit_code = 6


class MigrationError(RinklineError):
    """Applied migration history no longer matches the shipped migrations."""

    code = "migration"
    exit_code = 6


class InternalError(RinklineError):
    """An unexpected failure, audited and rendered without a traceback.

    The original exception is chained for logs and Sentry; the
    operator sees a stable code and the command that failed, never
    a bare stack trace and never the exception's raw message, which
    may carry paths or values that do not belong on a terminal.
    """

    code = "internal"
    exit_code = 6
