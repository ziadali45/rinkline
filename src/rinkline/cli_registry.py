"""The command registry: slice modules, system commands, permissions.

Split from ``cli`` so dispatch (authenticate, authorise, run,
audit) reads separately from the catalogue it dispatches into.
Each slice module declares SPECS and COMMANDS; loading refuses a
duplicate slice, a table claimed twice, a command registered
twice, or a permission map that drifts from the registry in
either direction — all at import time, fail-closed, before any
command can run against a half-wired surface.
"""

from __future__ import annotations

import importlib
import os
from types import ModuleType
from typing import Any

from rinkline.auth import (
    assert_permission_map,
    create_actor,
    deactivate_actor,
    list_actors,
)
from rinkline.commands import Args, Command, Context, require
from rinkline.errors import ConfigError, ValidationError
from rinkline.observability import audit_rows, health, prune_audit, render_metrics
from rinkline.slice_registry import SLICE_NAMES
from rinkline.store import Spec


def _load_slices(names: tuple[str, ...]) -> tuple[ModuleType, ...]:
    """Import slice modules, refusing duplicates or broken contracts."""
    if len(names) != len(set(names)):
        raise ConfigError("slice registry lists a module twice")
    modules: list[ModuleType] = []
    for name in names:
        module = importlib.import_module(f"rinkline.{name}")
        specs = getattr(module, "SPECS", None)
        commands = getattr(module, "COMMANDS", None)
        if not isinstance(specs, dict) or not isinstance(commands, tuple):
            raise ConfigError(f"slice {name!r} must declare SPECS dict and COMMANDS tuple")
        modules.append(module)
    return tuple(modules)


_MODULES = _load_slices(SLICE_NAMES)

SPECS: dict[str, Spec] = {}
for _module in _MODULES:
    for _table, _spec in _module.SPECS.items():
        if _table in SPECS:
            raise ConfigError(f"table {_table!r} is claimed by two slices")
        SPECS[_table] = _spec


def _system_health(ctx: Context, _args: Args) -> dict[str, Any]:
    return health(ctx.conn)


def _system_metrics(ctx: Context, _args: Args) -> str:
    return render_metrics(ctx.conn)


def _system_audit(ctx: Context, args: Args) -> list[dict[str, Any]]:
    limit = 100
    if "limit" in args:
        try:
            limit = int(args["limit"])
        except ValueError:
            raise ValidationError(f"--limit must be an integer: {args['limit']!r}") from None
    return audit_rows(
        ctx.conn,
        limit=limit,
        outcome=args.get("outcome"),
        actor=args.get("actor_name"),
        command=args.get("command_name"),
    )


def _system_audit_prune(ctx: Context, args: Args) -> dict[str, Any]:
    return prune_audit(ctx.conn, require(args, "before"), require(args, "at"))


def _actors_add(ctx: Context, args: Args) -> dict[str, Any]:
    # A chosen token travels only in RINKLINE_NEW_TOKEN, never argv;
    # without it create_actor mints one. Either way this output is
    # the token's single disclosure (see SECURITY.md): only the
    # scrypt hash is stored, and the token is never audited, logged,
    # or shown again by actors list / system audit.
    actor, token = create_actor(
        ctx.conn,
        require(args, "name"),
        require(args, "role"),
        os.environ.get("RINKLINE_NEW_TOKEN") or None,
    )
    return {"id": actor.id, "name": actor.name, "role": actor.role, "token": token}


def _actors_list(ctx: Context, _args: Args) -> list[dict[str, object]]:
    return list_actors(ctx.conn)


def _actors_deactivate(ctx: Context, args: Args) -> dict[str, str]:
    name = require(args, "name")
    deactivate_actor(ctx.conn, name)
    return {"deactivated": name}


_SYSTEM_COMMANDS = (
    Command("system health", "Database and schema health.", _system_health),
    Command("system metrics", "Prometheus metrics text.", _system_metrics),
    Command(
        "system audit",
        "Audit log rows, newest first (admin).",
        _system_audit,
        ("limit", "outcome", "actor_name", "command_name"),
    ),
    Command(
        "system audit-prune",
        "Prune audit rows past retention (admin).",
        _system_audit_prune,
        ("before", "at"),
    ),
    Command(
        "actors add",
        "Register an actor; prints its token once.",
        _actors_add,
        ("name", "role"),
    ),
    Command("actors list", "List registered actors.", _actors_list),
    Command("actors deactivate", "Deactivate an actor.", _actors_deactivate, ("name",)),
)

COMMANDS: dict[str, Command] = {}
for _command in (
    *_SYSTEM_COMMANDS,
    *(command for module in _MODULES for command in module.COMMANDS),
):
    if _command.name in COMMANDS:
        raise ConfigError(f"command {_command.name!r} is registered twice")
    COMMANDS[_command.name] = _command

# The permission map must cover exactly these commands, both directions.
assert_permission_map(set(COMMANDS))
