"""Rooftop solar: generation, self-consumption, and export.

Rules unique to this slice:
- Energy is recorded in tenths of a kWh from meter readings that
  only move forward. Generation for a period is the meter delta,
  never a typed total that could disagree with the meter.
- Self-consumption cannot pass generation plus grid import, and
  export cannot pass generation; the three flows must balance
  exactly: generated + imported = consumed + exported.
- A panel string reporting under half its expected yield for its
  rated capacity is flagged for inspection, with the expected
  yield from peak-sun hours the operator supplies explicitly.
- Export is paid at the feed-in rate recorded on the reading, so
  a rate change never rewrites an earlier period's earnings.
- Array layout and rates are viewer-safe. Readings need an
  operator; strings, inspections, and earnings need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

ORIENTATIONS = ("south", "south_east", "south_west", "east", "west", "flat")
DEFAULT_FEED_IN_CENTS = 8
LOW_YIELD_FRACTION = 2  # under half of expected yield is flagged


def expected_yield_tenths(capacity_kw_tenths: int, peak_sun_hours_tenths: int) -> int:
    """Expected generation in kWh tenths from capacity and sun hours."""
    if capacity_kw_tenths < 1 or peak_sun_hours_tenths < 0:
        raise ValidationError("capacity and peak sun hours must be positive")
    return capacity_kw_tenths * peak_sun_hours_tenths // 10


def is_low_yield(actual_tenths: int, expected_tenths: int) -> bool:
    """True when actual generation is under half of expected."""
    return expected_tenths > 0 and actual_tenths * LOW_YIELD_FRACTION < expected_tenths


def export_value_cents(exported_tenths: int, rate_cents_per_kwh: int) -> int:
    """Feed-in earnings, exact cents with half-up rounding."""
    return (exported_tenths * rate_cents_per_kwh + 5) // 10


def _validate_string(_store: Store, values: Record) -> None:
    if int(values["panels"]) < 1:
        raise ValidationError("a string needs at least one panel")


def _validate_reading(store: Store, values: Record) -> None:
    generated = int(values["generated_tenths"])
    imported = int(values["imported_tenths"])
    consumed = int(values["consumed_tenths"])
    exported = int(values["exported_tenths"])
    if generated + imported != consumed + exported:
        raise ValidationError(
            "energy flows must balance: generated + imported = consumed + exported"
        )
    if exported > generated:
        raise ValidationError("export cannot pass generation")
    previous = store.latest("solar_readings")
    if (
        previous is not None
        and "id" not in values
        and int(values["meter_tenths"]) < int(previous["meter_tenths"])
    ):
        raise ValidationError("generation meter went backwards")


STRING_SPEC = Spec(
    table="solar_strings",
    fields=(
        text("code", max_length=20),
        text("orientation", choices=ORIENTATIONS),
        count("panels", minimum=1, maximum=10_000),
        count("capacity_kw_tenths", minimum=1, maximum=100_000),
        stamp("installed_at"),
        status("generating", ("generating", "fault", "isolated", "removed")),
    ),
    unique=("code",),
    transitions={
        "generating": ("fault", "isolated", "removed"),
        "fault": ("generating", "isolated", "removed"),
        "isolated": ("generating", "removed"),
    },
    validate=_validate_string,
)

READING_SPEC = Spec(
    table="solar_readings",
    fields=(
        stamp("recorded_at"),
        count("meter_tenths", maximum=100_000_000),
        count("generated_tenths", maximum=10_000_000),
        count("imported_tenths", maximum=10_000_000),
        count("consumed_tenths", maximum=10_000_000),
        count("exported_tenths", maximum=10_000_000),
        money("feed_in_cents_per_kwh", default=DEFAULT_FEED_IN_CENTS),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

INSPECTION_SPEC = Spec(
    table="solar_inspections",
    fields=(
        ref("string_id"),
        stamp("inspected_at"),
        text("inspector", max_length=60),
        count("yield_tenths", maximum=10_000_000),
        count("peak_sun_hours_tenths", maximum=240),
        text("finding", max_length=120, required=False, default=""),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (STRING_SPEC, READING_SPEC, INSPECTION_SPEC)}

catalogue = commands.catalogue_of(
    orientations=ORIENTATIONS,
    default_feed_in_cents_per_kwh=DEFAULT_FEED_IN_CENTS,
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


@commands.options(
    "string_id", "inspected_at", "inspector", "yield_tenths", "peak_sun_hours_tenths", "finding"
)
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a string; low yield against sun hours is flagged."""
    string = ctx.store.get("solar_strings", commands.require_int(args, "string_id"))
    commands.require_date(args, "inspected_at")
    yield_tenths = commands.require_int(args, "yield_tenths")
    sun = commands.require_int(args, "peak_sun_hours_tenths")
    expected = expected_yield_tenths(int(string["capacity_kw_tenths"]), sun)
    entry = ctx.store.create(
        "solar_inspections",
        {
            "string_id": string["id"],
            "inspected_at": args["inspected_at"],
            "inspector": commands.require(args, "inspector"),
            "yield_tenths": yield_tenths,
            "peak_sun_hours_tenths": sun,
            "finding": commands.optional(args, "finding"),
        },
    )
    entry["expected_yield_tenths"] = expected
    entry["low_yield"] = is_low_yield(yield_tenths, expected)
    return entry


@commands.options("id", "at")
def fault(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark a string faulted at an explicit date."""
    commands.require_date(args, "at")
    return ctx.store.transition("solar_strings", commands.require_int(args, "id"), "fault")


@commands.options("id", "at")
def restore(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a faulted string to generation (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("solar_strings", commands.require_int(args, "id"), "generating")


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Generation, self-consumption, and export earnings (manager)."""
    readings = commands.window_rows(
        ctx.store, "solar_readings", "recorded_at", args, status="recorded"
    )
    strings = ctx.store.list("solar_strings")
    generated = commands.total_cents(readings, "generated_tenths")
    exported = commands.total_cents(readings, "exported_tenths")
    return {
        "readings": len(readings),
        "generated_kwh_tenths": generated,
        "imported_kwh_tenths": commands.total_cents(readings, "imported_tenths"),
        "consumed_kwh_tenths": commands.total_cents(readings, "consumed_tenths"),
        "exported_kwh_tenths": exported,
        "self_consumed_kwh_tenths": generated - exported,
        "export_value_cents": sum(
            export_value_cents(int(r["exported_tenths"]), int(r["feed_in_cents_per_kwh"]))
            for r in readings
        ),
        "strings_generating": commands.count_where(strings, "status", "generating"),
        "strings_fault": commands.count_where(strings, "status", "fault"),
        "capacity_kw_tenths": sum(
            int(r["capacity_kw_tenths"]) for r in strings if r["status"] != "removed"
        ),
    }


COMMANDS = (
    commands.cmd("solar catalogue", "Orientations and feed-in rate.", catalogue),
    commands.cmd("solar strings", "List panel strings.", list_strings),
    commands.cmd("solar string-add", "Add a string (manager).", add_string),
    commands.cmd("solar record", "Record meter flows.", record_reading),
    commands.cmd("solar inspect", "Inspect a string (manager).", inspect),
    commands.cmd("solar fault", "Mark a string faulted.", fault),
    commands.cmd("solar restore", "Restore a string (manager).", restore),
    commands.cmd("solar summary", "Generation and earnings (manager).", summary),
)
