"""Flood water treatment: purity tests and stored batches.

Rules unique to this slice:
- Ice is only as clear as the water it is flooded with. A test
  measures hardness and total dissolved solids in exact parts
  per million and free chlorine in tenths of a part per million;
  the verdict is derived from the three together — clear only
  when all three are inside their bands, reject when any one
  passes its hard limit, caution between.
- A batch may only be produced from a unit whose latest test is
  at most seven days old and not a reject, checked inside the
  creating transaction. Treated water keeps for seventy-two
  hours; the expiry is computed from production, never typed,
  and using a batch after its expiry is refused by date, not
  by someone remembering to mark it expired.
- Production time for a stated volume at a unit's rated litres
  per hour is exact tenths of an hour, so a flood plan knows
  whether the tank can be ready before the session.
- Unit codes and test registers are plant records: operators
  test, produce, and use; registers and the summary are
  manager-only. The catalogue and production quote are public.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.flood_water_domain import BATCH_KEEP_HOURS as BATCH_KEEP_HOURS
from rinkline.flood_water_domain import BATCH_SPEC as BATCH_SPEC
from rinkline.flood_water_domain import CHLORINE_TENTHS_PPM as CHLORINE_TENTHS_PPM
from rinkline.flood_water_domain import HARDNESS_PPM as HARDNESS_PPM
from rinkline.flood_water_domain import SPECS as SPECS
from rinkline.flood_water_domain import TDS_PPM as TDS_PPM
from rinkline.flood_water_domain import TEST_MAX_AGE_DAYS as TEST_MAX_AGE_DAYS
from rinkline.flood_water_domain import TEST_SPEC as TEST_SPEC
from rinkline.flood_water_domain import UNIT_KINDS as UNIT_KINDS
from rinkline.flood_water_domain import UNIT_SPEC as UNIT_SPEC
from rinkline.flood_water_domain import VERDICTS as VERDICTS
from rinkline.flood_water_domain import batch_expiry as batch_expiry
from rinkline.flood_water_domain import production_hours_tenths as production_hours_tenths
from rinkline.flood_water_domain import water_verdict as water_verdict
from rinkline.flood_water_services import flood_summary as flood_summary
from rinkline.flood_water_services import produce_batch as produce_batch
from rinkline.flood_water_services import quote_production as quote_production
from rinkline.flood_water_services import record_test as record_test
from rinkline.flood_water_services import stock_position as stock_position
from rinkline.flood_water_services import use_batch as use_batch

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    unit_kinds=UNIT_KINDS,
    verdicts=VERDICTS,
    hardness_ppm=list(HARDNESS_PPM),
    tds_ppm=list(TDS_PPM),
    chlorine_tenths_ppm=list(CHLORINE_TENTHS_PPM),
    test_max_age_days=TEST_MAX_AGE_DAYS,
    batch_keep_hours=BATCH_KEEP_HOURS,
)
quote = commands.calculator(quote_production, "litres:int", "capacity_litres_per_hour:int")
list_units = commands.lister("water_units", order="code", filters=("kind", "status"))
add_unit = commands.creator(
    "water_units", ("code", "kind", "capacity_litres_per_hour", "installed_at")
)
retire_unit = commands.transitioner("water_units", "retired")
test = commands.delegate(
    record_test,
    "unit_id:int",
    "tested_at:datestr",
    "hardness_ppm:int",
    "tds_ppm:int",
    "chlorine_tenths_ppm:int",
)
list_tests = commands.lister(
    "water_tests", order="tested_at", filters=("verdict", "status"), int_filters=("unit_id",)
)
produce = commands.delegate(produce_batch, "unit_id:int", "produced_at:datestr", "litres:int")
list_batches = commands.lister(
    "water_batches", order="produced_at", filters=("status",), int_filters=("unit_id",)
)
use = commands.delegate(use_batch, "id:int", "used_at:datestr")
discard = commands.transitioner("water_batches", "discarded")
stock = commands.delegate(stock_position, "at:date")
summary = commands.delegate(flood_summary, "window")

COMMANDS = commands.registry(
    "floodwater",
    ("catalogue", "Unit kinds and purity bands.", catalogue),
    ("quote", "Production time for a volume.", quote),
    ("units", "Treatment unit register (manager).", list_units),
    ("unit-add", "Add a treatment unit (manager).", add_unit),
    ("unit-retire", "Retire a unit (manager).", retire_unit),
    ("test", "Record a purity test (operator).", test),
    ("tests", "Purity test register (manager).", list_tests),
    ("produce", "Produce a treated batch (operator).", produce),
    ("batches", "Batch register (manager).", list_batches),
    ("use", "Use a stored batch (operator).", use),
    ("discard", "Discard a batch (manager).", discard),
    ("stock", "Stored litres by freshness (manager).", stock),
    ("summary", "Flood water summary (manager).", summary),
)
