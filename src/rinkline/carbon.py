"""Carbon accounting: emissions, factors, and offsets in grams.

Rules unique to this slice:
- Emissions are exact grams of CO2e, never float tonnes. An
  entry's grams are computed from its quantity and the factor
  recorded against it, and a stored figure that disagrees with
  that multiplication is refused in the creating transaction.
- Factors are versioned by valid-from date and scope: scope 1
  (gas, refrigerant leakage, fleet fuel), scope 2 (purchased
  electricity), scope 3 (waste, water, travel). A factor states
  its unit and source, so a later factor revision never rewrites
  an earlier period's entry.
- An entry period is explicit and half-open in summaries; an
  entry whose period ends before it starts is refused, and
  entries cannot be recorded against a retired factor.
- Offsets are retired certificates in exact kilograms with cost
  in exact cents. Net position is gross grams minus retired
  offset grams, reported signed: a negative net is a claim the
  summary states plainly, not a number floored at zero.
- Intensity is grams per admission the operator supplies for
  the same window, so a busy month and a quiet month compare
  honestly instead of by gross total alone.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Factors are viewer-safe. Recording an entry needs an
  operator; the entry register, offsets, and summary need a
  manager, because energy spend is commercial information.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import specs_of

SCOPES = ("scope_1", "scope_2", "scope_3")
UNITS = ("kwh", "litre", "kg", "m3", "km", "tonne")
SOURCES = (
    "natural_gas",
    "refrigerant",
    "diesel",
    "electricity",
    "waste",
    "water",
    "travel",
    "other",
)


def co2e_grams(quantity: int, grams_per_unit: int) -> int:
    """Exact grams of CO2e for a quantity at a factor rate."""
    if quantity < 0 or grams_per_unit < 0:
        raise ValidationError("quantity and factor must not be negative")
    return quantity * grams_per_unit


def net_grams(gross_grams: int, offset_kg: int) -> int:
    """Signed net grams after retired offsets, exact kilograms."""
    return gross_grams - offset_kg * 1000


def intensity_grams_per_admission(gross_grams: int, admissions: int) -> int:
    """Grams per admission for a window, exact floor."""
    if admissions < 1:
        raise ValidationError("admissions must be at least 1")
    return gross_grams // admissions


def offset_coverage_bps(gross_grams: int, offset_kg: int) -> int:
    """Offset coverage of gross emissions in basis points."""
    if gross_grams < 1:
        return 0
    return offset_kg * 1000 * 10_000 // gross_grams


def _validate_factor(_store: Store, values: Record) -> None:
    if int(values["grams_co2e_per_unit"]) < 1:
        raise ValidationError("grams_co2e_per_unit must be at least 1")


def _validate_entry(store: Store, values: Record) -> None:
    factor = store.get("emission_factors", int(values["factor_id"]))
    if factor["status"] == "retired" and "id" not in values:
        raise ConflictError(f"factor {factor['code']} is retired")
    if parse_ts(str(values["period_end"])) <= parse_ts(str(values["period_start"])):
        raise ValidationError("entry period_end must be after period_start")
    expected = co2e_grams(int(values["quantity"]), int(factor["grams_co2e_per_unit"]))
    if int(values["grams_co2e"]) != expected:
        raise ValidationError(f"grams_co2e must be the computed {expected}")


def _validate_offset(_store: Store, values: Record) -> None:
    if int(values["kg"]) < 1:
        raise ValidationError("offset kg must be at least 1")


FACTOR_SPEC = spec(
    "emission_factors",
    code=text(max_length=30),
    scope=text(choices=SCOPES),
    source=text(choices=SOURCES),
    unit=text(choices=UNITS),
    grams_co2e_per_unit=count(minimum=1, maximum=10_000_000),
    valid_from=stamp(),
    status=status("active", ("active", "retired")),
    unique=("code",),
    transitions={"active": ("retired",)},
    validate=_validate_factor,
)

ENTRY_SPEC = spec(
    "emission_entries",
    factor_id=ref(),
    period_start=stamp(),
    period_end=stamp(),
    quantity=count(maximum=100_000_000),
    grams_co2e=count(maximum=1_000_000_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_entry,
)

OFFSET_SPEC = spec(
    "carbon_offsets",
    provider=text(max_length=60),
    certificate_ref=text(max_length=60),
    kg=count(minimum=1, maximum=10_000_000),
    cost_cents=money(default=0),
    retired_at=stamp(),
    status=status("retired", ("retired", "void")),
    transitions={"retired": ("void",)},
    validate=_validate_offset,
)

SPECS = specs_of(FACTOR_SPEC, ENTRY_SPEC, OFFSET_SPEC)


# -- service layer ---------------------------------------------------
def record_entry(
    store: Store,
    factor_id: int,
    period_start: str,
    period_end: str,
    quantity: int,
) -> Record:
    """Record an emission entry; grams computed from the factor."""
    factor = store.get("emission_factors", factor_id)
    parse_ts(period_start, "period_start")
    parse_ts(period_end, "period_end")
    grams = co2e_grams(quantity, int(factor["grams_co2e_per_unit"]))
    entry = store.create(
        "emission_entries",
        {
            "factor_id": factor["id"],
            "period_start": period_start,
            "period_end": period_end,
            "quantity": quantity,
            "grams_co2e": grams,
        },
    )
    entry["scope"] = factor["scope"]
    entry["kg_co2e"] = grams // 1000
    return entry


def carbon_summary(
    store: Store, start: datetime, end: datetime, admissions: int | None = None
) -> Record:
    """Gross, offsets, net, and intensity over a half-open window."""
    entries = store.list_between(
        "emission_entries",
        "period_start",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    offsets = store.list_between(
        "carbon_offsets",
        "retired_at",
        format_ts(start),
        format_ts(end),
        where={"status": "retired"},
    )
    factors = {int(row["id"]): row for row in store.list("emission_factors")}
    gross = commands.total_cents(entries, "grams_co2e")
    offset_kg = commands.total_cents(offsets, "kg")
    return {
        "entries": len(entries),
        "gross_grams_co2e": gross,
        "gross_kg_co2e": gross // 1000,
        "by_scope_grams": {
            scope: sum(
                int(row["grams_co2e"])
                for row in entries
                if factors[int(row["factor_id"])]["scope"] == scope
            )
            for scope in SCOPES
        },
        "by_source_grams": {
            source: sum(
                int(row["grams_co2e"])
                for row in entries
                if factors[int(row["factor_id"])]["source"] == source
            )
            for source in SOURCES
        },
        "offsets": len(offsets),
        "offset_kg": offset_kg,
        "offset_cost_cents": commands.total_cents(offsets, "cost_cents"),
        "net_grams_co2e": net_grams(gross, offset_kg),
        "offset_coverage_bps": offset_coverage_bps(gross, offset_kg),
        "intensity_grams_per_admission": (
            intensity_grams_per_admission(gross, admissions) if admissions else None
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(scopes=SCOPES, units=UNITS, sources=SOURCES)
add_factor = commands.creator(
    "emission_factors",
    ("code", "scope", "source", "unit", "grams_co2e_per_unit", "valid_from"),
)
list_factors = commands.lister("emission_factors", order="code", filters=("status", "scope"))
list_entries = commands.lister(
    "emission_entries", order="period_start", filters=("status",), int_filters=("factor_id",)
)
add_offset = commands.creator(
    "carbon_offsets", ("provider", "certificate_ref", "kg", "cost_cents", "retired_at")
)
list_offsets = commands.lister("carbon_offsets", order="retired_at", filters=("status",))
retire_factor = commands.dated_transitioner("emission_factors", "retired")


@commands.options("factor_id", "period_start", "period_end", "quantity")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an emission entry; grams computed from the factor."""
    commands.require_date(args, "period_start")
    commands.require_date(args, "period_end")
    return record_entry(
        ctx.store,
        commands.require_int(args, "factor_id"),
        args["period_start"],
        args["period_end"],
        commands.require_int(args, "quantity"),
    )


@commands.options("from", "to", "admissions")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Gross, offsets, net, and intensity (manager)."""
    start, end = commands.date_window(args)
    admissions = commands.require_int(args, "admissions") if "admissions" in args else None
    return carbon_summary(ctx.store, start, end, admissions)


COMMANDS = commands.registry(
    "carbon",
    ("catalogue", "Scopes, units, and sources.", catalogue),
    ("factors", "List emission factors.", list_factors),
    ("factor-add", "Add an emission factor (manager).", add_factor),
    ("factor-retire", "Retire a factor (manager).", retire_factor),
    ("record", "Record an emission entry.", record),
    ("entries", "Emission entries (manager).", list_entries),
    ("offset-add", "Retire an offset (manager).", add_offset),
    ("offsets", "List offsets (manager).", list_offsets),
    ("summary", "Carbon summary (manager).", summary),
)
