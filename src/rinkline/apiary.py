"""Apiary: roof hives, mite counts, harvests, and honey sales.

Rules unique to this slice:
- Varroa is a share of a sampled bee count in basis points;
  past the threshold treatment is due, and treatment without a
  count over the threshold is refused — medicine follows the
  measurement, not the calendar.
- A harvest takes supers by whole grams and must leave the
  colony its winter stores; honey money is exact cents from
  grams and a per-kilo price with a floor under giveaways.
- Sales draw down harvested stock in the creating transaction,
  so the same jar cannot be sold twice.
- Hive locations and buyer names are sensitive: registers,
  positions, and the summary need a manager. Inspections are
  operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.apiary_services import (
    HARVEST_SPEC,
    HIVE_KINDS,
    HIVE_SPEC,
    INSPECTION_DAYS,
    INSPECTION_SPEC,
    MIN_WINTER_STORES_GRAMS,
    QUEEN_STATES,
    SALE_SPEC,
    SPECS,
    TREATMENT_KINDS,
    TREATMENT_SPEC,
    VARROA_TREAT_BASIS_POINTS,
    apiary_summary,
    grams_from_kg,
    harvest_honey,
    hive_position,
    honey_value_cents,
    inspection_due_at,
    inspection_due_list,
    quote_honey,
    record_inspection,
    sell_honey,
    treatment_due,
    varroa_basis_points,
    winter_ready,
)

__all__ = (
    "COMMANDS",
    "HARVEST_SPEC",
    "HIVE_KINDS",
    "HIVE_SPEC",
    "INSPECTION_DAYS",
    "INSPECTION_SPEC",
    "MIN_WINTER_STORES_GRAMS",
    "QUEEN_STATES",
    "SALE_SPEC",
    "SPECS",
    "TREATMENT_KINDS",
    "TREATMENT_SPEC",
    "VARROA_TREAT_BASIS_POINTS",
    "apiary_summary",
    "catalogue",
    "due",
    "grams_from_kg",
    "harvest",
    "harvest_honey",
    "harvests",
    "hive_add",
    "hive_position",
    "hives",
    "honey_value_cents",
    "inspect",
    "inspection_due_at",
    "inspection_due_list",
    "inspections",
    "position",
    "quote",
    "quote_honey",
    "record_inspection",
    "sale",
    "sales",
    "sell_honey",
    "summary",
    "treat",
    "treatment_due",
    "treatments",
    "varroa_basis_points",
    "winter_ready",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    hive_kinds=HIVE_KINDS,
    treatment_kinds=TREATMENT_KINDS,
    queen_states=QUEEN_STATES,
    inspection_days=INSPECTION_DAYS,
)
quote = commands.calculator(
    quote_honey, "grams:int", "price_cents_per_kg:int", "mites:int", "bees_sampled:int"
)
hives = commands.lister("apiary_hives", order="label", filters=("kind", "status"))
hive_add = commands.creator(
    "apiary_hives", ("label", "kind", "location_label", "supers", "installed_at")
)
inspect = commands.delegate(
    record_inspection,
    "hive_id:int",
    "inspected_at:datestr",
    "@actor",
    "queen_state",
    "frames_of_bees:int",
    "stores_grams:int",
    "bees_sampled:int",
    "mites:int",
)
inspections = commands.lister("apiary_inspections", order="inspected_at", int_filters=("hive_id",))
treat = commands.creator(
    "apiary_treatments",
    ("hive_id", "kind", "treated_at", "dose_grams", "cost_cents", "treated_by"),
)
treatments = commands.lister(
    "apiary_treatments", order="treated_at", filters=("kind",), int_filters=("hive_id",)
)
harvest = commands.delegate(
    harvest_honey,
    "hive_id:int",
    "harvested_at:datestr",
    "supers_taken:int",
    "honey_grams:int",
    "stores_left_grams:int",
    "price_cents_per_kg:int",
)
harvests = commands.lister("apiary_harvests", order="harvested_at", int_filters=("hive_id",))
sale = commands.delegate(
    sell_honey,
    "buyer_name",
    "buyer_email",
    "grams:int",
    "price_cents_per_kg:int",
    "sold_at:datestr",
)
sales = commands.lister("apiary_sales", order="sold_at")
due = commands.delegate(inspection_due_list, "at:date")
position = commands.delegate(hive_position, "hive_id:int")
summary = commands.delegate(apiary_summary, "window")

COMMANDS = commands.registry(
    "apiary",
    ("catalogue", "Hive and treatment kinds, queen states.", catalogue),
    ("quote", "Honey money and mite verdict.", quote),
    ("hives", "Hive register (manager).", hives),
    ("hive-add", "Install a hive (manager).", hive_add),
    ("inspect", "Inspect a hive, mites counted.", inspect),
    ("inspections", "Inspection register (manager).", inspections),
    ("treat", "Treat after a threshold count (manager).", treat),
    ("treatments", "Treatment register (manager).", treatments),
    ("harvest", "Harvest supers (manager).", harvest),
    ("harvests", "Harvest register (manager).", harvests),
    ("sale", "Sell harvested honey (manager).", sale),
    ("sales", "Sales register (manager).", sales),
    ("due", "Hives past inspection (manager).", due),
    ("position", "One hive's colony and honey (manager).", position),
    ("summary", "Apiary summary over a window (manager).", summary),
)
