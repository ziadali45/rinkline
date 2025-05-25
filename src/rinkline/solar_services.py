"""Service layer for solar: specs, pure rules, and domain logic.

Split from ``solar`` so the declarative and transactional
half reads separately from the CLI wiring; ``solar``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

ORIENTATIONS = ("south", "south_east", "south_west", "east", "west", "flat")
CLEANING_METHODS = ("water", "brush", "robot", "rain_assisted")
DEFAULT_FEED_IN_CENTS = 8
LOW_YIELD_FRACTION = 2  # under half of expected yield is flagged
CLEANING_INTERVAL_DAYS = 180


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


def soiling_loss_tenths(capacity_kw_tenths: int, soiling_pct: int) -> int:
    """Daily yield lost to soiling, kWh tenths at five sun hours.

    Five peak-sun hours is the stated planning assumption for this
    roof; the percent is exact, so the estimate is reproducible
    from the cleaning record alone.
    """
    if not 0 <= soiling_pct <= 100:
        raise ValidationError("soiling_pct must be 0-100")
    return expected_yield_tenths(capacity_kw_tenths, 50) * soiling_pct // 100


def cleaning_due_at(installed_at: str, last_cleaned_at: str | None) -> str:
    """Next cleaning date from install or last cleaning, explicit."""
    base = parse_ts(last_cleaned_at or installed_at)
    return format_ts(base + timedelta(days=CLEANING_INTERVAL_DAYS))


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


def _validate_cleaning(store: Store, values: Record) -> None:
    string = store.get("solar_strings", int(values["string_id"]))
    if string["status"] == "removed" and "id" not in values:
        raise ValidationError("cannot clean a removed string")
    if int(values["soiling_pct_after"]) > int(values["soiling_pct_before"]):
        raise ValidationError("cleaning cannot leave panels dirtier than it found them")


STRING_SPEC = spec(
    "solar_strings",
    code=text(max_length=20),
    orientation=text(choices=ORIENTATIONS),
    panels=count(minimum=1, maximum=10_000),
    capacity_kw_tenths=count(minimum=1, maximum=100_000),
    installed_at=stamp(),
    status=status("generating", ("generating", "fault", "isolated", "removed")),
    unique=("code",),
    transitions={
        "generating": ("fault", "isolated", "removed"),
        "fault": ("generating", "isolated", "removed"),
        "isolated": ("generating", "removed"),
    },
    validate=_validate_string,
)

READING_SPEC = spec(
    "solar_readings",
    recorded_at=stamp(),
    meter_tenths=count(maximum=100_000_000),
    generated_tenths=count(maximum=10_000_000),
    imported_tenths=count(maximum=10_000_000),
    consumed_tenths=count(maximum=10_000_000),
    exported_tenths=count(maximum=10_000_000),
    feed_in_cents_per_kwh=money(default=DEFAULT_FEED_IN_CENTS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

INSPECTION_SPEC = spec(
    "solar_inspections",
    string_id=ref(),
    inspected_at=stamp(),
    inspector=text(max_length=60),
    yield_tenths=count(maximum=10_000_000),
    peak_sun_hours_tenths=count(maximum=240),
    finding=text(max_length=120, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

CLEANING_SPEC = spec(
    "solar_cleanings",
    string_id=ref(),
    cleaned_at=stamp(),
    method=text(choices=CLEANING_METHODS),
    soiling_pct_before=count(maximum=100),
    soiling_pct_after=count(maximum=100),
    cost_cents=money(default=0),
    cleaned_by=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_cleaning,
)

SPECS = {s.table: s for s in (STRING_SPEC, READING_SPEC, INSPECTION_SPEC, CLEANING_SPEC)}


# -- service layer ---------------------------------------------------
def inspect_string(
    store: Store,
    string_id: int,
    inspected_at: str,
    inspector: str,
    yield_tenths: int,
    peak_sun_hours_tenths: int,
    finding: str = "",
) -> Record:
    """Inspect a string; low yield against sun hours is flagged."""
    string = store.get("solar_strings", string_id)
    parse_ts(inspected_at, "inspected_at")
    expected = expected_yield_tenths(int(string["capacity_kw_tenths"]), peak_sun_hours_tenths)
    entry = store.create(
        "solar_inspections",
        {
            "string_id": string["id"],
            "inspected_at": inspected_at,
            "inspector": inspector,
            "yield_tenths": yield_tenths,
            "peak_sun_hours_tenths": peak_sun_hours_tenths,
            "finding": finding,
        },
    )
    entry["expected_yield_tenths"] = expected
    entry["low_yield"] = is_low_yield(yield_tenths, expected)
    entry["yield_pct_of_expected"] = yield_tenths * 100 // expected if expected else 0
    return entry


def record_cleaning(
    store: Store,
    string_id: int,
    cleaned_at: str,
    method: str,
    soiling_pct_before: int,
    soiling_pct_after: int,
    cost_cents: int,
    cleaned_by: str,
) -> Record:
    """Record a cleaning; recovered yield is estimated exactly."""
    string = store.get("solar_strings", string_id)
    parse_ts(cleaned_at, "cleaned_at")
    entry = store.create(
        "solar_cleanings",
        {
            "string_id": string["id"],
            "cleaned_at": cleaned_at,
            "method": method,
            "soiling_pct_before": soiling_pct_before,
            "soiling_pct_after": soiling_pct_after,
            "cost_cents": cost_cents,
            "cleaned_by": cleaned_by,
        },
    )
    capacity = int(string["capacity_kw_tenths"])
    entry["recovered_tenths_per_day"] = soiling_loss_tenths(
        capacity, soiling_pct_before
    ) - soiling_loss_tenths(capacity, soiling_pct_after)
    return entry


def cleaning_due(store: Store, at: datetime) -> list[Record]:
    """Strings past their cleaning interval at an explicit date."""
    rows: list[Record] = []
    for string in store.list("solar_strings", order="code"):
        if string["status"] == "removed":
            continue
        last = store.latest(
            "solar_cleanings",
            where={"string_id": string["id"], "status": "recorded"},
            order="cleaned_at",
        )
        due = cleaning_due_at(
            str(string["installed_at"]), str(last["cleaned_at"]) if last else None
        )
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": string["code"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                    "last_cleaned_at": last["cleaned_at"] if last else None,
                }
            )
    return rows


def solar_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Generation, self-consumption, export, and cleaning spend."""
    w = store.window(start, end)
    readings = w.rows("solar_readings", "recorded_at", status="recorded")
    cleanings = w.rows("solar_cleanings", "cleaned_at", status="recorded")
    strings = store.list("solar_strings")
    generated = commands.total_cents(readings, "generated_tenths")
    exported = commands.total_cents(readings, "exported_tenths")
    return {
        "readings": len(readings),
        "generated_kwh_tenths": generated,
        "imported_kwh_tenths": commands.total_cents(readings, "imported_tenths"),
        "consumed_kwh_tenths": commands.total_cents(readings, "consumed_tenths"),
        "exported_kwh_tenths": exported,
        "self_consumed_kwh_tenths": generated - exported,
        "self_consumption_pct": (generated - exported) * 100 // generated if generated else 0,
        "export_value_cents": sum(
            export_value_cents(int(r["exported_tenths"]), int(r["feed_in_cents_per_kwh"]))
            for r in readings
        ),
        "strings_by_status": commands.counts_by(
            strings, "status", ("generating", "fault", "isolated", "removed")
        ),
        "strings_generating": commands.count_where(strings, "status", "generating"),
        "strings_fault": commands.count_where(strings, "status", "fault"),
        "capacity_kw_tenths": sum(
            int(r["capacity_kw_tenths"]) for r in strings if r["status"] != "removed"
        ),
        "cleanings": len(cleanings),
        "cleaning_cost_cents": commands.total_cents(cleanings, "cost_cents"),
    }
