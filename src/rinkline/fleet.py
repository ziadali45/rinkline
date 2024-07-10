"""Yard fleet: resurfacers, forklifts, vans, fuel, and servicing.

Rules unique to this slice:
- Vehicles meter differently: road vehicles by odometer
  kilometres, plant by engine hours. Each vehicle declares its
  meter kind, and a fuel fill records the meter reading in that
  unit; a reading that goes backwards refuses.
- Fuel is whole millilitres and cost is exact cents, so
  consumption is integer arithmetic: millilitres per 100 km for
  road vehicles, millilitres per engine hour for plant.
- A fill larger than the tank, or consumption more than half
  again the vehicle's own rolling average, flags the fill for a
  manager: siphoning and leaks look exactly like that.
- Servicing is due by meter, not by calendar: each vehicle
  declares a service interval in its meter unit, and the due
  list sorts by how far past the interval each vehicle sits.
- Vehicle register is viewer-safe. Recording fuel needs an
  operator; adding vehicles, service sign-off, and the fuel
  report need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

VEHICLE_KINDS = ("resurfacer", "forklift", "van", "tractor", "sweeper")
METER_KINDS = ("odometer_km", "engine_hours")
FUEL_KINDS = ("diesel", "petrol", "lpg", "electric")
ANOMALY_RATIO_NUM = 3
ANOMALY_RATIO_DEN = 2


def consumption_ml_per_unit(fuel_ml: int, meter_delta: int) -> int:
    """Millilitres per meter unit, exact integer division."""
    if meter_delta <= 0:
        raise ValidationError("meter delta must be positive to price consumption")
    return fuel_ml // meter_delta


def _validate_vehicle(_store: Store, values: Record) -> None:
    kind = str(values["kind"])
    meter = str(values["meter_kind"])
    if kind in ("resurfacer", "forklift", "tractor") and meter != "engine_hours":
        raise ValidationError(f"a {kind} meters by engine_hours, not {meter}")
    if kind == "van" and meter != "odometer_km":
        raise ValidationError("a van meters by odometer_km")
    if str(values["fuel_kind"]) == "electric" and int(values["tank_capacity_ml"]) > 0:
        raise ValidationError("an electric vehicle has no fuel tank capacity")


def _fills(store: Store, vehicle_id: int) -> list[Record]:
    return [
        row
        for row in store.list("fuel_fills", where={"vehicle_id": vehicle_id}, order="filled_at")
        if row["status"] == "recorded"
    ]


def _validate_fill(store: Store, values: Record) -> None:
    vehicle = store.get("vehicles", int(values["vehicle_id"]))
    if values["status"] == "recorded" and vehicle["status"] == "retired":
        raise ConflictError(f"vehicle {vehicle['code']} is retired")
    if str(vehicle["fuel_kind"]) == "electric":
        raise ValidationError(f"vehicle {vehicle['code']} is electric; no fuel fills")
    if int(values["fuel_ml"]) > int(vehicle["tank_capacity_ml"]):
        raise ValidationError(
            f"{values['fuel_ml']} ml exceeds the {vehicle['tank_capacity_ml']} ml tank"
        )
    history = _fills(store, int(vehicle["id"]))
    previous = [row for row in history if row["id"] != values.get("id")]
    baseline = int(previous[-1]["meter_reading"]) if previous else int(vehicle["initial_meter"])
    if int(values["meter_reading"]) < baseline:
        raise ValidationError("meter reading goes backwards")


def _price_fill(store: Store, values: Record) -> None:
    _validate_fill(store, values)
    vehicle = store.get("vehicles", int(values["vehicle_id"]))
    history = _fills(store, int(vehicle["id"]))
    baseline = int(history[-1]["meter_reading"]) if history else int(vehicle["initial_meter"])
    delta = int(values["meter_reading"]) - baseline
    values["meter_delta"] = delta
    values["consumption_ml_per_unit"] = (
        consumption_ml_per_unit(int(values["fuel_ml"]), delta) if delta > 0 else 0
    )
    values["anomaly"] = 1 if _is_anomaly(history, values) else 0


def _is_anomaly(history: list[Record], values: Record) -> bool:
    rated = [int(row["consumption_ml_per_unit"]) for row in history if int(row["meter_delta"]) > 0]
    current = int(values["consumption_ml_per_unit"])
    if not rated or current == 0:
        return False
    average = sum(rated) // len(rated)
    return current * ANOMALY_RATIO_DEN > average * ANOMALY_RATIO_NUM


VEHICLE_SPEC = Spec(
    table="vehicles",
    fields=(
        text("code", max_length=24),
        text("kind", choices=VEHICLE_KINDS),
        text("meter_kind", choices=METER_KINDS),
        text("fuel_kind", choices=FUEL_KINDS),
        count("tank_capacity_ml", maximum=2_000_000, default=0),
        count("initial_meter", maximum=10**9, default=0),
        count("service_interval", minimum=1, maximum=10**9),
        count("last_service_meter", maximum=10**9, default=0),
        status("in_service", ("in_service", "workshop", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("workshop", "retired"),
        "workshop": ("in_service", "retired"),
    },
    validate=_validate_vehicle,
)

FILL_SPEC = Spec(
    table="fuel_fills",
    fields=(
        ref("vehicle_id"),
        stamp("filled_at"),
        count("fuel_ml", minimum=1, maximum=2_000_000),
        count("cost_cents", maximum=10_000_000, default=0),
        count("meter_reading", maximum=10**9),
        count("meter_delta", maximum=10**9, default=0),
        count("consumption_ml_per_unit", maximum=10**9, default=0),
        count("anomaly", maximum=1, default=0),
        text("driver_name", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_price_fill,
    before_update=_validate_fill,
)

SPECS = {spec.table: spec for spec in (VEHICLE_SPEC, FILL_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Vehicle and meter kinds; viewer-safe."""
    return {
        "vehicle_kinds": list(VEHICLE_KINDS),
        "meter_kinds": list(METER_KINDS),
        "fuel_kinds": list(FUEL_KINDS),
    }


add_vehicle = commands.creator(
    "vehicles",
    (
        "code",
        "kind",
        "meter_kind",
        "fuel_kind",
        "tank_capacity_ml",
        "initial_meter",
        "service_interval",
        "last_service_meter",
    ),
)
list_vehicles = commands.lister("vehicles", order="code", filters=("kind", "status"))
list_fills = commands.lister("fuel_fills", order="filled_at", filters=("status",))


@commands.options(
    "vehicle_id", "filled_at", "fuel_ml", "cost_cents", "meter_reading", "driver_name"
)
def fill(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "fuel_fills",
        {
            "vehicle_id": commands.require_int(args, "vehicle_id"),
            "filled_at": commands.require(args, "filled_at"),
            "fuel_ml": commands.require_int(args, "fuel_ml"),
            "cost_cents": commands.optional_int(args, "cost_cents", 0),
            "meter_reading": commands.require_int(args, "meter_reading"),
            "driver_name": commands.require(args, "driver_name"),
        },
    )


def _current_meter(store: Store, vehicle: Record) -> int:
    history = _fills(store, int(vehicle["id"]))
    if history:
        return int(history[-1]["meter_reading"])
    return int(vehicle["initial_meter"])


@commands.options("at")
def service_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Vehicles past their meter service interval (viewer)."""
    commands.require_date(args, "at")
    rows: list[Record] = []
    for vehicle in ctx.store.list("vehicles", order="code"):
        if vehicle["status"] == "retired":
            continue
        current = _current_meter(ctx.store, vehicle)
        since = current - int(vehicle["last_service_meter"])
        if since >= int(vehicle["service_interval"]):
            rows.append(
                {
                    "code": vehicle["code"],
                    "kind": vehicle["kind"],
                    "meter_kind": vehicle["meter_kind"],
                    "current_meter": current,
                    "past_interval_by": since - int(vehicle["service_interval"]),
                }
            )
    return sorted(rows, key=lambda row: -int(row["past_interval_by"]))


@commands.options("id", "at", "meter_reading")
def service(ctx: commands.Context, args: commands.Args) -> Record:
    """Manager signs off a service at an explicit meter reading."""
    vehicle = commands.get_guarded(
        ctx, "vehicles", args, ("in_service", "workshop"), "vehicle #{id} is {status}"
    )
    commands.require_date(args, "at")
    reading = commands.require_int(args, "meter_reading")
    if reading < _current_meter(ctx.store, vehicle):
        raise ValidationError("service meter reading is behind the last fill")
    with ctx.store.transaction():
        updated = ctx.store.update("vehicles", int(vehicle["id"]), {"last_service_meter": reading})
        if vehicle["status"] == "workshop":
            updated = ctx.store.transition("vehicles", int(vehicle["id"]), "in_service")
        return updated


@commands.options("id", "status", "at")
def vehicle_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("in_service", "workshop", "retired"):
        raise ValidationError(f"unknown vehicle status {target!r}")
    return ctx.store.transition("vehicles", commands.require_int(args, "id"), target)


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = [
        row
        for row in commands.window_rows(ctx.store, "fuel_fills", "filled_at", args)
        if row["status"] == "recorded"
    ]
    vehicles = {int(row["id"]): row for row in ctx.store.list("vehicles")}
    by_vehicle: dict[str, Record] = {}
    for row in rows:
        code = str(vehicles[int(row["vehicle_id"])]["code"])
        bucket = by_vehicle.setdefault(
            code, {"fills": 0, "fuel_ml": 0, "cost_cents": 0, "anomalies": 0}
        )
        bucket["fills"] += 1
        bucket["fuel_ml"] += int(row["fuel_ml"])
        bucket["cost_cents"] += int(row["cost_cents"])
        bucket["anomalies"] += int(row["anomaly"])
    _ = parse_ts
    return {
        "fills": len(rows),
        "by_vehicle": by_vehicle,
        "total_fuel_ml": sum(int(row["fuel_ml"]) for row in rows),
        "total_cost_cents": sum(int(row["cost_cents"]) for row in rows),
        "anomalies": sum(int(row["anomaly"]) for row in rows),
    }


COMMANDS = (
    commands.cmd("fleet catalogue", "Vehicle and meter kinds.", catalogue),
    commands.cmd("fleet vehicle-add", "Add a vehicle (manager).", add_vehicle),
    commands.cmd("fleet vehicles", "List vehicles.", list_vehicles),
    commands.cmd("fleet fill", "Record a fuel fill.", fill),
    commands.cmd("fleet fills", "List fuel fills (manager).", list_fills),
    commands.cmd("fleet service-due", "Vehicles past service interval.", service_due),
    commands.cmd("fleet service", "Sign off a service (manager).", service),
    commands.cmd("fleet status", "Workshop or retire (manager).", vehicle_status),
    commands.cmd("fleet summary", "Fuel totals by vehicle (manager).", summary),
)
