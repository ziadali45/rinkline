"""Hydration stations: bottle refill points and their filters.

Rules unique to this slice:
- Dispensed water is metered in exact litres from a cumulative
  meter reading that only moves forward; a reading under the
  last one is refused inside its transaction, so usage between
  readings is always a real subtraction, never a guess.
- Filter cartridges are rated in litres. Once the metered
  throughput since the last change passes the rating, the
  station is marked filter-due in the reading transaction and
  stays due until a cartridge change is recorded with its cost.
- Weekly flushing is a legionella control, not housekeeping:
  a flush states its minutes and the outlet temperature in
  tenths, and a flush under two minutes or over 25.0 C fails
  and marks the station out of service until a passing flush.
- Station list is viewer-safe; cartridge money and the summary
  are manager work.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

STATION_KINDS = ("bottle_refill", "fountain", "team_bench")
MIN_FLUSH_MINUTES = 2
MAX_FLUSH_TENTHS_C = 250
DEFAULT_FILTER_RATING_LITRES = 5_000


def flush_passes(minutes: int, outlet_tenths_c: int) -> bool:
    """A flush passes long enough and cold enough."""
    if minutes < 0:
        raise ValidationError("minutes cannot be negative")
    return minutes >= MIN_FLUSH_MINUTES and outlet_tenths_c <= MAX_FLUSH_TENTHS_C


def filter_due(throughput_litres: int, rating_litres: int) -> bool:
    """True once throughput reaches the cartridge rating."""
    if rating_litres <= 0:
        raise ValidationError("rating_litres must be positive")
    if throughput_litres < 0:
        raise ValidationError("throughput_litres cannot be negative")
    return throughput_litres >= rating_litres


STATION_SPEC = spec(
    "hydration_stations",
    code=text(max_length=20),
    kind=text(choices=STATION_KINDS),
    location=text(max_length=80),
    meter_litres=count(maximum=100_000_000, default=0),
    filter_rating_litres=count(
        minimum=100, maximum=1_000_000, default=DEFAULT_FILTER_RATING_LITRES
    ),
    litres_since_filter=count(maximum=100_000_000, default=0),
    status=status("in_service", ("in_service", "filter_due", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("filter_due", "out_of_service", "retired"),
        "filter_due": ("in_service", "out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

READING_SPEC = recorded_spec(
    "hydration_readings",
    station_id=ref(),
    read_at=stamp(),
    meter_litres=count(maximum=100_000_000),
    dispensed_litres=count(maximum=100_000_000, default=0),
    operator_name=text(max_length=80),
)

FLUSH_SPEC = recorded_spec(
    "hydration_flushes",
    station_id=ref(),
    flushed_at=stamp(),
    minutes=count(maximum=600),
    outlet_tenths_c=count(minimum=-100, maximum=1_000),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

FILTER_SPEC = recorded_spec(
    "hydration_filter_changes",
    station_id=ref(),
    changed_at=stamp(),
    cartridge_kind=text(max_length=40),
    cost_cents=money(),
    operator_name=text(max_length=80),
)

SPECS = specs_of(STATION_SPEC, READING_SPEC, FLUSH_SPEC, FILTER_SPEC)


# -- service layer ---------------------------------------------------
def register_station(
    store: Store, code: str, kind: str, location: str, filter_rating_litres: int
) -> Record:
    """Register a station with its cartridge rating in litres."""
    return store.add(
        "hydration_stations",
        code=code,
        kind=kind,
        location=location,
        filter_rating_litres=filter_rating_litres,
    )


def record_reading(
    store: Store, station_id: int, read_at: str, meter_litres: int, operator_name: str
) -> Record:
    """Record a meter reading; throughput may mark filter-due."""
    parse_ts(read_at, "read_at")
    with store.transaction():
        station = store.get_in(
            "hydration_stations",
            station_id,
            ("in_service", "filter_due", "out_of_service"),
            "hydration station",
        )
        if meter_litres < int(station["meter_litres"]):
            raise ConflictError(
                f"meter reading {meter_litres} is under the recorded "
                f"{station['meter_litres']}; meters do not run backwards"
            )
        dispensed = meter_litres - int(station["meter_litres"])
        throughput = int(station["litres_since_filter"]) + dispensed
        entry = store.add(
            "hydration_readings",
            station_id=station_id,
            read_at=read_at,
            meter_litres=meter_litres,
            dispensed_litres=dispensed,
            operator_name=operator_name,
        )
        store.update(
            "hydration_stations",
            station_id,
            {"meter_litres": meter_litres, "litres_since_filter": throughput},
        )
        if (
            filter_due(throughput, int(station["filter_rating_litres"]))
            and station["status"] == "in_service"
        ):
            store.transition("hydration_stations", station_id, "filter_due")
    entry["dispensed_litres"] = dispensed
    entry["litres_since_filter"] = throughput
    return entry


def flush_station(
    store: Store,
    station_id: int,
    flushed_at: str,
    minutes: int,
    outlet_tenths_c: int,
    operator_name: str,
) -> Record:
    """Flush a station; a warm or short flush sidelines it."""
    parse_ts(flushed_at, "flushed_at")
    passed = flush_passes(minutes, outlet_tenths_c)
    with store.transaction():
        station = store.get_in(
            "hydration_stations",
            station_id,
            ("in_service", "filter_due", "out_of_service"),
            "hydration station",
        )
        entry = store.add(
            "hydration_flushes",
            station_id=station_id,
            flushed_at=flushed_at,
            minutes=minutes,
            outlet_tenths_c=outlet_tenths_c,
            passed=1 if passed else 0,
            operator_name=operator_name,
        )
        if not passed and station["status"] != "out_of_service":
            store.transition("hydration_stations", station_id, "out_of_service")
        if passed and station["status"] == "out_of_service":
            target = (
                "filter_due"
                if filter_due(
                    int(station["litres_since_filter"]),
                    int(station["filter_rating_litres"]),
                )
                else "in_service"
            )
            store.transition("hydration_stations", station_id, target)
    entry["station_status"] = store.get("hydration_stations", station_id)["status"]
    return entry


def change_filter(
    store: Store,
    station_id: int,
    changed_at: str,
    cartridge_kind: str,
    cost_cents: int,
    operator_name: str,
) -> Record:
    """Change the cartridge; throughput resets to zero litres."""
    parse_ts(changed_at, "changed_at")
    with store.transaction():
        station = store.get_in(
            "hydration_stations",
            station_id,
            ("in_service", "filter_due", "out_of_service"),
            "hydration station",
        )
        entry = store.add(
            "hydration_filter_changes",
            station_id=station_id,
            changed_at=changed_at,
            cartridge_kind=cartridge_kind,
            cost_cents=cost_cents,
            operator_name=operator_name,
        )
        store.update("hydration_stations", station_id, {"litres_since_filter": 0})
        if station["status"] == "filter_due":
            store.transition("hydration_stations", station_id, "in_service")
    return entry


def station_position(store: Store, station_id: int) -> Record:
    """Meter, throughput, and litres left on the cartridge."""
    station = store.get("hydration_stations", station_id)
    left = int(station["filter_rating_litres"]) - int(station["litres_since_filter"])
    return {
        "station_id": station_id,
        "code": station["code"],
        "status": station["status"],
        "meter_litres": station["meter_litres"],
        "litres_since_filter": station["litres_since_filter"],
        "filter_litres_left": max(0, left),
    }


def hydration_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Litres dispensed, flush failures, cartridge money."""
    w = store.window(start, end)
    return {
        "readings": w.count("hydration_readings", "read_at"),
        "litres_dispensed": w.total("hydration_readings", "dispensed_litres", "read_at"),
        "flushes": w.count("hydration_flushes", "flushed_at"),
        "flushes_failed": w.count("hydration_flushes", "flushed_at", passed=0),
        "filter_changes": w.count("hydration_filter_changes", "changed_at"),
        "filter_cost_cents": w.total("hydration_filter_changes", "cost_cents", "changed_at"),
        "stations_by_kind": w.groups("hydration_stations", "kind", STATION_KINDS),
        "stations_by_status": w.groups(
            "hydration_stations",
            "status",
            ("in_service", "filter_due", "out_of_service", "retired"),
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    station_kinds=STATION_KINDS,
    min_flush_minutes=MIN_FLUSH_MINUTES,
    max_flush_tenths_c=MAX_FLUSH_TENTHS_C,
    default_filter_rating_litres=DEFAULT_FILTER_RATING_LITRES,
)
list_stations = commands.lister("hydration_stations", order="code", filters=("kind", "status"))
register = commands.delegate(
    register_station, "code", "kind", "location", "filter_rating_litres:int"
)
reading = commands.delegate(
    record_reading, "station_id:int", "read_at", "meter_litres:int", "operator_name"
)
flush = commands.delegate(
    flush_station,
    "station_id:int",
    "flushed_at",
    "minutes:int",
    "outlet_tenths_c:int",
    "operator_name",
)
filter_change = commands.delegate(
    change_filter,
    "station_id:int",
    "changed_at",
    "cartridge_kind",
    "cost_cents:int",
    "operator_name",
)
position = commands.delegate(station_position, "station_id:int")
retire = commands.dated_transitioner("hydration_stations", "retired")
summary = commands.delegate(hydration_summary, "window")

COMMANDS = commands.registry(
    "hydration",
    ("catalogue", "Station kinds and flush limits.", catalogue),
    ("stations", "Hydration stations.", list_stations),
    ("register", "Register a station (manager).", register),
    ("reading", "Record a meter reading.", reading),
    ("flush", "Flush a station.", flush),
    ("filter-change", "Change a filter cartridge (manager).", filter_change),
    ("position", "One station's filter position.", position),
    ("retire", "Retire a station (manager).", retire),
    ("summary", "Hydration summary (manager).", summary),
)
