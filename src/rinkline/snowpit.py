"""Snow pit: resurfacer snow loads, melting, and drainage.

Rules unique to this slice:
- Every resurfacer dump is a load: snow volume in litres, melt
  water recovered in litres, and the energy used to melt it in
  watt-hours. Snow is roughly a third water by volume, so melt
  water above half the snow volume is a measurement error and is
  refused, not celebrated.
- Melting a litre of snow water takes about 93 watt-hours of
  latent heat; a load claiming far less energy than physics
  allows (under 60 Wh per litre) is refused as mis-metered.
- The pit drain is checked weekly: flow in litres per minute and
  a silt depth in millimetres. Silt over 100 mm blocks the drain
  record as overdue for clearing, and loads cannot be dumped
  while the last check says blocked.
- Pit capacity is stated in litres; a load that would take the
  unmelted balance past capacity is refused.
- Loads and energy costs are operational: operator records,
  manager reads the register and summary.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

PIT_CAPACITY_LITRES = 60_000
MAX_MELT_RATIO_BPS = 5_000
MIN_WH_PER_LITRE = 60
LATENT_WH_PER_LITRE = 93
SILT_LIMIT_MM = 100
DRAIN_CHECK_DAYS = 7


def melt_ratio_bps(snow_litres: int, meltwater_litres: int) -> int:
    if snow_litres < 1:
        raise ValidationError("snow_litres must be at least 1")
    if meltwater_litres < 0:
        raise ValidationError("meltwater_litres must not be negative")
    return meltwater_litres * 10_000 // snow_litres


def expected_energy_wh(meltwater_litres: int) -> int:
    if meltwater_litres < 0:
        raise ValidationError("meltwater_litres must not be negative")
    return meltwater_litres * LATENT_WH_PER_LITRE


def unmelted_litres(store: Store) -> int:
    loads = [row for row in store.list("snowpit_loads") if row["status"] == "recorded"]
    snow = commands.total_cents(loads, "snow_litres")
    melt = commands.total_cents(loads, "meltwater_litres")
    return snow - melt


def _last_drain_check(store: Store) -> Record | None:
    return store.latest("snowpit_drain_checks", order="checked_at")


def _validate_load(store: Store, values: Record) -> None:
    ratio = melt_ratio_bps(int(values["snow_litres"]), int(values["meltwater_litres"]))
    if ratio > MAX_MELT_RATIO_BPS:
        raise ValidationError(
            f"melt water is {ratio} bps of snow volume; over {MAX_MELT_RATIO_BPS} "
            "is a measurement error"
        )
    melt = int(values["meltwater_litres"])
    if melt and int(values["energy_wh"]) < melt * MIN_WH_PER_LITRE:
        raise ValidationError(
            f"energy_wh below {MIN_WH_PER_LITRE} Wh per litre melted is mis-metered"
        )
    if creating(values):
        check = _last_drain_check(store)
        if check is not None and check["status"] == "blocked":
            raise ConflictError("the pit drain is blocked; clear it before dumping")
        balance = unmelted_litres(store) + int(values["snow_litres"]) - melt
        if balance > PIT_CAPACITY_LITRES:
            raise ConflictError(
                f"load would take the pit to {balance} litres, past its "
                f"{PIT_CAPACITY_LITRES} litre capacity"
            )


def _validate_drain_check(_store: Store, values: Record) -> None:
    if int(values["silt_mm"]) > SILT_LIMIT_MM and values["status"] == "clear":
        values["status"] = "blocked"
    if int(values["flow_litres_per_minute"]) == 0 and values["status"] == "clear":
        raise ValidationError("a drain with no flow is not clear")


def _validate_clearing(store: Store, values: Record) -> None:
    if not creating(values):
        return
    check = _last_drain_check(store)
    if check is None or check["status"] != "blocked":
        raise ConflictError("no blocked drain check to clear")
    if parse_ts(str(values["cleared_at"])) < parse_ts(str(check["checked_at"])):
        raise ValidationError("cleared_at cannot precede the blocked check")


LOAD_SPEC = spec(
    "snowpit_loads",
    dumped_at=stamp(),
    machine=text(choices=("resurfacer_1", "resurfacer_2")),
    snow_litres=count(minimum=1, maximum=20_000),
    meltwater_litres=count(minimum=0, maximum=20_000),
    energy_wh=count(minimum=0, maximum=10_000_000),
    dumped_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_load,
)

DRAIN_SPEC = spec(
    "snowpit_drain_checks",
    checked_at=stamp(),
    checked_by=text(),
    flow_litres_per_minute=count(minimum=0, maximum=1_000),
    silt_mm=count(minimum=0, maximum=1_000),
    status=status("clear", ("clear", "blocked")),
    transitions={"clear": ("blocked",), "blocked": ("clear",)},
    validate=_validate_drain_check,
)

CLEARING_SPEC = spec(
    "snowpit_clearings",
    drain_check_id=ref(),
    cleared_at=stamp(),
    cleared_by=text(),
    silt_removed_kg=count(minimum=0, maximum=10_000),
    cost_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_clearing,
)

SPECS = {s.table: s for s in (LOAD_SPEC, DRAIN_SPEC, CLEARING_SPEC)}


# -- service layer ---------------------------------------------------
def pit_position(store: Store, at: datetime) -> Record:
    """Unmelted balance, drain state, and check freshness."""
    check = _last_drain_check(store)
    balance = unmelted_litres(store)
    check_due = None
    if check is not None:
        check_due = format_ts(parse_ts(str(check["checked_at"])) + timedelta(days=DRAIN_CHECK_DAYS))
    return {
        "unmelted_litres": balance,
        "capacity_litres": PIT_CAPACITY_LITRES,
        "fill_bps": balance * 10_000 // PIT_CAPACITY_LITRES,
        "drain_status": check["status"] if check else "unchecked",
        "last_check_at": check["checked_at"] if check else None,
        "next_check_due_at": check_due,
        "check_overdue": check is None or at > parse_ts(str(check_due)),
    }


def clear_drain(
    store: Store,
    cleared_at: str,
    cleared_by: str,
    silt_removed_kg: int,
    cost_cents: int,
) -> Record:
    """Clear a blocked drain; check flips to clear atomically."""
    parse_ts(cleared_at, "cleared_at")
    check = _last_drain_check(store)
    if check is None:
        raise ConflictError("no drain check on record")
    with store.transaction():
        row = store.create(
            "snowpit_clearings",
            {
                "drain_check_id": check["id"],
                "cleared_at": cleared_at,
                "cleared_by": cleared_by,
                "silt_removed_kg": silt_removed_kg,
                "cost_cents": cost_cents,
            },
        )
        store.transition("snowpit_drain_checks", int(check["id"]), "clear")
    return row


def snowpit_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loads, melt water, and energy over a window (manager)."""
    loads = store.list_between(
        "snowpit_loads",
        "dumped_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    snow = commands.total_cents(loads, "snow_litres")
    melt = commands.total_cents(loads, "meltwater_litres")
    energy = commands.total_cents(loads, "energy_wh")
    return {
        "loads": len(loads),
        "snow_litres": snow,
        "meltwater_litres": melt,
        "melt_ratio_bps": melt_ratio_bps(snow, melt) if snow else 0,
        "energy_wh": energy,
        "energy_kwh_tenths": energy // 100,
        "expected_energy_wh": expected_energy_wh(melt),
        "unmelted_litres": unmelted_litres(store),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    pit_capacity_litres=PIT_CAPACITY_LITRES,
    max_melt_ratio_bps=MAX_MELT_RATIO_BPS,
    latent_wh_per_litre=LATENT_WH_PER_LITRE,
    silt_limit_mm=SILT_LIMIT_MM,
    drain_check_days=DRAIN_CHECK_DAYS,
)
dump = commands.creator(
    "snowpit_loads",
    ("dumped_at", "machine", "snow_litres", "meltwater_litres", "energy_wh", "dumped_by"),
)
list_loads = commands.lister("snowpit_loads", order="dumped_at", filters=("machine", "status"))
drain_check = commands.creator(
    "snowpit_drain_checks",
    ("checked_at", "checked_by", "flow_litres_per_minute", "silt_mm", "status"),
)
list_checks = commands.lister("snowpit_drain_checks", order="checked_at", filters=("status",))
list_clearings = commands.lister("snowpit_clearings", order="cleared_at")


@commands.options("at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Pit balance and drain state at a date."""
    return pit_position(ctx.store, commands.require_date(args, "at"))


@commands.options("cleared_at", "silt_removed_kg", "cost_cents")
def clear(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a blocked pit drain (manager)."""
    return clear_drain(
        ctx.store,
        commands.require(args, "cleared_at"),
        ctx.actor.name,
        commands.require_int(args, "silt_removed_kg"),
        commands.optional_int(args, "cost_cents", 0),
    )


@commands.options("snow_litres", "meltwater_litres")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    snow = commands.require_int(args, "snow_litres")
    melt = commands.require_int(args, "meltwater_litres")
    return {
        "snow_litres": snow,
        "meltwater_litres": melt,
        "melt_ratio_bps": melt_ratio_bps(snow, melt),
        "expected_energy_wh": expected_energy_wh(melt),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Snow pit summary over a window (manager)."""
    start, end = commands.date_window(args)
    return snowpit_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "snowpit",
    ("catalogue", "Pit capacity, melt physics, silt limit.", catalogue),
    ("quote", "Melt ratio and expected energy for a load.", quote),
    ("dump", "Record a snow load.", dump),
    ("loads", "Load register (manager).", list_loads),
    ("position", "Pit balance and drain state.", position),
    ("drain-check", "Record a drain check.", drain_check),
    ("drain-checks", "Drain check register (manager).", list_checks),
    ("clear", "Clear a blocked drain (manager).", clear),
    ("clearings", "Clearing register (manager).", list_clearings),
    ("summary", "Snow pit summary over a window (manager).", summary),
)
