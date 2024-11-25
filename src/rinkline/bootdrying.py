"""Boot drying: racks, cycles, and hygiene checks.

Rules unique to this slice:
- Hire boots dry between sessions on heated racks: a cycle is
  45 minutes at 40 C, and a pair returned wet cannot be reissued
  until a full cycle completes — the cycle log is the proof.
- A rack holds a stated number of pairs; loading past capacity
  is refused, because crowded boots stay damp.
- Energy per cycle is metered in watt-hours per pair; a cycle
  claiming under 20 Wh a pair did not heat anything and is
  refused as mis-metered.
- Racks are disinfected weekly; a rack past its disinfection
  date cannot take a new cycle until cleaned.
- Cycle registers name staff: operator records, manager reads.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

CYCLE_MINUTES = 45
CYCLE_TEMP_TENTHS_C = 400
MIN_WH_PER_PAIR = 20
DISINFECT_DAYS = 7


def cycle_energy_wh(pairs: int, wh_per_pair: int) -> int:
    if pairs < 1:
        raise ValidationError("pairs must be at least 1")
    if wh_per_pair < MIN_WH_PER_PAIR:
        raise ValidationError(f"a drying cycle uses at least {MIN_WH_PER_PAIR} Wh a pair")
    return pairs * wh_per_pair


def _rack(store: Store, rack_id: int) -> Record:
    return store.get("boot_drying_racks", rack_id)


def _validate_rack(_store: Store, values: Record) -> None:
    if int(values["capacity_pairs"]) < 1:
        raise ValidationError("capacity_pairs must be at least 1")


def _validate_cycle(store: Store, values: Record) -> None:
    if not creating(values):
        return
    rack = _rack(store, int(values["rack_id"]))
    if rack["status"] != "in_service":
        raise ConflictError(f"rack #{rack['id']} is {rack['status']}")
    if int(values["pairs"]) > int(rack["capacity_pairs"]):
        raise ValidationError(f"rack holds {rack['capacity_pairs']} pairs, not {values['pairs']}")
    started = parse_ts(str(values["started_at"]), "started_at")
    disinfected = parse_ts(str(rack["disinfected_at"]))
    if started > disinfected + timedelta(days=DISINFECT_DAYS):
        raise ConflictError(f"rack #{rack['id']} is past its disinfection date")
    expected_end = started + timedelta(minutes=CYCLE_MINUTES)
    if parse_ts(str(values["ends_at"]), "ends_at") != expected_end:
        raise ValidationError(
            f"a cycle runs {CYCLE_MINUTES} minutes; ends_at must be {format_ts(expected_end)}"
        )
    values["energy_wh"] = cycle_energy_wh(int(values["pairs"]), int(values["wh_per_pair"]))


def _validate_disinfection(store: Store, values: Record) -> None:
    rack = _rack(store, int(values["rack_id"]))
    if parse_ts(str(values["disinfected_at"])) < parse_ts(str(rack["installed_at"])):
        raise ValidationError("disinfected_at cannot precede installed_at")


RACK_SPEC = spec(
    "boot_drying_racks",
    code=text(max_length=20),
    location=text(max_length=60),
    capacity_pairs=count(minimum=1, maximum=200),
    installed_at=stamp(),
    disinfected_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_rack,
)

CYCLE_SPEC = spec(
    "boot_drying_cycles",
    rack_id=ref(),
    started_at=stamp(),
    ends_at=stamp(),
    pairs=count(minimum=1, maximum=200),
    wh_per_pair=count(minimum=1, maximum=1_000),
    energy_wh=count(minimum=0, maximum=1_000_000, default=0),
    loaded_by=text(),
    status=status("running", ("running", "complete", "aborted")),
    transitions={"running": ("complete", "aborted")},
    validate=_validate_cycle,
)

DISINFECTION_SPEC = spec(
    "boot_rack_disinfections",
    rack_id=ref(),
    disinfected_at=stamp(),
    chemical=text(max_length=60),
    cleaned_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_disinfection,
)

SPECS = {s.table: s for s in (RACK_SPEC, CYCLE_SPEC, DISINFECTION_SPEC)}


# -- service layer ---------------------------------------------------
def disinfect_rack(
    store: Store, rack_id: int, disinfected_at: str, chemical: str, cleaned_by: str
) -> Record:
    """Disinfect a rack and re-date it in the same transaction."""
    parse_ts(disinfected_at, "disinfected_at")
    with store.transaction():
        row = store.create(
            "boot_rack_disinfections",
            {
                "rack_id": rack_id,
                "disinfected_at": disinfected_at,
                "chemical": chemical,
                "cleaned_by": cleaned_by,
            },
        )
        store.update("boot_drying_racks", rack_id, {"disinfected_at": disinfected_at})
    return row


def rack_position(store: Store, rack_id: int, at: datetime) -> Record:
    """Capacity, disinfection freshness, and cycles for a rack."""
    rack = _rack(store, rack_id)
    cycles = [
        row
        for row in store.list("boot_drying_cycles", where={"rack_id": rack_id})
        if row["status"] in ("running", "complete")
    ]
    due = parse_ts(str(rack["disinfected_at"])) + timedelta(days=DISINFECT_DAYS)
    return {
        "rack_id": rack_id,
        "code": rack["code"],
        "status": rack["status"],
        "capacity_pairs": rack["capacity_pairs"],
        "cycles": len(cycles),
        "pairs_dried": commands.total_cents(cycles, "pairs"),
        "energy_wh": commands.total_cents(cycles, "energy_wh"),
        "disinfect_due_at": format_ts(due),
        "disinfect_overdue": at > due,
    }


def bootdrying_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Cycles, pairs, and energy over a window (manager)."""
    cycles = store.list_between(
        "boot_drying_cycles", "started_at", format_ts(start), format_ts(end)
    )
    complete = [row for row in cycles if row["status"] == "complete"]
    pairs = commands.total_cents(complete, "pairs")
    energy = commands.total_cents(complete, "energy_wh")
    return {
        "cycles": len(cycles),
        "completed": len(complete),
        "pairs_dried": pairs,
        "energy_wh": energy,
        "wh_per_pair": energy // pairs if pairs else None,
        "racks_in_service": store.count("boot_drying_racks", {"status": "in_service"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    cycle_minutes=CYCLE_MINUTES,
    cycle_temp_tenths_c=CYCLE_TEMP_TENTHS_C,
    min_wh_per_pair=MIN_WH_PER_PAIR,
    disinfect_days=DISINFECT_DAYS,
)
list_racks = commands.lister("boot_drying_racks", order="code", filters=("status", "location"))
add_rack = commands.creator(
    "boot_drying_racks",
    ("code", "location", "capacity_pairs", "installed_at", "disinfected_at"),
)
run_cycle = commands.creator(
    "boot_drying_cycles",
    ("rack_id", "started_at", "ends_at", "pairs", "wh_per_pair", "loaded_by"),
)
complete_cycle = commands.dated_transitioner("boot_drying_cycles", "complete")
list_cycles = commands.lister(
    "boot_drying_cycles", order="started_at", filters=("status",), int_filters=("rack_id",)
)
list_disinfections = commands.lister(
    "boot_rack_disinfections", order="disinfected_at", int_filters=("rack_id",)
)


@commands.options("rack_id", "at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Position of one drying rack at a date."""
    return rack_position(
        ctx.store,
        commands.require_int(args, "rack_id"),
        commands.require_date(args, "at"),
    )


@commands.options("rack_id", "disinfected_at", "chemical")
def disinfect(ctx: commands.Context, args: commands.Args) -> Record:
    """Disinfect a rack and re-date it."""
    return disinfect_rack(
        ctx.store,
        commands.require_int(args, "rack_id"),
        commands.require(args, "disinfected_at"),
        commands.require(args, "chemical"),
        ctx.actor.name,
    )


@commands.options("pairs", "wh_per_pair")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    pairs = commands.require_int(args, "pairs")
    per_pair = commands.require_int(args, "wh_per_pair")
    return {
        "pairs": pairs,
        "wh_per_pair": per_pair,
        "energy_wh": cycle_energy_wh(pairs, per_pair),
        "cycle_minutes": CYCLE_MINUTES,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Boot drying summary over a window (manager)."""
    start, end = commands.date_window(args)
    return bootdrying_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "bootdrying",
    ("catalogue", "Cycle length, temperature, hygiene interval.", catalogue),
    ("quote", "Energy for a drying cycle.", quote),
    ("racks", "Drying rack register.", list_racks),
    ("rack-add", "Register a drying rack (manager).", add_rack),
    ("position", "Rack position at a date.", position),
    ("cycle", "Run a drying cycle.", run_cycle),
    ("cycle-complete", "Complete a drying cycle.", complete_cycle),
    ("cycles", "Cycle register (manager).", list_cycles),
    ("disinfect", "Disinfect a rack.", disinfect),
    ("disinfections", "Disinfection register (manager).", list_disinfections),
    ("summary", "Boot drying summary over a window (manager).", summary),
)
