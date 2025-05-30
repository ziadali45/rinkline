"""Rainwater harvesting: roof runoff, tank level, and reuse.

Rules unique to this slice:
- Harvest is computed, never typed: rainfall in tenths of a
  millimetre over the roof area at the tank's runoff coefficient
  in basis points, with the first half-millimetre of every event
  diverted as first flush. One millimetre over one square metre
  is one litre, so the arithmetic stays exact integers.
- The tank level is a running balance. Rain that would overfill
  the tank is recorded as overflow litres, not silently dropped,
  so a season's capture rate can be audited against rainfall.
- Draws may never take the level below zero. Flood-water reuse
  is the strict purpose: it needs a filter change within the
  last ninety days at the explicit draw stamp, because that
  water goes onto the ice. Toilets, irrigation, and washdown
  draw without the filter gate.
- A failed filter change is still a recorded cost; the gate
  reads the latest change stamp, so backdating cannot help.
- Tank list is viewer-safe; filter money and the summary need
  a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, recorded_spec, specs_of

FIRST_FLUSH_TENTHS_MM = 5
DEFAULT_RUNOFF_BPS = 8_500
FILTER_FRESH_DAYS = 90
DRAW_PURPOSES = ("flood_water", "toilets", "irrigation", "washdown")
TANK_STATUSES = ("in_service", "out_of_service", "retired")


def harvested_litres(rainfall_tenths_mm: int, roof_area_m2: int, runoff_bps: int) -> int:
    """Litres captured from one rain event, after first flush."""
    if rainfall_tenths_mm < 0:
        raise ValidationError("rainfall_tenths_mm cannot be negative")
    if roof_area_m2 <= 0:
        raise ValidationError("roof_area_m2 must be positive")
    if not 0 < runoff_bps <= 10_000:
        raise ValidationError("runoff_bps must be between 1 and 10000")
    effective = max(0, rainfall_tenths_mm - FIRST_FLUSH_TENTHS_MM)
    return effective * roof_area_m2 * runoff_bps // 100_000


def level_basis_points(level_litres: int, capacity_litres: int) -> int:
    """Tank fullness in basis points."""
    if capacity_litres <= 0:
        raise ValidationError("capacity_litres must be positive")
    if level_litres < 0:
        raise ValidationError("level_litres cannot be negative")
    return min(10_000, level_litres * 10_000 // capacity_litres)


TANK_SPEC = spec(
    "rainwater_tanks",
    code=text(max_length=20),
    capacity_litres=count(minimum=100, maximum=10_000_000),
    roof_area_m2=count(minimum=1, maximum=100_000),
    runoff_bps=count(minimum=1, maximum=10_000, default=DEFAULT_RUNOFF_BPS),
    level_litres=count(maximum=10_000_000, default=0),
    last_filter_at=text(max_length=40, required=False, default=""),
    status=status("in_service", TANK_STATUSES),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

READING_SPEC = recorded_spec(
    "rainwater_readings",
    tank_id=ref(),
    read_at=stamp(),
    rainfall_tenths_mm=count(maximum=100_000),
    harvested_litres=count(maximum=10_000_000, default=0),
    overflow_litres=count(maximum=10_000_000, default=0),
    operator_name=text(max_length=80),
)

DRAW_SPEC = recorded_spec(
    "rainwater_draws",
    tank_id=ref(),
    drawn_at=stamp(),
    litres=count(minimum=1, maximum=10_000_000),
    purpose=text(choices=DRAW_PURPOSES),
    operator_name=text(max_length=80),
)

FILTER_SPEC = recorded_spec(
    "rainwater_filters",
    tank_id=ref(),
    changed_at=stamp(),
    cost_cents=money(),
    operator_name=text(max_length=80),
)

SPECS = specs_of(TANK_SPEC, READING_SPEC, DRAW_SPEC, FILTER_SPEC)


def register_tank(
    store: Store, code: str, capacity_litres: int, roof_area_m2: int, runoff_bps: int
) -> Record:
    """Register a harvesting tank and its roof catchment."""
    return store.add(
        "rainwater_tanks",
        code=code,
        capacity_litres=capacity_litres,
        roof_area_m2=roof_area_m2,
        runoff_bps=runoff_bps,
    )


def record_rainfall(
    store: Store, tank_id: int, read_at: str, rainfall_tenths_mm: int, operator_name: str
) -> Record:
    """Record a rain event; overflow is measured, not dropped."""
    tank = store.get_in("rainwater_tanks", tank_id, ("in_service",), "rainwater tank")
    captured = harvested_litres(
        rainfall_tenths_mm, int(tank["roof_area_m2"]), int(tank["runoff_bps"])
    )
    room = int(tank["capacity_litres"]) - int(tank["level_litres"])
    stored = min(captured, room)
    reading = store.add(
        "rainwater_readings",
        tank_id=tank_id,
        read_at=read_at,
        rainfall_tenths_mm=rainfall_tenths_mm,
        harvested_litres=stored,
        overflow_litres=captured - stored,
        operator_name=operator_name,
    )
    store.patch("rainwater_tanks", tank_id, level_litres=int(tank["level_litres"]) + stored)
    return reading


def draw_water(
    store: Store, tank_id: int, drawn_at: str, litres: int, purpose: str, operator_name: str
) -> Record:
    """Draw stored water; flood reuse needs a fresh filter."""
    tank = store.get_in("rainwater_tanks", tank_id, ("in_service",), "rainwater tank")
    if purpose not in DRAW_PURPOSES:
        raise ValidationError(f"unknown draw purpose {purpose!r}")
    if litres > int(tank["level_litres"]):
        raise ConflictError(
            f"tank #{tank_id} holds {tank['level_litres']} litres, cannot draw {litres}"
        )
    if purpose == "flood_water":
        last = str(tank["last_filter_at"])
        if not last:
            raise ConflictError(f"tank #{tank_id} has no filter change on record")
        age = parse_ts(drawn_at, "drawn_at") - parse_ts(last, "last_filter_at")
        if age < timedelta(0) or age > timedelta(days=FILTER_FRESH_DAYS):
            raise ConflictError(
                f"flood reuse needs a filter change within {FILTER_FRESH_DAYS} days"
            )
    draw = store.add(
        "rainwater_draws",
        tank_id=tank_id,
        drawn_at=drawn_at,
        litres=litres,
        purpose=purpose,
        operator_name=operator_name,
    )
    store.patch("rainwater_tanks", tank_id, level_litres=int(tank["level_litres"]) - litres)
    return draw


def change_filter(
    store: Store, tank_id: int, changed_at: str, cost_cents: int, operator_name: str
) -> Record:
    """Record a filter change and restart its freshness clock."""
    store.get_in("rainwater_tanks", tank_id, ("in_service", "out_of_service"), "rainwater tank")
    change = store.add(
        "rainwater_filters",
        tank_id=tank_id,
        changed_at=changed_at,
        cost_cents=cost_cents,
        operator_name=operator_name,
    )
    store.patch("rainwater_tanks", tank_id, last_filter_at=changed_at)
    return change


def tank_position(store: Store, tank_id: int) -> Record:
    """One tank's level, fullness, and filter state."""
    tank = store.get("rainwater_tanks", tank_id)
    return {
        "tank_id": tank_id,
        "status": tank["status"],
        "level_litres": tank["level_litres"],
        "capacity_litres": tank["capacity_litres"],
        "level_basis_points": level_basis_points(
            int(tank["level_litres"]), int(tank["capacity_litres"])
        ),
        "last_filter_at": tank["last_filter_at"],
    }


def rainwater_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Capture, overflow, draws, and filter money over a window."""
    w = store.window(start, end)
    return {
        "rain_events": w.count("rainwater_readings", "read_at"),
        "harvested_litres": w.total("rainwater_readings", "harvested_litres", "read_at"),
        "overflow_litres": w.total("rainwater_readings", "overflow_litres", "read_at"),
        "draws_by_purpose": w.groups("rainwater_draws", "purpose", DRAW_PURPOSES),
        "drawn_litres": w.total("rainwater_draws", "litres", "drawn_at"),
        "filter_changes": w.count("rainwater_filters", "changed_at"),
        "filter_cost_cents": w.total("rainwater_filters", "cost_cents", "changed_at"),
        "tanks_by_status": w.groups("rainwater_tanks", "status", TANK_STATUSES),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    draw_purposes=DRAW_PURPOSES,
    first_flush_tenths_mm=FIRST_FLUSH_TENTHS_MM,
    default_runoff_bps=DEFAULT_RUNOFF_BPS,
    filter_fresh_days=FILTER_FRESH_DAYS,
)
list_tanks = commands.lister("rainwater_tanks", order="code", filters=("status",))
register = commands.delegate(
    register_tank, "code", "capacity_litres:int", "roof_area_m2:int", "runoff_bps:int"
)
rainfall = commands.delegate(
    record_rainfall, "tank_id:int", "read_at", "rainfall_tenths_mm:int", "@actor"
)
draw = commands.delegate(draw_water, "tank_id:int", "drawn_at", "litres:int", "purpose", "@actor")
filter_change = commands.delegate(
    change_filter, "tank_id:int", "changed_at", "cost_cents:int", "@actor"
)
position = commands.delegate(tank_position, "tank_id:int")
retire = commands.dated_transitioner("rainwater_tanks", "retired")
summary = commands.delegate(rainwater_summary, "window")

COMMANDS = commands.registry(
    "rainwater",
    ("catalogue", "Draw purposes and filter rules.", catalogue),
    ("tanks", "Rainwater tanks.", list_tanks),
    ("register", "Register a tank (manager).", register),
    ("rainfall", "Record a rainfall event.", rainfall),
    ("draw", "Draw stored rainwater.", draw),
    ("filter-change", "Change a tank filter (manager).", filter_change),
    ("position", "One tank's level.", position),
    ("retire", "Retire a tank (manager).", retire),
    ("summary", "Rainwater summary (manager).", summary),
)
