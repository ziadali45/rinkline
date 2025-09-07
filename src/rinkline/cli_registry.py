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
from rinkline.store import Spec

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
    # Growth: auctions, pricing, wifi, rainwater, photos, assets.
    "ice_auction",
    "dynamic_pricing",
    "guest_wifi",
    "rainwater",
    "team_photos",
    "asset_register",
    "equipment_lease",
    # Expansion: skateathon, film hire, polling, resale, snow, seeding.
    "charity_skateathon",
    "film_location",
    "polling_station",
    "ticket_resale",
    "snow_clearance",
    "tournament_seeding",
    # Horizon: laundry, grants, grease, PA, tours, activation,
    # and coach contracts.
    "kit_laundry",
    "grant_applications",
    "grease_interceptors",
    "public_address",
    "rink_tours",
    "sponsor_activation",
    "coach_contracts",
    # Venue depth: creche, blood drives, sensory room, esports,
    # kit repairs, cryotherapy, and laser shows.
    "creche",
    "blood_donation",
    "sensory_room",
    "esports_arena",
    "kit_repairs",
    "cryotherapy",
    "laser_show",
    # Venue depth next: broomball, jumbotron, cloakroom, apiary,
    # radon, vaccination clinic, and fireworks.
    "broomball",
    "jumbotron",
    "cloakroom",
    "apiary",
    "radon",
    "vaccination",
    "fireworks",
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
