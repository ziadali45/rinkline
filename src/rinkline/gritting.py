"""Winter gritting: salt, forecasts, and the car park surface.

Rules unique to this slice:
- Gritting is triggered by forecast road-surface temperature, not
  air temperature and not habit: at or under 1.0 C surface, salt
  goes down before the freeze; a run recorded against a warmer
  forecast needs a recorded reason.
- Salt quantity is exact: spread rate in grams per square metre
  times treated area, rounded up to whole kilograms, and stock
  cannot go negative. A run that would pass stock is refused
  inside the same transaction that would have deducted it.
- Residual salt counts: a second run inside the residual window
  after rain-free hours uses the reduced rate, computed here,
  so the car park is not salted twice at full rate by rota.
- The salt barn stock is reconciled by delivery and usage; a
  delivery cannot pass barn capacity, and stock on hand is the
  stored figure every run and delivery moves exactly once.
- Spreaders are calibrated against a target rate: the measured
  rate from a tray test must sit within the stated tolerance
  percent, or the calibration is recorded as failed and the
  spreader is flagged in the summary until it passes.
- Stock cover is computed, not felt: days of stock at the
  average run size in the window, and a reorder quantity that
  refills to capacity, both in exact kilograms.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Routes and trigger are viewer-safe. Runs and calibrations
  need an operator; deliveries, stock, calibrations register,
  and the season summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.gritting_services import (
    BARN_SPEC,
    CALIBRATION_SPEC,
    CALIBRATION_TOLERANCE_PCT,
    DELIVERY_SPEC,
    FULL_RATE_G_PER_M2,
    RESIDUAL_RATE_G_PER_M2,
    RESIDUAL_WINDOW_HOURS,
    ROUTES,
    RUN_SPEC,
    SPECS,
    TRIGGER_SURFACE_TENTHS_C,
    calibration_error_pct,
    calibration_passes,
    rate_for,
    record_calibration,
    record_delivery,
    record_run,
    salt_kg,
    season_summary,
    stock_cover_runs,
)
from rinkline.store import Record

__all__ = (
    "BARN_SPEC",
    "CALIBRATION_SPEC",
    "CALIBRATION_TOLERANCE_PCT",
    "COMMANDS",
    "DELIVERY_SPEC",
    "FULL_RATE_G_PER_M2",
    "RESIDUAL_RATE_G_PER_M2",
    "RESIDUAL_WINDOW_HOURS",
    "ROUTES",
    "RUN_SPEC",
    "SPECS",
    "TRIGGER_SURFACE_TENTHS_C",
    "calibration_error_pct",
    "calibration_passes",
    "rate_for",
    "record_calibration",
    "record_delivery",
    "record_run",
    "salt_kg",
    "season_summary",
    "stock_cover_runs",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    routes=ROUTES,
    trigger_surface_tenths_c=TRIGGER_SURFACE_TENTHS_C,
    full_rate_g_per_m2=FULL_RATE_G_PER_M2,
    residual_rate_g_per_m2=RESIDUAL_RATE_G_PER_M2,
    calibration_tolerance_pct=CALIBRATION_TOLERANCE_PCT,
)
add_barn = commands.creator("salt_barns", ("name", "capacity_kg", "stock_kg"))
list_barns = commands.lister("salt_barns", order="name", filters=("status",))
list_calibrations = commands.lister(
    "gritting_calibrations", order="calibrated_at", filters=("status", "verdict")
)


@commands.options(
    "barn_id", "ran_at", "route", "area_m2", "forecast_surface_tenths_c", "reason", "rained_since"
)
def run(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a gritting run; rate and salt computed, stock exact."""
    commands.require_date(args, "ran_at")
    return record_run(
        ctx.store,
        commands.require_int(args, "barn_id"),
        args["ran_at"],
        commands.require(args, "route"),
        commands.require_int(args, "area_m2"),
        commands.require_int(args, "forecast_surface_tenths_c"),
        commands.optional(args, "reason"),
        commands.flag_value(args, "rained_since"),
    )


@commands.options("barn_id", "delivered_at", "kg", "cost_cents", "supplier_ref")
def deliver(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a salt delivery into the barn (manager)."""
    commands.require_date(args, "delivered_at")
    return record_delivery(
        ctx.store,
        commands.require_int(args, "barn_id"),
        args["delivered_at"],
        commands.require_int(args, "kg"),
        commands.optional_int(args, "cost_cents", 0),
        commands.require(args, "supplier_ref"),
    )


@commands.options("spreader_code", "calibrated_at", "target_g_per_m2", "measured_g_per_m2")
def calibrate(ctx: commands.Context, args: commands.Args) -> Record:
    """Tray-test a spreader against its target rate."""
    commands.require_date(args, "calibrated_at")
    return record_calibration(
        ctx.store,
        commands.require(args, "spreader_code"),
        args["calibrated_at"],
        commands.require_int(args, "target_g_per_m2"),
        commands.require_int(args, "measured_g_per_m2"),
        ctx.actor.name,
    )


@commands.options("area_m2", "residual")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Salt needed for an area at full or residual rate."""
    area = commands.require_int(args, "area_m2")
    rate = RESIDUAL_RATE_G_PER_M2 if commands.flag_value(args, "residual") else FULL_RATE_G_PER_M2
    return {"area_m2": area, "rate_g_per_m2": rate, "salt_kg": salt_kg(area, rate)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Season salt usage and cost over a window (manager)."""
    start, end = commands.date_window(args)
    return season_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "gritting",
    ("catalogue", "Routes and trigger.", catalogue),
    ("quote", "Salt needed for an area.", quote),
    ("run", "Record a gritting run.", run),
    ("calibrate", "Tray-test a spreader.", calibrate),
    ("barns", "Salt barns (manager).", list_barns),
    ("barn-add", "Add a salt barn (manager).", add_barn),
    ("deliver", "Salt delivery (manager).", deliver),
    ("calibrations", "Spreader calibrations (manager).", list_calibrations),
    ("summary", "Season summary (manager).", summary),
)
