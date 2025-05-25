"""Rooftop solar: generation, self-consumption, and export.

Rules unique to this slice:
- Energy is recorded in tenths of a kWh from meter readings that
  only move forward. Generation for a period is the meter delta,
  never a typed total that could disagree with the meter.
- Self-consumption cannot pass generation plus grid import, and
  export cannot pass generation; the three flows must balance
  exactly: generated + imported = consumed + exported. The check
  runs in the creating transaction, so an unbalanced reading
  leaves no row behind for a later report to trip over.
- A panel string reporting under half its expected yield for its
  rated capacity is flagged for inspection, with the expected
  yield from peak-sun hours the operator supplies explicitly.
- Export is paid at the feed-in rate recorded on the reading, so
  a rate change never rewrites an earlier period's earnings.
  Earnings use exact integer cents with half-up rounding stated
  in one place, never float money.
- Soiling is measured, not guessed: a cleaning records the
  soiling percent before and after, and the recovered yield is
  estimated from the string's rated capacity and the exact
  percent recovered. A cleaning that leaves the panels dirtier
  than it found them is refused as a recording error.
- Strings are due a cleaning on a fixed interval from install
  or last cleaning, whichever is later; the due list is driven
  by an explicit ``--at`` date and names days overdue exactly.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Array layout and rates are viewer-safe. Readings and cleanings
  need an operator; strings, inspections, the cleaning register,
  and earnings need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.solar_services import (
    CLEANING_INTERVAL_DAYS,
    CLEANING_METHODS,
    CLEANING_SPEC,
    DEFAULT_FEED_IN_CENTS,
    INSPECTION_SPEC,
    LOW_YIELD_FRACTION,
    ORIENTATIONS,
    READING_SPEC,
    SPECS,
    STRING_SPEC,
    cleaning_due,
    cleaning_due_at,
    expected_yield_tenths,
    export_value_cents,
    inspect_string,
    is_low_yield,
    record_cleaning,
    soiling_loss_tenths,
    solar_summary,
)
from rinkline.store import Record

__all__ = (
    "CLEANING_INTERVAL_DAYS",
    "CLEANING_METHODS",
    "CLEANING_SPEC",
    "COMMANDS",
    "DEFAULT_FEED_IN_CENTS",
    "INSPECTION_SPEC",
    "LOW_YIELD_FRACTION",
    "ORIENTATIONS",
    "READING_SPEC",
    "SPECS",
    "STRING_SPEC",
    "cleaning_due",
    "cleaning_due_at",
    "expected_yield_tenths",
    "export_value_cents",
    "inspect_string",
    "is_low_yield",
    "record_cleaning",
    "soiling_loss_tenths",
    "solar_summary",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    orientations=ORIENTATIONS,
    default_feed_in_cents_per_kwh=DEFAULT_FEED_IN_CENTS,
    cleaning_methods=CLEANING_METHODS,
    cleaning_interval_days=CLEANING_INTERVAL_DAYS,
)
add_string = commands.creator(
    "solar_strings", ("code", "orientation", "panels", "capacity_kw_tenths", "installed_at")
)
list_strings = commands.lister("solar_strings", order="code", filters=("status",))
record_reading = commands.creator(
    "solar_readings",
    (
        "recorded_at",
        "meter_tenths",
        "generated_tenths",
        "imported_tenths",
        "consumed_tenths",
        "exported_tenths",
        "feed_in_cents_per_kwh",
    ),
)
list_cleanings = commands.lister(
    "solar_cleanings", order="cleaned_at", filters=("status",), int_filters=("string_id",)
)
fault = commands.dated_transitioner("solar_strings", "fault")
restore = commands.dated_transitioner("solar_strings", "generating")


@commands.options(
    "string_id", "inspected_at", "inspector", "yield_tenths", "peak_sun_hours_tenths", "finding"
)
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a string; low yield against sun hours is flagged."""
    commands.require_date(args, "inspected_at")
    return inspect_string(
        ctx.store,
        commands.require_int(args, "string_id"),
        args["inspected_at"],
        commands.require(args, "inspector"),
        commands.require_int(args, "yield_tenths"),
        commands.require_int(args, "peak_sun_hours_tenths"),
        commands.optional(args, "finding"),
    )


@commands.options(
    "string_id", "cleaned_at", "method", "soiling_pct_before", "soiling_pct_after", "cost_cents"
)
def clean(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a panel cleaning with soiling before and after."""
    commands.require_date(args, "cleaned_at")
    return record_cleaning(
        ctx.store,
        commands.require_int(args, "string_id"),
        args["cleaned_at"],
        commands.require(args, "method"),
        commands.require_int(args, "soiling_pct_before"),
        commands.require_int(args, "soiling_pct_after"),
        commands.optional_int(args, "cost_cents", 0),
        ctx.actor.name,
    )


@commands.options("at")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Strings due a cleaning at an explicit date (manager)."""
    return cleaning_due(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Generation, self-consumption, and export earnings (manager)."""
    start, end = commands.date_window(args)
    return solar_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "solar",
    ("catalogue", "Orientations and feed-in rate.", catalogue),
    ("strings", "List panel strings.", list_strings),
    ("string-add", "Add a string (manager).", add_string),
    ("record", "Record meter flows.", record_reading),
    ("inspect", "Inspect a string (manager).", inspect),
    ("clean", "Record a panel cleaning.", clean),
    ("cleanings", "List cleanings (manager).", list_cleanings),
    ("cleaning-due", "Strings due cleaning (manager).", due),
    ("fault", "Mark a string faulted.", fault),
    ("restore", "Restore a string (manager).", restore),
    ("summary", "Generation and earnings (manager).", summary),
)
