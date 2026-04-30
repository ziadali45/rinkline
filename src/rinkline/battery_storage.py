"""Battery storage: charge windows, cycles, and state of health.

Rules unique to this slice:
- State of charge is exact kWh tenths between the reserve floor
  and usable capacity. A discharge that would pass the floor, or
  a charge that would pass capacity, is refused whole.
- Round-trip efficiency is accounted per cycle: energy out over
  energy in, in basis points, and a cycle under the efficiency
  floor raises a degradation flag on the unit.
- Equivalent full cycles accumulate from throughput, and state of
  health is nameplate capacity minus measured fade; a unit under
  the health floor cannot be dispatched for peak shaving.
- Dispatch windows cannot overlap on one unit, and a window that
  promises more energy than the unit holds above its floor is
  refused at booking time, not discovered at delivery.
- Unit names and capacities are viewer-safe. Charging and
  discharging need an operator; units, dispatch, and the savings
  summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import overlaps, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, specs_of, stamp, status, text

CHEMISTRIES = ("lfp", "nmc", "lead_acid", "flow")
EFFICIENCY_FLOOR_BPS = 8_000
HEALTH_FLOOR_PCT = 70
RESERVE_FLOOR_PCT = 10


def reserve_floor_tenths(capacity_tenths: int) -> int:
    """Reserve floor in kWh tenths, rounded up so it never shrinks."""
    return -(-capacity_tenths * RESERVE_FLOOR_PCT // 100)


def efficiency_bps(energy_in_tenths: int, energy_out_tenths: int) -> int:
    """Round-trip efficiency in basis points, exact integer floor."""
    if energy_in_tenths < 1:
        raise ValidationError("energy_in_tenths must be at least 1")
    return energy_out_tenths * 10_000 // energy_in_tenths


def equivalent_full_cycles(throughput_tenths: int, capacity_tenths: int) -> int:
    """Whole equivalent full cycles from lifetime throughput."""
    if capacity_tenths < 1:
        raise ValidationError("capacity must be at least 1")
    return throughput_tenths // (2 * capacity_tenths)


def _validate_unit(_store: Store, values: Record) -> None:
    if int(values["charge_tenths"]) > int(values["capacity_tenths"]):
        raise ValidationError("charge exceeds usable capacity")
    if not 0 <= int(values["health_pct"]) <= 100:
        raise ValidationError("health_pct must be 0-100")


def _validate_dispatch(store: Store, values: Record) -> None:
    unit = store.get("battery_units", int(values["unit_id"]))
    if int(unit["health_pct"]) < HEALTH_FLOOR_PCT and "id" not in values:
        raise ConflictError(f"unit {unit['code']} health is under the dispatch floor")
    available = int(unit["charge_tenths"]) - reserve_floor_tenths(int(unit["capacity_tenths"]))
    if int(values["promised_tenths"]) > available and "id" not in values:
        raise ValidationError(f"dispatch promises more than the {available} tenths above reserve")
    starts, ends = parse_ts(str(values["starts_at"])), parse_ts(str(values["ends_at"]))
    if ends <= starts:
        raise ValidationError("dispatch ends_at must be after starts_at")
    for other in store.list("battery_dispatches", where={"unit_id": values["unit_id"]}):
        if other["id"] == values.get("id") or other["status"] == "cancelled":
            continue
        if overlaps(
            starts, ends, parse_ts(str(other["starts_at"])), parse_ts(str(other["ends_at"]))
        ):
            raise ConflictError("dispatch window overlaps another on this unit")


UNIT_SPEC = Spec(
    table="battery_units",
    fields=(
        text("code", max_length=20),
        text("chemistry", choices=CHEMISTRIES),
        count("capacity_tenths", minimum=1, maximum=10_000_000),
        count("charge_tenths", maximum=10_000_000, default=0),
        count("health_pct", minimum=0, maximum=100, default=100),
        count("throughput_tenths", maximum=100_000_000, default=0),
        status("idle", ("idle", "charging", "discharging", "fault", "retired")),
    ),
    unique=("code",),
    transitions={
        "idle": ("charging", "discharging", "fault", "retired"),
        "charging": ("idle", "fault"),
        "discharging": ("idle", "fault"),
        "fault": ("idle", "retired"),
    },
    validate=_validate_unit,
)

CYCLE_SPEC = Spec(
    table="battery_cycles",
    fields=(
        ref("unit_id"),
        stamp("started_at"),
        stamp("ended_at"),
        count("energy_in_tenths", maximum=10_000_000),
        count("energy_out_tenths", maximum=10_000_000),
        money("saving_cents", default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

DISPATCH_SPEC = Spec(
    table="battery_dispatches",
    fields=(
        ref("unit_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("promised_tenths", minimum=1, maximum=10_000_000),
        count("delivered_tenths", maximum=10_000_000, default=0),
        status("booked", ("booked", "delivered", "short", "cancelled")),
    ),
    transitions={"booked": ("delivered", "short", "cancelled")},
    validate=_validate_dispatch,
)

SPECS = specs_of(UNIT_SPEC, CYCLE_SPEC, DISPATCH_SPEC)

catalogue = commands.catalogue_of(
    chemistries=CHEMISTRIES,
    efficiency_floor_bps=EFFICIENCY_FLOOR_BPS,
    health_floor_pct=HEALTH_FLOOR_PCT,
    reserve_floor_pct=RESERVE_FLOOR_PCT,
)
add_unit = commands.creator(
    "battery_units", ("code", "chemistry", "capacity_tenths", "charge_tenths", "health_pct")
)
list_units = commands.lister("battery_units", order="code", filters=("status",))
book_dispatch = commands.creator(
    "battery_dispatches", ("unit_id", "starts_at", "ends_at", "promised_tenths")
)


@commands.options("unit_id", "at", "energy_tenths", "direction")
def move(ctx: commands.Context, args: commands.Args) -> Record:
    """Charge or discharge a unit within floor and capacity, exact."""
    unit = ctx.store.get("battery_units", commands.require_int(args, "unit_id"))
    commands.require_date(args, "at")
    energy = commands.require_int(args, "energy_tenths")
    if energy < 1:
        raise ValidationError("energy_tenths must be at least 1")
    direction = commands.require(args, "direction")
    charge = int(unit["charge_tenths"])
    if direction == "charge":
        if charge + energy > int(unit["capacity_tenths"]):
            raise ValidationError("charge would pass usable capacity")
        new_charge = charge + energy
    elif direction == "discharge":
        floor = reserve_floor_tenths(int(unit["capacity_tenths"]))
        if charge - energy < floor:
            raise ValidationError(f"discharge would pass the {floor} reserve floor")
        new_charge = charge - energy
    else:
        raise ValidationError(f"unknown direction {direction!r}")
    done = ctx.store.update(
        "battery_units",
        int(unit["id"]),
        {"charge_tenths": new_charge, "throughput_tenths": int(unit["throughput_tenths"]) + energy},
    )
    done["direction"] = direction
    done["equivalent_full_cycles"] = equivalent_full_cycles(
        int(done["throughput_tenths"]), int(unit["capacity_tenths"])
    )
    return done


@commands.options(
    "unit_id", "started_at", "ended_at", "energy_in_tenths", "energy_out_tenths", "saving_cents"
)
def record_cycle(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a full cycle; efficiency under the floor is flagged."""
    unit = ctx.store.get("battery_units", commands.require_int(args, "unit_id"))
    commands.require_date(args, "started_at")
    commands.require_date(args, "ended_at")
    energy_in = commands.require_int(args, "energy_in_tenths")
    energy_out = commands.require_int(args, "energy_out_tenths")
    if energy_out > energy_in:
        raise ValidationError("a cycle cannot return more than it took")
    entry = ctx.store.create(
        "battery_cycles",
        {
            "unit_id": unit["id"],
            "started_at": args["started_at"],
            "ended_at": args["ended_at"],
            "energy_in_tenths": energy_in,
            "energy_out_tenths": energy_out,
            "saving_cents": commands.optional_int(args, "saving_cents", 0),
        },
    )
    entry["efficiency_bps"] = efficiency_bps(energy_in, energy_out)
    entry["degraded"] = entry["efficiency_bps"] < EFFICIENCY_FLOOR_BPS
    return entry


@commands.options("id", "delivered_tenths", "at")
def deliver(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a dispatch as delivered or short against its promise."""
    commands.require_date(args, "at")
    dispatch = ctx.store.get("battery_dispatches", commands.require_int(args, "id"))
    delivered = commands.require_int(args, "delivered_tenths")
    target = "delivered" if delivered >= int(dispatch["promised_tenths"]) else "short"
    return ctx.store.transition(
        "battery_dispatches", int(dispatch["id"]), target, {"delivered_tenths": delivered}
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Throughput, savings, and dispatch reliability (manager)."""
    # Every figure is a bound SQL aggregate: the summary used to
    # load all units, dispatches, and windowed cycles to fold in
    # Python, so a growing register slowed the board report.
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    energy_in = window.total("battery_cycles", "energy_in_tenths", "started_at", status="recorded")
    energy_out = window.total(
        "battery_cycles", "energy_out_tenths", "started_at", status="recorded"
    )
    return {
        "units": ctx.store.count("battery_units"),
        "stored_kwh_tenths": ctx.store.sum_field("battery_units", "charge_tenths"),
        "capacity_kwh_tenths": ctx.store.sum_field("battery_units", "capacity_tenths"),
        "cycles": window.count("battery_cycles", "started_at", status="recorded"),
        "efficiency_bps": efficiency_bps(energy_in, energy_out) if energy_in else 0,
        "saving_cents": window.total(
            "battery_cycles", "saving_cents", "started_at", status="recorded"
        ),
        "dispatches_delivered": ctx.store.count("battery_dispatches", {"status": "delivered"}),
        "dispatches_short": ctx.store.count("battery_dispatches", {"status": "short"}),
        "units_under_health_floor": ctx.store.count_compared(
            "battery_units", "health_pct", "<", HEALTH_FLOOR_PCT
        ),
    }


COMMANDS = (
    commands.cmd("battery catalogue", "Chemistries and floors.", catalogue),
    commands.cmd("battery units", "List battery units.", list_units),
    commands.cmd("battery unit-add", "Add a unit (manager).", add_unit),
    commands.cmd("battery move", "Charge or discharge a unit.", move),
    commands.cmd("battery cycle", "Record a full cycle.", record_cycle),
    commands.cmd("battery dispatch", "Book a dispatch (manager).", book_dispatch),
    commands.cmd("battery deliver", "Close a dispatch.", deliver),
    commands.cmd("battery summary", "Storage savings summary (manager).", summary),
)
