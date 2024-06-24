"""The permission map: minimum role per command, pinned both ways.

The command lists live in ``permissions_public`` (viewer/operator)
and ``permissions_restricted`` (manager/admin) so each file stays
reviewable; this module assembles them and pins the result against
the live registry. ``auth`` re-exports ``PERMISSION_MAP`` and
``assert_permission_map``.
"""

from __future__ import annotations

from rinkline.errors import ConfigError
from rinkline.permissions_public import OPERATOR_COMMANDS, VIEWER_COMMANDS
from rinkline.permissions_restricted import ADMIN_COMMANDS, MANAGER_COMMANDS

ROLES = ("viewer", "operator", "manager", "admin")
ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}

_COMMANDS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "viewer": VIEWER_COMMANDS,
    "operator": OPERATOR_COMMANDS,
    "manager": MANAGER_COMMANDS,
    "admin": ADMIN_COMMANDS,
}

PERMISSION_MAP: dict[str, str] = {
    command: role for role, commands in _COMMANDS_BY_ROLE.items() for command in commands
}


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
    bad = {cmd: role for cmd, role in PERMISSION_MAP.items() if role not in ROLE_RANK}
    if bad:
        raise ConfigError(f"permission map has unknown roles: {bad}")
