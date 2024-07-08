"""CLI dispatch: authenticate, authorise, run, audit — in that order.

Usage: ``rinkline <noun> <verb> [--db PATH] [--actor NAME] [--token T]
[--option value ...]``. ``--db``/``--actor``/``--token`` fall back to
``RINKLINE_DB``/``RINKLINE_ACTOR``/``RINKLINE_TOKEN``. The very first
actor is bootstrapped with ``rinkline actors add`` on an empty registry
(still requires the token secret); after that, admin only.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from typing import Any

from rinkline import (
    access_keys,
    aed,
    air_quality,
    ammonia,
    broadcast,
    camps,
    camps_ops,
    catering,
    certifications,
    cleaning,
    coach_education,
    concessions,
    concessions_ops,
    contractors,
    dasher_boards,
    dressing_rooms,
    dropin,
    dropin_ops,
    emergency_lighting,
    equipment,
    equipment_inspections,
    equipment_loans,
    fire_safety,
    first_aid,
    first_aid_logs,
    fleet,
    food_safety,
    gear_hire,
    giftcards,
    group_bookings,
    ice_quality,
    incidents,
    leagues,
    leagues_ops,
    legionella,
    lessons,
    lockers,
    lockers_waitlist,
    lostproperty,
    maintenance,
    membership_history,
    membership_lifecycle,
    membership_reminders,
    memberships,
    officials,
    parking,
    parties,
    party_addons,
    payroll,
    progression,
    proshop,
    refrigeration,
    rentals,
    resurfacing,
    resurfacing_ops,
    roof,
    scoreboard,
    seating,
    security,
    sessions,
    sessions_ops,
    sharpening,
    sharpening_ops,
    sharpening_passes,
    sheets,
    skate_fitting,
    sponsor_boards,
    staff,
    staff_clocking,
    staff_timeoff,
    ticketing,
    tournaments,
    utilities,
    volunteers,
    waste,
)
from rinkline.auth import (
    Actor,
    assert_permission_map,
    authenticate,
    create_actor,
    deactivate_actor,
    list_actors,
    require_permission,
)
from rinkline.commands import Args, Command, Context, require
from rinkline.db import connect
from rinkline.errors import AuthError, RinklineError, StorageError, ValidationError
from rinkline.observability import (
    configure_logging,
    health,
    init_sentry,
    record_audit,
    render_metrics,
)
from rinkline.store import Spec, Store

# One module per domain slice; each declares SPECS and COMMANDS.
# Adding a slice means adding it here and to the permission map —
# assert_permission_map() below refuses to start if either is missed.
_MODULES = (
    access_keys,
    aed,
    broadcast,
    contractors,
    dasher_boards,
    dressing_rooms,
    emergency_lighting,
    fleet,
    food_safety,
    legionella,
    officials,
    roof,
    scoreboard,
    seating,
    security,
    utilities,
    waste,
    catering,
    cleaning,
    sheets,
    sessions,
    rentals,
    incidents,
    lessons,
    progression,
    leagues,
    membership_reminders,
    membership_lifecycle,
    memberships,
    parking,
    lockers,
    lockers_waitlist,
    concessions,
    concessions_ops,
    giftcards,
    group_bookings,
    sessions_ops,
    maintenance,
    refrigeration,
    lostproperty,
    parties,
    party_addons,
    staff,
    staff_timeoff,
    staff_clocking,
    tournaments,
    volunteers,
    leagues_ops,
    sharpening,
    sharpening_passes,
    sharpening_ops,
    skate_fitting,
    certifications,
    coach_education,
    ice_quality,
    resurfacing_ops,
    resurfacing,
    equipment,
    equipment_inspections,
    equipment_loans,
    membership_history,
    proshop,
    first_aid,
    first_aid_logs,
    fire_safety,
    camps,
    camps_ops,
    ticketing,
    payroll,
    sponsor_boards,
    gear_hire,
    dropin,
    dropin_ops,
    ammonia,
    air_quality,
)

SPECS: dict[str, Spec] = {}
for _module in _MODULES:
    SPECS.update(_module.SPECS)


def _system_health(ctx: Context, _args: Args) -> dict[str, Any]:
    return health(ctx.conn)


def _system_metrics(ctx: Context, _args: Args) -> str:
    return render_metrics(ctx.conn)


def _actors_add(ctx: Context, args: Args) -> dict[str, Any]:
    actor, token = create_actor(
        ctx.conn, require(args, "name"), require(args, "role"), args.get("new_token")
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
        "actors add",
        "Register an actor; prints its token once.",
        _actors_add,
        ("name", "role", "new_token"),
    ),
    Command("actors list", "List registered actors.", _actors_list),
    Command("actors deactivate", "Deactivate an actor.", _actors_deactivate, ("name",)),
)

COMMANDS: dict[str, Command] = {
    command.name: command
    for command in (
        *_SYSTEM_COMMANDS,
        *(command for module in _MODULES for command in module.COMMANDS),
    )
}

# The permission map must cover exactly these commands, both directions.
assert_permission_map(set(COMMANDS))

_GLOBALS = ("db", "actor", "token")


def parse_argv(argv: list[str]) -> tuple[str, dict[str, str]]:
    """Split argv into ``"<noun> <verb>"`` and an options dict."""
    positionals: list[str] = []
    options: dict[str, str] = {}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token.startswith("--"):
            key = token[2:].replace("-", "_")
            if index + 1 >= len(argv) or argv[index + 1].startswith("--"):
                options[key] = "true"
                index += 1
            else:
                options[key] = argv[index + 1]
                index += 2
        else:
            positionals.append(token)
            index += 1
    if len(positionals) != 2:
        raise ValidationError("usage: rinkline <noun> <verb> [--option value ...]")
    return f"{positionals[0]} {positionals[1]}", options


def _bootstrap_allowed(conn: Any, command_name: str) -> bool:
    if command_name != "actors add":
        return False
    count = int(conn.execute("SELECT COUNT(*) FROM actors").fetchone()[0])
    return count == 0


def run(argv: list[str]) -> Any:
    """Execute one command and return its output (raises RinklineError)."""
    command_name, options = parse_argv(argv)
    command = COMMANDS.get(command_name)
    if command is None:
        known = ", ".join(sorted(COMMANDS))
        raise ValidationError(f"unknown command {command_name!r}; known: {known}")
    db_path = options.pop("db", "") or os.environ.get("RINKLINE_DB", "rinkline.db")
    actor_name = options.pop("actor", "") or os.environ.get("RINKLINE_ACTOR")
    token = options.pop("token", "") or os.environ.get("RINKLINE_TOKEN")
    conn = connect(db_path)
    try:
        store = Store(conn, SPECS)
        if _bootstrap_allowed(conn, command_name):
            actor = Actor(id=0, name="bootstrap", role="admin")
        else:
            actor = authenticate(conn, actor_name, token)
            require_permission(actor, command_name)
        ctx = Context(conn=conn, store=store, actor=actor)
        try:
            result = command.handler(ctx, options)
        except RinklineError as exc:
            record_audit(conn, actor.name, command_name, "error", exc.code)
            raise
        except sqlite3.Error as exc:
            # A storage failure is still an audited, typed failure:
            # it must not escape as a bare traceback with no audit row.
            record_audit(conn, actor.name, command_name, "error", "storage")
            raise StorageError(f"database error during {command_name}: {exc}") from exc
        record_audit(conn, actor.name, command_name, "ok")
        configure_logging().info(
            "command_ok", command=command_name, actor=actor.name, role=actor.role
        )
        return result
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    init_sentry()
    try:
        result = run(list(sys.argv[1:] if argv is None else argv))
    except RinklineError as exc:
        print(exc.render(), file=sys.stderr)
        return exc.exit_code
    except AuthError as exc:  # pragma: no cover - AuthError is a RinklineError
        print(exc.render(), file=sys.stderr)
        return exc.exit_code
    if isinstance(result, str):
        sys.stdout.write(result)
    else:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
