"""Actor registry, token verification, and the permission map.

Tokens are never stored: only a scrypt hash keyed with a server secret
from the ``RINKLINE_TOKEN_SECRET`` environment variable. If that secret
is absent, creating or verifying actors fails closed with a config
error rather than falling back to an unsalted hash.

``PERMISSION_MAP`` is the single source of truth for who may run what.
It is pinned in both directions against the CLI command registry: every
command must appear here, and every entry here must be a real command.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from dataclasses import dataclass

from rinkline.dates import now_text
from rinkline.errors import AuthError, ConfigError, PermissionDeniedError, ValidationError
from rinkline.permissions import PERMISSION_MAP, ROLE_RANK, ROLES, assert_permission_map

__all__ = [
    "PERMISSION_MAP",
    "ROLES",
    "Actor",
    "assert_permission_map",
    "authenticate",
    "create_actor",
    "deactivate_actor",
    "hash_token",
    "list_actors",
    "require_permission",
    "verify_token",
]

_SECRET_ENV = "RINKLINE_TOKEN_SECRET"
_SCRYPT_N = 2**14


@dataclass(frozen=True)
class Actor:
    id: int
    name: str
    role: str

    def can(self, command: str) -> bool:
        required = PERMISSION_MAP.get(command)
        if required is None:
            return False  # unknown command: fail closed
        return ROLE_RANK[self.role] >= ROLE_RANK[required]


def require_permission(actor: Actor, command: str) -> None:
    if command not in PERMISSION_MAP:
        raise PermissionDeniedError(f"no permission rule for {command!r}; refusing")
    if not actor.can(command):
        raise PermissionDeniedError(
            f"{actor.name} ({actor.role}) may not run {command!r}; needs {PERMISSION_MAP[command]}"
        )


def _secret() -> bytes:
    raw = os.environ.get(_SECRET_ENV, "")
    if len(raw) < 16:
        raise ConfigError(f"{_SECRET_ENV} must be set (>=16 chars); refusing without it")
    return raw.encode("utf-8")


def hash_token(token: str, salt: bytes | None = None) -> str:
    """scrypt(token, salt) with the env secret mixed into the password."""
    use_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(
        _secret() + b"\x00" + token.encode("utf-8"),
        salt=use_salt,
        n=_SCRYPT_N,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${use_salt.hex()}${digest.hex()}"


def verify_token(token: str, stored: str) -> bool:
    parts = stored.split("$", 2)
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
    except ValueError:
        return False  # a malformed stored hash never verifies
    # ConfigError (missing secret) propagates: fail closed, loudly.
    candidate = hash_token(token, salt=salt)
    return hmac.compare_digest(candidate, stored)


def create_actor(
    conn: sqlite3.Connection, name: str, role: str, token: str | None = None
) -> tuple[Actor, str]:
    """Register an actor; returns the actor and its one-time token."""
    if role not in ROLE_RANK:
        raise ValidationError(f"role must be one of {', '.join(ROLES)}: {role!r}")
    clean = name.strip()
    if not clean:
        raise ValidationError("actor name must not be blank")
    issued = token if token is not None else secrets.token_urlsafe(24)
    if len(issued) < 12:
        raise ValidationError("token must be at least 12 characters")
    stamp = now_text()
    try:
        cursor = conn.execute(
            "INSERT INTO actors (name, role, token_hash, active, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?)",
            (clean, role, hash_token(issued), stamp, stamp),
        )
    except sqlite3.IntegrityError:
        raise ValidationError(f"actor {clean!r} already exists") from None
    conn.commit()
    return Actor(id=int(cursor.lastrowid or 0), name=clean, role=role), issued


def authenticate(conn: sqlite3.Connection, name: str | None, token: str | None) -> Actor:
    """Fail closed: missing name/token, unknown, inactive, or wrong token."""
    if not name or not token:
        raise AuthError("actor name and token are required")
    _secret()  # refuse to authenticate at all without the server secret
    row = conn.execute(
        "SELECT id, name, role, token_hash, active FROM actors WHERE name = ?", (name,)
    ).fetchone()
    if row is None or not int(row["active"]):
        raise AuthError("unknown or inactive actor")
    if not verify_token(token, str(row["token_hash"])):
        raise AuthError("invalid token")
    return Actor(id=int(row["id"]), name=str(row["name"]), role=str(row["role"]))


def deactivate_actor(conn: sqlite3.Connection, name: str) -> None:
    cursor = conn.execute(
        "UPDATE actors SET active = 0, updated_at = ? WHERE name = ?", (now_text(), name)
    )
    conn.commit()
    if cursor.rowcount == 0:
        raise ValidationError(f"actor {name!r} does not exist")


def list_actors(conn: sqlite3.Connection) -> list[dict[str, object]]:
    rows = conn.execute(
        "SELECT id, name, role, active, created_at FROM actors ORDER BY name"
    ).fetchall()
    return [dict(row) for row in rows]
