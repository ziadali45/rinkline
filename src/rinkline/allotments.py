"""Allotments: plots, tenants, tenancies, crops, and inspections.

Rules unique to this slice:
- Rent is per square metre plus a water standing charge, computed
  at letting and pinned on the tenancy; one tenant holds at most
  two plots and a let plot cannot be let again.
- Growing plantings claim plot area live, so a tenancy cannot sow
  more ground than the plot holds; harvest yield is stated
  against the handbook expectation in basis points.
- Inspection results are computed from cultivated and weed shares,
  never chosen by the inspector, and water usage is the exact
  meter difference in whole litres.
- Tenant names, emails, and rents are sensitive: registers,
  positions, and the summary need a manager. Sowing, harvesting,
  inspecting, and meter reading are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.allotments_domain import (
    CROPS,
    PLANTING_SPEC,
    PLOT_SPEC,
    SOILS,
    SPECS,
    TENANCY_SPEC,
    TENANT_SPEC,
    annual_rent_cents,
    basis_points,
    expected_yield_grams,
    grams_from_kg,
    inspection_result,
    plants_for_bed,
    waiting_priority_points,
    yield_basis_points,
)
from rinkline.allotments_services import (
    allotment_summary,
    end_tenancy,
    harvest_crop,
    inspect_plot,
    let_plot,
    plot_position,
    quote_allotment,
    read_water_meter,
    sow_crop,
    tenancies_due,
)

__all__ = [
    "CROPS",
    "PLANTING_SPEC",
    "PLOT_SPEC",
    "SOILS",
    "SPECS",
    "TENANCY_SPEC",
    "TENANT_SPEC",
    "allotment_summary",
    "annual_rent_cents",
    "basis_points",
    "end_tenancy",
    "expected_yield_grams",
    "grams_from_kg",
    "harvest_crop",
    "inspect_plot",
    "inspection_result",
    "let_plot",
    "plants_for_bed",
    "plot_position",
    "quote_allotment",
    "read_water_meter",
    "sow_crop",
    "tenancies_due",
    "waiting_priority_points",
    "yield_basis_points",
]

# -- CLI layer -------------------------------------------------------
allotment_catalogue = commands.catalogue_of(crops=CROPS, soils=SOILS)
allotment_quote = commands.calculator(
    quote_allotment, "area_m2:int", "water_connected:flag", "crop", "bed_length_cm:int"
)
allotment_plots = commands.lister("allotment_plots", order="code", filters=("soil", "status"))
allotment_plot_add = commands.creator(
    "allotment_plots", ("code", "area_m2", "soil", "water_connected", "shed")
)
allotment_tenants = commands.lister("allotment_tenants", order="name", filters=("status",))
allotment_tenant_add = commands.creator(
    "allotment_tenants", ("name", "email", "household_size", "distance_m", "joined_at")
)
allotment_let = commands.delegate(
    let_plot, "plot_id:int", "tenant_id:int", "starts_at:datestr", "ends_at:datestr"
)
allotment_tenancies = commands.lister(
    "allotment_tenancies", order="starts_at", filters=("status",), int_filters=("plot_id",)
)
allotment_tenancy_end = commands.delegate(end_tenancy, "tenancy_id:int", "ended_at:datestr")
allotment_sow = commands.delegate(
    sow_crop, "tenancy_id:int", "crop", "area_m2:int", "sown_at:datestr"
)
allotment_plantings = commands.lister(
    "allotment_plantings", order="sown_at", filters=("crop", "status")
)
allotment_harvest = commands.delegate(
    harvest_crop, "planting_id:int", "harvested_at:datestr", "harvested_grams:int"
)
allotment_inspect = commands.delegate(
    inspect_plot,
    "tenancy_id:int",
    "inspected_at:datestr",
    "inspector_name",
    "cultivated_bp:int",
    "weeds_bp:int",
)
allotment_inspections = commands.lister(
    "allotment_inspections", order="inspected_at", filters=("result", "status")
)
allotment_water_read = commands.delegate(
    read_water_meter, "plot_id:int", "read_at:datestr", "opening_litres:int", "closing_litres:int"
)
allotment_tenancies_due = commands.delegate(tenancies_due, "at:date", "within_days:int=90")
allotment_position = commands.delegate(plot_position, "plot_id:int")
allotment_summary_cmd = commands.delegate(allotment_summary, "window")

COMMANDS = commands.registry(
    "allotments",
    ("catalogue", "Crops and soil types.", allotment_catalogue),
    ("quote", "Rent, plants, and expected yield.", allotment_quote),
    ("plots", "Plot register (manager).", allotment_plots),
    ("plot-add", "Register a plot (manager).", allotment_plot_add),
    ("tenants", "Tenant register (manager).", allotment_tenants),
    ("tenant-add", "Register a tenant (manager).", allotment_tenant_add),
    ("let", "Let a vacant plot (manager).", allotment_let),
    ("tenancies", "Tenancy register (manager).", allotment_tenancies),
    ("tenancy-end", "End a tenancy (manager).", allotment_tenancy_end),
    ("sow", "Sow a crop.", allotment_sow),
    ("plantings", "Planting register (manager).", allotment_plantings),
    ("harvest", "Harvest a planting.", allotment_harvest),
    ("inspect", "Inspect a plot.", allotment_inspect),
    ("inspections", "Inspection register (manager).", allotment_inspections),
    ("water-read", "Read a water meter.", allotment_water_read),
    ("tenancies-due", "Tenancies ending soon (manager).", allotment_tenancies_due),
    ("position", "One plot's tenancy and harvest (manager).", allotment_position),
    ("summary", "Allotment summary over a window (manager).", allotment_summary_cmd),
)
