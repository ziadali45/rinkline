"""CLI dispatch: authenticate, authorise, run, audit — in that order.

Usage: ``rinkline <noun> <verb> [--db PATH] [--actor NAME]
[--option value ...]``. ``--db``/``--actor`` fall back to
``RINKLINE_DB``/``RINKLINE_ACTOR``. The authentication token comes
only from ``RINKLINE_TOKEN`` and a new actor's chosen token only
from ``RINKLINE_NEW_TOKEN``: a token on the command line is visible
in process listings and shell history, so ``--token`` and
``--new-token`` are refused rather than honoured. The very first actor is bootstrapped with
``rinkline actors add`` on an empty registry, and only while
``RINKLINE_ALLOW_BOOTSTRAP=1`` is set in the environment (still
requires the token secret); after that, admin only. An empty
registry alone never grants an unauthenticated admin.
"""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
from types import ModuleType
from typing import Any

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
from rinkline.errors import (
    ConfigError,
    InternalError,
    RinklineError,
    StorageError,
    ValidationError,
)
from rinkline.observability import (
    audit_rows,
    configure_logging,
    health,
    init_sentry,
    prune_audit,
    record_audit,
    render_metrics,
)
from rinkline.store import Spec, Store

# One module per domain slice; each declares SPECS and COMMANDS.
# Adding a slice means adding its name here and its commands to the
# permission groups — assert_permission_map() below refuses to start
# if either is missed, and _load_slices refuses a module that does
# not declare both halves of the contract. Names are grouped by
# area so the registry reads as a map of the rink, not a flat dump.
_SLICE_NAMES = (
    # Ice, plant, and building safety.
    "sheets",
    "sessions",
    "resurfacing",
    "resurfacing_ops",
    "ice_quality",
    "refrigeration",
    "ammonia",
    "air_quality",
    "utilities",
    "maintenance",
    "dasher_boards",
    "roof",
    "fire_safety",
    "emergency_lighting",
    "legionella",
    "food_safety",
    "waste",
    "cleaning",
    "security",
    "access_keys",
    "aed",
    "first_aid",
    # Skating programme and competition.
    "lessons",
    "progression",
    "camps",
    "leagues",
    "leagues_ops",
    "tournaments",
    "officials",
    "dropin",
    "memberships",
    "membership_reminders",
    "membership_lifecycle",
    "membership_history",
    "group_bookings",
    "parties",
    "party_addons",
    "incidents",
    # Desk, money, and retail.
    "rentals",
    "lockers",
    "lockers_waitlist",
    "concessions",
    "catering",
    "giftcards",
    "ticketing",
    "parking",
    "proshop",
    "gear_hire",
    "skate_fitting",
    "sharpening",
    "sharpening_passes",
    "sharpening_ops",
    "sponsor_boards",
    "broadcast",
    "scoreboard",
    "seating",
    "dressing_rooms",
    "lostproperty",
    # People and kit.
    "staff",
    "staff_timeoff",
    "staff_clocking",
    "payroll",
    "volunteers",
    "certifications",
    "coach_education",
    "contractors",
    "equipment",
    "equipment_inspections",
    "fleet",
    # Season commerce and building depth.
    "season_passes",
    "ice_contracts",
    "loyalty",
    "cash_handling",
    "permits",
    "jerseys",
    "vending",
    "dehumidification",
    "corporate_accounts",
    "referrals",
    # Plant, site, and people depth.
    "brine",
    "ice_painting",
    "safeguarding",
    "ev_charging",
    "solar",
    "battery_storage",
    "pat_testing",
    "asbestos",
    "chemicals",
    "noise",
    "accessibility",
    "lifts",
    "pest_control",
    "gritting",
    "signage",
    "weather",
    "turnstiles",
    "music_licensing",
    "carbon",
    # Programme, people, and site depth.
    "curling",
    "concussion",
    "billets",
    "bursaries",
    "tryouts",
    "dryland",
    "schools",
    "complaints",
    "uniforms",
    "blades",
    "snowpit",
    "netting",
    "trophies",
    "archives",
    "mailing",
    "rigging",
    "conversion",
    "bootdrying",
    "sleds",
    "costumes",
    # Ice depth: racing, dance, clinics, plant, and cover.
    "speed_skating",
    "ice_dance",
    "power_skating",
    "flood_water",
    "subfloor",
    "rink_lighting",
    "mascot",
    "insurance",
    # Matchday: cycle store, clocks, boards, box, physio, and the
    # competition slices that were modelled before they were wired.
    "cycle_store",
    "game_clock",
    "in_ice_ads",
    "penalty_box",
    "physio_room",
    "ringette",
    "skate_aids",
    "skate_exchange",
    "synchro",
    "video_review",
    "pucks",
    "goal_frames",
    "antidoping",
    "press_box",
    # Kit room, plant depth, clubhouse, and governance.
    "goalie_kit",
    "stick_room",
    "helmet_hire",
    "ice_edger",
    "heat_recovery",
    "water_softener",
    "air_handling",
    "lightning",
    "card_terminals",
    "towel_service",
    "recovery_room",
    "boot_oven",
    "bench_gates",
    "stretcher",
    "scouting",
    "appeals",
    # Depth: guards, tower, oil, travel, and blended water.
    "mouthguards",
    "cooling_tower",
    "compressor_oil",
    "team_travel",
    "mixing_valves",
    # Guard and operations depth: cut protection, glass, power,
    # bands, stewards, disputes, backups, data rights, radios,
    # lone working, and hydration.
    "neck_guards",
    "shielding_glass",
    "standby_generator",
    "wristbands",
    "stewards",
    "chargebacks",
    "backups",
    "subject_access",
    "radios",
    "lone_working",
    "hydration_stations",
)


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


_MODULES = _load_slices(_SLICE_NAMES)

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
    # without it create_actor mints one and prints it once.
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

_GLOBALS = ("db", "actor")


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
    if "token" in options or "new_token" in options:
        raise ValidationError(
            "tokens on the command line are refused: they leak into process "
            "listings and shell history; set RINKLINE_TOKEN (and "
            "RINKLINE_NEW_TOKEN for a chosen new token) in the environment"
        )
    return f"{positionals[0]} {positionals[1]}", options


def _bootstrap_allowed(conn: sqlite3.Connection, command_name: str) -> bool:
    """First-actor bootstrap: explicit opt-in plus an empty registry."""
    if command_name != "actors add":
        return False
    if os.environ.get("RINKLINE_ALLOW_BOOTSTRAP") != "1":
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
    token = os.environ.get("RINKLINE_TOKEN")
    conn = connect(db_path)
    try:
        store = Store(conn, SPECS)
        # Authentication and authorisation failures are audited too:
        # a refused token or an under-privileged actor is exactly
        # the event the log exists for. The claimed name is recorded
        # (or "unauthenticated"), never the token.
        claimed = actor_name or "unauthenticated"
        try:
            if _bootstrap_allowed(conn, command_name):
                actor = Actor(id=0, name="bootstrap", role="admin")
            else:
                actor = authenticate(conn, actor_name, token)
                require_permission(actor, command_name)
        except RinklineError as exc:
            record_audit(conn, claimed, command_name, "error", exc.code)
            raise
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
        except Exception as exc:
            # Anything else is a bug, not an operator error: audit
            # it, log the type for Sentry, and render a typed
            # internal error instead of leaking a traceback (whose
            # frames and values do not belong on a terminal).
            record_audit(conn, actor.name, command_name, "error", "internal")
            configure_logging().error(
                "command_internal_error",
                command=command_name,
                actor=actor.name,
                error_type=type(exc).__name__,
            )
            raise InternalError(f"internal error during {command_name}") from exc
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
    if isinstance(result, str):
        sys.stdout.write(result)
    else:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
