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

ROLES = ("viewer", "operator", "manager", "admin")
_ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}
_SECRET_ENV = "RINKLINE_TOKEN_SECRET"
_SCRYPT_N = 2**14

# Minimum role per command, grouped by role so the sensitive surface is
# readable at a glance: anything exposing personal data (holder names,
# claimant names, host contacts, gift-card codes, coach rates) sits at
# operator or above, and money-moving or destructive commands at
# manager. Pinned both ways against cli.COMMANDS in tests and at
# startup via assert_permission_map().
_COMMANDS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "viewer": (
        "coaches available",
        "leagues playoffs",
        "refrigeration summary",
        "refrigeration exposure",
        "lockers occupancy",
        "system health",
        "sheets list",
        "sheets show",
        "sessions list",
        "sessions show",
        "rentals list",
        "rentals recommend",
        "incidents list",
        "lessons list",
        "lessons show",
        "leagues list",
        "leagues standings",
        "teams list",
        "games list",
        "memberships plans",
        "lockers quote",
        "concessions list",
        "maintenance list",
        "refrigeration list",
        "refrigeration alerts",
        "parties quote",
    ),
    "operator": (
        "coaches availability-list",
        "lessons waitlist-join",
        "lessons waitlist-list",
        "lessons waitlist-promote",
        "lessons waitlist-accept",
        "lessons withdraw",
        "lessons milestone-record",
        "lessons progress",
        "players register",
        "players list",
        "players release",
        "players injure",
        "players return",
        "teams roster",
        "parties pay",
        "parties guests-add",
        "parties guests-rsvp",
        "parties complete",
        "refrigeration acknowledge",
        "refrigeration ack-list",
        "lost search",
        "lost transfer",
        "lost transfers",
        "giftcards topup",
        "giftcards history",
        "giftcards transfer",
        "concessions order",
        "concessions orders",
        "concessions receive",
        "concessions refund",
        "lockers inspect",
        "lockers inspections",
        "lockers renew",
        "lockers transfer",
        "lockers maintenance",
        "sheets resurface",
        "sessions admit",
        "rentals rent",
        "rentals return",
        "incidents report",
        "incidents triage",
        "incidents resolve",
        "lessons enrol",
        "lessons assess",
        "games record",
        "games forfeit",
        "memberships add",
        "memberships list",
        "memberships show",
        "memberships check",
        "memberships freeze",
        "lockers list",
        "lockers assign",
        "lockers release",
        "lockers overdue",
        "concessions sell",
        "concessions restock",
        "concessions low-stock",
        "concessions sales",
        "giftcards issue",
        "giftcards show",
        "giftcards list",
        "giftcards redeem",
        "maintenance add",
        "maintenance assign",
        "maintenance start",
        "maintenance complete",
        "refrigeration record",
        "lost report",
        "lost list",
        "lost claim",
        "lost sweep",
        "parties book",
        "parties confirm",
    ),
    "manager": (
        "coaches availability-add",
        "lessons milestone-verify",
        "teams withdraw",
        "games reschedule",
        "games cancel",
        "parties payments",
        "parties balance",
        "parties guests-list",
        "parties amend-guests",
        "refrigeration resolve-alert",
        "refrigeration cost",
        "refrigeration forecast",
        "lost attempts",
        "lost ageing",
        "giftcards freeze",
        "giftcards unfreeze",
        "giftcards expiring",
        "concessions supplier-add",
        "concessions suppliers",
        "concessions order-cancel",
        "concessions summary",
        "lockers return-to-service",
        "lockers transfers",
        "system metrics",
        "actors list",
        "sheets add",
        "sheets close",
        "sheets reopen",
        "sessions add",
        "sessions cancel",
        "sessions refund",
        "rentals add-pair",
        "rentals retire",
        "incidents escalate",
        "coaches add",
        "coaches list",
        "lessons add",
        "lessons cancel",
        "leagues add",
        "teams add",
        "games schedule",
        "memberships renew",
        "memberships cancel",
        "lockers add",
        "lockers retire",
        "concessions add",
        "concessions write-off",
        "giftcards void",
        "giftcards expire",
        "giftcards liability",
        "maintenance cancel",
        "maintenance overdue",
        "refrigeration efficiency",
        "lost dispose",
        "parties list",
        "parties show",
        "parties cancel",
    ),
    "admin": ("actors add", "actors deactivate"),
}

PERMISSION_MAP: dict[str, str] = {
    command: role for role, commands in _COMMANDS_BY_ROLE.items() for command in commands
}


@dataclass(frozen=True)
class Actor:
    id: int
    name: str
    role: str

    def can(self, command: str) -> bool:
        required = PERMISSION_MAP.get(command)
        if required is None:
            return False  # unknown command: fail closed
        return _ROLE_RANK[self.role] >= _ROLE_RANK[required]


def assert_permission_map(commands: set[str]) -> None:
    """Pin the map to the registry in both directions."""
    listed = [command for group in _COMMANDS_BY_ROLE.values() for command in group]
    if len(listed) != len(set(listed)):
        raise ConfigError("permission map lists a command under two roles")
    mapped = set(PERMISSION_MAP)
    if mapped != commands:
        missing = sorted(commands - mapped)
        stale = sorted(mapped - commands)
        raise ConfigError(f"permission map drift: unmapped={missing} stale={stale}")
    bad = {cmd: role for cmd, role in PERMISSION_MAP.items() if role not in _ROLE_RANK}
    if bad:
        raise ConfigError(f"permission map has unknown roles: {bad}")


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
    try:
        scheme, salt_hex, _ = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        candidate = hash_token(token, salt=bytes.fromhex(salt_hex))
    except (ValueError, ConfigError):
        raise
    except Exception:
        return False
    return hmac.compare_digest(candidate, stored)


def create_actor(
    conn: sqlite3.Connection, name: str, role: str, token: str | None = None
) -> tuple[Actor, str]:
    """Register an actor; returns the actor and its one-time token."""
    if role not in _ROLE_RANK:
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
