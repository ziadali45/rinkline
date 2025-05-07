"""Standby generator: the set that keeps the plant alive on a cut.

Rules unique to this slice:
- Capacity is exact kVA, load tests state the kVA actually
  carried, and a test passes only at 75 percent of rating or
  better for at least 30 minutes — a five-minute idle run proves
  the starter motor, not the set. A failed test marks the
  generator faulted in the same transaction.
- Fuel is tracked in exact litres against tank capacity. A
  delivery that would overfill the tank is refused, and runtime
  at full load is derived from the recorded burn rate in litres
  per hour tenths, never estimated in prose.
- Running hours only move forward: a test or service stating
  fewer hours than the last record is refused inside its
  transaction, so the hour meter cannot be wound back on paper.
- The set list is viewer-safe; fuel money, services, and the
  summary are manager work.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

FUEL_KINDS = ("diesel", "hvo", "lpg")
MIN_LOAD_BPS = 7_500
MIN_TEST_MINUTES = 30
SERVICE_INTERVAL_HOURS = 250


def load_bps(rated_kva: int, carried_kva: int) -> int:
    """Carried load as basis points of the set's rating."""
    if rated_kva <= 0:
        raise ValidationError("rated_kva must be positive")
    if carried_kva < 0:
        raise ValidationError("carried_kva cannot be negative")
    return carried_kva * 10_000 // rated_kva


def test_passes(rated_kva: int, carried_kva: int, minutes: int) -> bool:
    """Pass only under real load for a real duration."""
    return load_bps(rated_kva, carried_kva) >= MIN_LOAD_BPS and minutes >= MIN_TEST_MINUTES


def runtime_minutes(fuel_litres: int, burn_tenths_litres_per_hour: int) -> int:
    """Whole minutes the stated fuel lasts at the burn rate."""
    if burn_tenths_litres_per_hour <= 0:
        raise ValidationError("burn_tenths_litres_per_hour must be positive")
    if fuel_litres < 0:
        raise ValidationError("fuel_litres cannot be negative")
    return fuel_litres * 600 // burn_tenths_litres_per_hour


GENERATOR_SPEC = spec(
    "standby_generators",
    code=text(max_length=20),
    rated_kva=count(minimum=10, maximum=5_000),
    fuel_kind=text(choices=FUEL_KINDS),
    tank_litres=count(minimum=50, maximum=100_000),
    fuel_litres=count(maximum=100_000, default=0),
    burn_tenths_litres_per_hour=count(minimum=1, maximum=10_000),
    running_hours=count(maximum=1_000_000, default=0),
    status=status("ready", ("ready", "faulted", "servicing", "retired")),
    unique=("code",),
    transitions={
        "ready": ("faulted", "servicing", "retired"),
        "faulted": ("ready", "servicing", "retired"),
        "servicing": ("ready", "retired"),
    },
)

TEST_SPEC = recorded_spec(
    "generator_load_tests",
    generator_id=ref(),
    tested_at=stamp(),
    carried_kva=count(maximum=5_000),
    minutes=count(minimum=1, maximum=1_440),
    running_hours=count(maximum=1_000_000),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

FUEL_SPEC = recorded_spec(
    "generator_fuel_deliveries",
    generator_id=ref(),
    delivered_at=stamp(),
    litres=count(minimum=1, maximum=100_000),
    cost_cents=money(),
    supplier=text(max_length=80),
)

SERVICE_SPEC = recorded_spec(
    "generator_services",
    generator_id=ref(),
    serviced_at=stamp(),
    running_hours=count(maximum=1_000_000),
    work=text(max_length=160),
    cost_cents=money(),
    next_service_hours=count(maximum=1_000_000),
)

SPECS = specs_of(GENERATOR_SPEC, TEST_SPEC, FUEL_SPEC, SERVICE_SPEC)


# -- service layer ---------------------------------------------------
def register_generator(
    store: Store,
    code: str,
    rated_kva: int,
    fuel_kind: str,
    tank_litres: int,
    fuel_litres: int,
    burn_tenths_litres_per_hour: int,
) -> Record:
    """Register a set; opening fuel cannot pass the tank size."""
    if fuel_litres > tank_litres:
        raise ValidationError(f"fuel_litres {fuel_litres} passes tank capacity {tank_litres}")
    entry = store.add(
        "standby_generators",
        code=code,
        rated_kva=rated_kva,
        fuel_kind=fuel_kind,
        tank_litres=tank_litres,
        fuel_litres=fuel_litres,
        burn_tenths_litres_per_hour=burn_tenths_litres_per_hour,
    )
    entry["runtime_minutes"] = runtime_minutes(fuel_litres, burn_tenths_litres_per_hour)
    return entry


def _check_hours(generator: Record, running_hours: int) -> None:
    if running_hours < int(generator["running_hours"]):
        raise ConflictError(
            f"running_hours {running_hours} is under the recorded "
            f"{generator['running_hours']}; the meter does not run backwards"
        )


def load_test(
    store: Store,
    generator_id: int,
    tested_at: str,
    carried_kva: int,
    minutes: int,
    running_hours: int,
    operator_name: str,
) -> Record:
    """Run a load test; failure faults the set at once."""
    parse_ts(tested_at, "tested_at")
    with store.transaction():
        generator = store.get_in(
            "standby_generators", generator_id, ("ready", "faulted"), "generator"
        )
        _check_hours(generator, running_hours)
        passed = test_passes(int(generator["rated_kva"]), carried_kva, minutes)
        entry = store.add(
            "generator_load_tests",
            generator_id=generator_id,
            tested_at=tested_at,
            carried_kva=carried_kva,
            minutes=minutes,
            running_hours=running_hours,
            passed=1 if passed else 0,
            operator_name=operator_name,
        )
        store.update("standby_generators", generator_id, {"running_hours": running_hours})
        if passed and generator["status"] == "faulted":
            store.transition("standby_generators", generator_id, "ready")
        if not passed and generator["status"] == "ready":
            store.transition("standby_generators", generator_id, "faulted")
    entry["load_bps"] = load_bps(int(generator["rated_kva"]), carried_kva)
    entry["generator_status"] = store.get("standby_generators", generator_id)["status"]
    return entry


def deliver_fuel(
    store: Store,
    generator_id: int,
    delivered_at: str,
    litres: int,
    cost_cents: int,
    supplier: str,
) -> Record:
    """Take a fuel delivery; overfilling the tank is refused."""
    parse_ts(delivered_at, "delivered_at")
    with store.transaction():
        generator = store.get_in(
            "standby_generators", generator_id, ("ready", "faulted", "servicing"), "generator"
        )
        level = int(generator["fuel_litres"]) + litres
        if level > int(generator["tank_litres"]):
            raise ConflictError(
                f"delivery takes fuel to {level} litres, past the "
                f"{generator['tank_litres']} litre tank"
            )
        entry = store.add(
            "generator_fuel_deliveries",
            generator_id=generator_id,
            delivered_at=delivered_at,
            litres=litres,
            cost_cents=cost_cents,
            supplier=supplier,
        )
        store.update("standby_generators", generator_id, {"fuel_litres": level})
    entry["fuel_litres"] = level
    entry["runtime_minutes"] = runtime_minutes(level, int(generator["burn_tenths_litres_per_hour"]))
    return entry


def service_generator(
    store: Store,
    generator_id: int,
    serviced_at: str,
    running_hours: int,
    work: str,
    cost_cents: int,
) -> Record:
    """Service the set; next service is an exact hour mark."""
    parse_ts(serviced_at, "serviced_at")
    with store.transaction():
        generator = store.get_in(
            "standby_generators", generator_id, ("ready", "faulted", "servicing"), "generator"
        )
        _check_hours(generator, running_hours)
        entry = store.add(
            "generator_services",
            generator_id=generator_id,
            serviced_at=serviced_at,
            running_hours=running_hours,
            work=work,
            cost_cents=cost_cents,
            next_service_hours=running_hours + SERVICE_INTERVAL_HOURS,
        )
        store.update("standby_generators", generator_id, {"running_hours": running_hours})
        if generator["status"] != "ready":
            store.transition("standby_generators", generator_id, "ready")
    return entry


def generator_position(store: Store, generator_id: int) -> Record:
    """Fuel, runtime, hours, and the latest test verdict."""
    generator = store.get("standby_generators", generator_id)
    latest = store.latest(
        "generator_load_tests", where={"generator_id": generator_id}, order="tested_at"
    )
    return {
        "generator_id": generator_id,
        "code": generator["code"],
        "status": generator["status"],
        "fuel_litres": generator["fuel_litres"],
        "tank_litres": generator["tank_litres"],
        "runtime_minutes": runtime_minutes(
            int(generator["fuel_litres"]), int(generator["burn_tenths_litres_per_hour"])
        ),
        "running_hours": generator["running_hours"],
        "latest_test_passed": bool(latest["passed"]) if latest else None,
    }


def generator_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tests, failures, fuel litres and money, service money."""
    w = store.window(start, end)
    return {
        "load_tests": w.count("generator_load_tests", "tested_at"),
        "load_tests_failed": w.count("generator_load_tests", "tested_at", passed=0),
        "fuel_deliveries": w.count("generator_fuel_deliveries", "delivered_at"),
        "fuel_litres": w.total("generator_fuel_deliveries", "litres", "delivered_at"),
        "fuel_cost_cents": w.total("generator_fuel_deliveries", "cost_cents", "delivered_at"),
        "services": w.count("generator_services", "serviced_at"),
        "service_cost_cents": w.total("generator_services", "cost_cents", "serviced_at"),
        "generators_by_status": w.groups(
            "standby_generators", "status", ("ready", "faulted", "servicing", "retired")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    fuel_kinds=FUEL_KINDS,
    min_load_bps=MIN_LOAD_BPS,
    min_test_minutes=MIN_TEST_MINUTES,
    service_interval_hours=SERVICE_INTERVAL_HOURS,
)
list_generators = commands.lister(
    "standby_generators", order="code", filters=("fuel_kind", "status")
)
register = commands.delegate(
    register_generator,
    "code",
    "rated_kva:int",
    "fuel_kind",
    "tank_litres:int",
    "fuel_litres:int",
    "burn_tenths_litres_per_hour:int",
)
test = commands.delegate(
    load_test,
    "generator_id:int",
    "tested_at",
    "carried_kva:int",
    "minutes:int",
    "running_hours:int",
    "operator_name",
)
fuel = commands.delegate(
    deliver_fuel, "generator_id:int", "delivered_at", "litres:int", "cost_cents:int", "supplier"
)
service = commands.delegate(
    service_generator,
    "generator_id:int",
    "serviced_at",
    "running_hours:int",
    "work",
    "cost_cents:int",
)
position = commands.delegate(generator_position, "generator_id:int")
retire = commands.dated_transitioner("standby_generators", "retired")
summary = commands.delegate(generator_summary, "window")

COMMANDS = commands.registry(
    "generator",
    ("catalogue", "Fuel kinds and load-test limits.", catalogue),
    ("sets", "Standby generator sets.", list_generators),
    ("register", "Register a generator (manager).", register),
    ("load-test", "Run a load test under real load.", test),
    ("fuel", "Take a fuel delivery (manager).", fuel),
    ("service", "Service a generator (manager).", service),
    ("position", "Fuel, runtime, and hours for one set.", position),
    ("retire", "Retire a generator (manager).", retire),
    ("summary", "Generator summary (manager).", summary),
)
