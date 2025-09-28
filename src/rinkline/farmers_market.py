"""Farmers market: days, traders, pitches, hygiene, sales, and waste.

Rules unique to this slice:
- Pitch fees run per started metre of frontage, the site's total
  frontage is summed live, and a pitch label or a trader stands
  once per market day.
- A trader pitches only with a licence covering the whole day
  and insurance at or over the stated floor, checked in the
  booking transaction, never at the gate.
- Hygiene under seven thousand basis points fails inspection
  and suspends a checked-in pitch in the same transaction.
- Waste diversion derives from the stream: compost and
  recycling divert, landfill does not, weighed in whole grams.
- Trader names, takings, and money are sensitive: registers,
  sales, positions, and the summary need a manager. Check-in,
  inspections, and waste weighing are operator work; catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.farmers_market_services import DAY_SPEC as DAY_SPEC
from rinkline.farmers_market_services import DAY_STATUSES as DAY_STATUSES
from rinkline.farmers_market_services import HYGIENE_PASS_BASIS_POINTS as HYGIENE_PASS_BASIS_POINTS
from rinkline.farmers_market_services import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.farmers_market_services import MAX_MARKET_MINUTES as MAX_MARKET_MINUTES
from rinkline.farmers_market_services import MIN_INSURANCE_CENTS as MIN_INSURANCE_CENTS
from rinkline.farmers_market_services import PITCH_SPEC as PITCH_SPEC
from rinkline.farmers_market_services import PITCH_STATUSES as PITCH_STATUSES
from rinkline.farmers_market_services import SALES_SPEC as SALES_SPEC
from rinkline.farmers_market_services import SPECS as SPECS
from rinkline.farmers_market_services import TRADER_KINDS as TRADER_KINDS
from rinkline.farmers_market_services import TRADER_SPEC as TRADER_SPEC
from rinkline.farmers_market_services import TRADER_STATUSES as TRADER_STATUSES
from rinkline.farmers_market_services import WASTE_CATEGORIES as WASTE_CATEGORIES
from rinkline.farmers_market_services import WASTE_SPEC as WASTE_SPEC
from rinkline.farmers_market_services import basis_points as basis_points
from rinkline.farmers_market_services import book_pitch as book_pitch
from rinkline.farmers_market_services import cancel_pitch as cancel_pitch
from rinkline.farmers_market_services import card_share_basis_points as card_share_basis_points
from rinkline.farmers_market_services import check_in_pitch as check_in_pitch
from rinkline.farmers_market_services import day_position as day_position
from rinkline.farmers_market_services import grams_from_kg as grams_from_kg
from rinkline.farmers_market_services import hygiene_passes as hygiene_passes
from rinkline.farmers_market_services import market_summary as market_summary
from rinkline.farmers_market_services import pitch_fee_cents as pitch_fee_cents
from rinkline.farmers_market_services import pitch_refund_cents as pitch_refund_cents
from rinkline.farmers_market_services import quote_pitch as quote_pitch
from rinkline.farmers_market_services import record_inspection as record_inspection
from rinkline.farmers_market_services import record_sales as record_sales
from rinkline.farmers_market_services import record_waste as record_waste
from rinkline.farmers_market_services import traders_due as traders_due
from rinkline.farmers_market_services import (
    waste_diversion_basis_points as waste_diversion_basis_points,
)

# -- CLI layer -------------------------------------------------------
market_catalogue = commands.catalogue_of(
    trader_kinds=TRADER_KINDS,
    waste_categories=WASTE_CATEGORIES,
    hygiene_pass_basis_points=HYGIENE_PASS_BASIS_POINTS,
)
market_quote = commands.calculator(quote_pitch, "frontage_cm:int", "metre_cents:int")
market_days = commands.lister("market_days", order="starts_at", filters=("status",))
market_day_add = commands.creator(
    "market_days",
    ("title", "site_label", "starts_at", "ends_at", "metre_cents", "site_frontage_cm"),
)
market_traders = commands.lister("market_traders", order="name", filters=("kind", "status"))
market_trader_add = commands.creator(
    "market_traders", ("name", "email", "kind", "licence_expires_at", "insurance_cents")
)
market_book = commands.delegate(
    book_pitch, "day_id:int", "trader_id:int", "pitch_label", "frontage_cm:int"
)
market_pitches = commands.lister(
    "market_pitches", order="pitch_label", filters=("status",), int_filters=("day_id",)
)
market_cancel = commands.delegate(cancel_pitch, "id:int", "cancelled_at:datestr")
market_check_in = commands.delegate(check_in_pitch, "id:int", "at:datestr")
market_inspection = commands.delegate(
    record_inspection, "pitch_id:int", "inspected_at:datestr", "@actor", "hygiene_basis_points:int"
)
market_inspections = commands.lister(
    "market_inspections", order="inspected_at", filters=("status",), int_filters=("pitch_id",)
)
market_sales_record = commands.delegate(
    record_sales, "pitch_id:int", "reported_at:datestr", "takings_cents:int", "card_cents:int"
)
market_sales = commands.lister(
    "market_sales", order="reported_at", filters=("status",), int_filters=("pitch_id",)
)
market_waste_record = commands.delegate(
    record_waste, "day_id:int", "weighed_at:datestr", "category", "weight_grams:int"
)
market_waste = commands.lister(
    "market_waste", order="weighed_at", filters=("category", "status"), int_filters=("day_id",)
)
market_traders_due = commands.delegate(traders_due, "at:date", "within_days:int=30")
market_position = commands.delegate(day_position, "day_id:int")
market_summary_cmd = commands.delegate(market_summary, "window")

COMMANDS = commands.registry(
    "farmersmarket",
    ("catalogue", "Trader kinds and hygiene floor.", market_catalogue),
    ("quote", "Fee and started metres for a pitch.", market_quote),
    ("days", "Market day register (manager).", market_days),
    ("day-add", "Schedule a market day (manager).", market_day_add),
    ("traders", "Trader register (manager).", market_traders),
    ("trader-add", "Register a trader (manager).", market_trader_add),
    ("book", "Book a pitch (manager).", market_book),
    ("pitches", "Pitch register (manager).", market_pitches),
    ("pitch-cancel", "Cancel on the refund ladder (manager).", market_cancel),
    ("check-in", "Check a trader in.", market_check_in),
    ("inspection", "Inspect a pitch's hygiene.", market_inspection),
    ("inspections", "Inspection register (manager).", market_inspections),
    ("sales-record", "Record reported takings (manager).", market_sales_record),
    ("sales", "Sales register (manager).", market_sales),
    ("waste-record", "Weigh one waste stream.", market_waste_record),
    ("waste", "Waste register (manager).", market_waste),
    ("traders-due", "Licences lapsing soon (manager).", market_traders_due),
    ("position", "One day's pitches and takings (manager).", market_position),
    ("summary", "Market summary over a window (manager).", market_summary_cmd),
)
