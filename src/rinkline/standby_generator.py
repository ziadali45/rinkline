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

from rinkline import commands
from rinkline.standby_generator_services import (
    FUEL_KINDS,
    FUEL_SPEC,
    GENERATOR_SPEC,
    MIN_LOAD_BPS,
    MIN_TEST_MINUTES,
    SERVICE_INTERVAL_HOURS,
    SERVICE_SPEC,
    SPECS,
    TEST_SPEC,
    deliver_fuel,
    generator_position,
    generator_summary,
    load_bps,
    load_test,
    register_generator,
    runtime_minutes,
    service_generator,
    test_passes,
)

__all__ = (
    "COMMANDS",
    "FUEL_KINDS",
    "FUEL_SPEC",
    "GENERATOR_SPEC",
    "MIN_LOAD_BPS",
    "MIN_TEST_MINUTES",
    "SERVICE_INTERVAL_HOURS",
    "SERVICE_SPEC",
    "SPECS",
    "TEST_SPEC",
    "catalogue",
    "deliver_fuel",
    "fuel",
    "generator_position",
    "generator_summary",
    "list_generators",
    "load_bps",
    "load_test",
    "position",
    "register",
    "register_generator",
    "retire",
    "runtime_minutes",
    "service",
    "service_generator",
    "summary",
    "test",
    "test_passes",
)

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
