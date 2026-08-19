"""The permission map: minimum role per command, pinned both ways.

The command groups live in ``permissions_public`` (viewer),
``permissions_operator`` (operator),
and ``permissions_restricted`` (manager/admin), grouped by noun with
every verb named explicitly, so each file stays reviewable and a
slice's whole surface per role reads at a glance. This module
expands the groups into the flat map and pins the result against
the live registry. ``auth`` re-exports ``PERMISSION_MAP`` and
``assert_permission_map``.

Expansion is deliberately strict: a noun or verb with stray
whitespace, a repeated verb inside one group, or a command listed
under two roles is a config error at import time, never a silent
merge. Sensitive commands stay manager/admin because their verbs
are written in the restricted file, not derived from a pattern.
"""

from __future__ import annotations

from rinkline.errors import ConfigError
from rinkline.permissions_operator import OPERATOR_GROUPS as _OPERATOR_GROUPS
from rinkline.permissions_operator_venue_clubs import OPERATOR_VENUE_CLUB_GROUPS
from rinkline.permissions_public import VIEWER_GROUPS
from rinkline.permissions_restricted import ADMIN_GROUPS, MANAGER_GROUPS

OPERATOR_GROUPS: dict[str, str] = {**_OPERATOR_GROUPS, **OPERATOR_VENUE_CLUB_GROUPS}

ROLES = ("viewer", "operator", "manager", "admin")
ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}

_GROUPS_BY_ROLE: dict[str, dict[str, str]] = {
    "viewer": VIEWER_GROUPS,
    "operator": OPERATOR_GROUPS,
    "manager": MANAGER_GROUPS,
    "admin": ADMIN_GROUPS,
}


def _expand(role: str, groups: dict[str, str]) -> tuple[str, ...]:
    """Flatten one role's noun groups into ``"noun verb"`` commands."""
    commands: list[str] = []
    for noun, verbs in groups.items():
        if not noun or noun != noun.strip() or " " in noun:
            raise ConfigError(f"permission group noun is malformed: {noun!r}")
        listed = verbs.split(" ")
        if not verbs or any(not verb or verb != verb.strip() for verb in listed):
            raise ConfigError(f"permission group {noun!r} has a malformed verb list")
        if len(listed) != len(set(listed)):
            raise ConfigError(f"permission group {noun!r} repeats a verb for {role}")
        commands.extend(f"{noun} {verb}" for verb in listed)
    return tuple(commands)


_COMMANDS_BY_ROLE: dict[str, tuple[str, ...]] = {
    role: _expand(role, groups) for role, groups in _GROUPS_BY_ROLE.items()
}

# Kept as flat tuples for callers and tests that read one role's list.
VIEWER_COMMANDS = _COMMANDS_BY_ROLE["viewer"]
OPERATOR_COMMANDS = _COMMANDS_BY_ROLE["operator"]
MANAGER_COMMANDS = _COMMANDS_BY_ROLE["manager"]
ADMIN_COMMANDS = _COMMANDS_BY_ROLE["admin"]

PERMISSION_MAP: dict[str, str] = {
    command: role for role, commands in _COMMANDS_BY_ROLE.items() for command in commands
}


def commands_for_role(role: str) -> tuple[str, ...]:
    """Every command whose minimum role is exactly ``role``."""
    try:
        return _COMMANDS_BY_ROLE[role]
    except KeyError:
        raise ConfigError(f"unknown role {role!r}") from None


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
