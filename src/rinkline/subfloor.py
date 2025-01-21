"""Subfloor heating: glycol loops that stop frost heave.

Rules unique to this slice:
- The ground under the slab must stay above freezing or ice
  lenses lift the rink. A reading records supply, return, and
  ground temperatures in exact tenths of a degree Celsius; the
  verdict is derived — frost risk at or under half a degree of
  ground temperature, warm over eight degrees (the plant is
  heating the earth for nothing), sound between.
- Supply must run hotter than return by one to eight degrees:
  a smaller drop means the loop is short-circuiting, a larger
  one means flow has stalled. Both are refused at recording
  time, inside the transaction, not discovered in a report.
- Glycol strength is a percentage with a real freeze point from
  the standard table in five-percent steps; a strength between
  steps is refused rather than interpolated, because the table
  is what the supplier certifies. Heat output from flow and
  temperature drop is exact watts, computed not typed.
- Loop codes and readings are plant records: operators record
  readings; registers, frost risks, and the summary need a
  manager. The catalogue and freeze-point quote are public.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Field, Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

ZONES = ("rink_bed", "plant_room", "entrance", "dressing_block", "cafe_slab", "car_park")
VERDICTS = ("sound", "frost_risk", "warm")
FROST_RISK_TENTHS_C = 5
WARM_TENTHS_C = 80
MIN_DROP_TENTHS_C = 10
MAX_DROP_TENTHS_C = 80
READING_MAX_AGE_HOURS = 24
# Glycol percent -> freeze point in tenths of a degree Celsius.
FREEZE_TENTHS_C = {
    0: 0,
    5: -20,
    10: -40,
    15: -60,
    20: -90,
    25: -120,
    30: -150,
    35: -200,
    40: -250,
    45: -310,
    50: -370,
}


def freeze_point_tenths_c(glycol_pct: int) -> int:
    """Certified freeze point for a table strength, no interpolation."""
    try:
        return FREEZE_TENTHS_C[glycol_pct]
    except KeyError:
        raise ValidationError(
            f"glycol_pct must be a table step {sorted(FREEZE_TENTHS_C)}: {glycol_pct}"
        ) from None


def ground_verdict(ground_tenths_c: int) -> str:
    """Derived ground verdict from exact tenths of a degree."""
    if ground_tenths_c <= FROST_RISK_TENTHS_C:
        return "frost_risk"
    if ground_tenths_c > WARM_TENTHS_C:
        return "warm"
    return "sound"


def heat_output_w(flow_tenths_litres_per_minute: int, drop_tenths_c: int) -> int:
    """Exact watts from glycol flow and temperature drop.

    Mass flow times a glycol specific heat of 3,900 J/kgK gives
    flow_tenths * drop_tenths * 65 / 100 watts; integer division
    floors, so the plant is never credited heat it did not move.
    """
    if flow_tenths_litres_per_minute < 0 or drop_tenths_c < 0:
        raise ValidationError("flow and drop must not be negative")
    return flow_tenths_litres_per_minute * drop_tenths_c * 65 // 100


def _tenths_c(name: str) -> Field:
    return Field(name, "int", minimum=-400, maximum=800)


def _validate_loop(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("loop code must not be blank")
    freeze_point_tenths_c(int(values["glycol_pct"]))


def _validate_reading(store: Store, values: Record) -> None:
    if not creating(values):
        return
    store.get_in("subfloor_loops", int(values["loop_id"]), ("active",), "subfloor loop")
    drop = int(values["supply_tenths_c"]) - int(values["return_tenths_c"])
    if not MIN_DROP_TENTHS_C <= drop <= MAX_DROP_TENTHS_C:
        raise ValidationError(
            f"supply-return drop must be {MIN_DROP_TENTHS_C}-{MAX_DROP_TENTHS_C} "
            f"tenths of a degree, not {drop}"
        )
    expected = ground_verdict(int(values["ground_tenths_c"]))
    if values["verdict"] != expected:
        raise ValidationError(f"verdict must be the derived {expected!r}")


LOOP_SPEC = spec(
    "subfloor_loops",
    code=text(max_length=20),
    zone=text(choices=ZONES),
    glycol_pct=count(minimum=0, maximum=50),
    flow_tenths_litres_per_minute=count(minimum=1, maximum=10_000),
    status=status("active", ("active", "isolated", "retired")),
    transitions={"active": ("isolated", "retired"), "isolated": ("active", "retired")},
    unique=("code",),
    validate=_validate_loop,
)

READING_SPEC = spec(
    "subfloor_readings",
    loop_id=ref(),
    recorded_at=stamp(),
    supply_tenths_c=_tenths_c("supply_tenths_c"),
    return_tenths_c=_tenths_c("return_tenths_c"),
    ground_tenths_c=_tenths_c("ground_tenths_c"),
    verdict=text(choices=VERDICTS, default="sound"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

SPECS = {s.table: s for s in (LOOP_SPEC, READING_SPEC)}


# -- service layer ---------------------------------------------------
def record_reading(
    store: Store,
    loop_id: int,
    recorded_at: str,
    supply_tenths_c: int,
    return_tenths_c: int,
    ground_tenths_c: int,
) -> Record:
    """Record a loop reading; verdict and heat output derive."""
    parse_ts(recorded_at, "recorded_at")
    loop = store.get("subfloor_loops", loop_id)
    verdict = ground_verdict(ground_tenths_c)
    row = store.create(
        "subfloor_readings",
        {
            "loop_id": loop_id,
            "recorded_at": recorded_at,
            "supply_tenths_c": supply_tenths_c,
            "return_tenths_c": return_tenths_c,
            "ground_tenths_c": ground_tenths_c,
            "verdict": verdict,
        },
    )
    row["drop_tenths_c"] = supply_tenths_c - return_tenths_c
    row["heat_output_w"] = heat_output_w(
        int(loop["flow_tenths_litres_per_minute"]), supply_tenths_c - return_tenths_c
    )
    row["freeze_point_tenths_c"] = freeze_point_tenths_c(int(loop["glycol_pct"]))
    return row


def _latest_reading(store: Store, loop_id: int) -> Record | None:
    return store.latest(
        "subfloor_readings",
        where={"loop_id": loop_id, "status": "recorded"},
        order="recorded_at",
    )


def loop_position(store: Store, loop_id: int, at: datetime) -> Record:
    """Latest reading and its age for one loop (manager)."""
    loop = store.get("subfloor_loops", loop_id)
    latest = _latest_reading(store, loop_id)
    age_hours: float | None = None
    if latest is not None:
        age_hours = round((at - parse_ts(str(latest["recorded_at"]))).total_seconds() / 3_600, 1)
    return {
        "loop_id": loop_id,
        "code": loop["code"],
        "zone": loop["zone"],
        "status": loop["status"],
        "glycol_pct": loop["glycol_pct"],
        "freeze_point_tenths_c": freeze_point_tenths_c(int(loop["glycol_pct"])),
        "latest_verdict": latest["verdict"] if latest else None,
        "latest_ground_tenths_c": latest["ground_tenths_c"] if latest else None,
        "latest_recorded_at": latest["recorded_at"] if latest else None,
        "reading_age_hours": age_hours,
        "reading_overdue": age_hours is None or age_hours > READING_MAX_AGE_HOURS,
    }


def frost_risks(store: Store, at: datetime) -> list[Record]:
    """Active loops whose latest reading is a frost risk (manager)."""
    rows: list[Record] = []
    for loop in store.list("subfloor_loops", where={"status": "active"}, order="code"):
        position = loop_position(store, int(loop["id"]), at)
        if position["latest_verdict"] == "frost_risk" or position["reading_overdue"]:
            rows.append(position)
    return rows


def subfloor_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Readings, verdicts, and coldest ground over a window."""
    readings = store.between(
        "subfloor_readings", "recorded_at", start, end, where={"status": "recorded"}
    )
    loops = store.list("subfloor_loops")
    return {
        "readings": len(readings),
        "by_verdict": commands.counts_by(readings, "verdict", VERDICTS),
        "coldest_ground_tenths_c": min(
            (int(row["ground_tenths_c"]) for row in readings), default=None
        ),
        "warmest_ground_tenths_c": max(
            (int(row["ground_tenths_c"]) for row in readings), default=None
        ),
        "loops_active": commands.count_where(loops, "status", "active"),
        "loops_isolated": commands.count_where(loops, "status", "isolated"),
        "window_end": format_ts(end),
        "reading_max_age_hours": READING_MAX_AGE_HOURS,
        "next_reading_due_by": format_ts(end + timedelta(hours=READING_MAX_AGE_HOURS)),
    }


def quote_glycol(glycol_pct: int, flow_tenths_litres_per_minute: int, drop_tenths_c: int) -> Record:
    """Freeze point and heat output for a strength (viewer)."""
    return {
        "glycol_pct": glycol_pct,
        "freeze_point_tenths_c": freeze_point_tenths_c(glycol_pct),
        "flow_tenths_litres_per_minute": flow_tenths_litres_per_minute,
        "drop_tenths_c": drop_tenths_c,
        "heat_output_w": heat_output_w(flow_tenths_litres_per_minute, drop_tenths_c),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    verdicts=VERDICTS,
    frost_risk_tenths_c=FROST_RISK_TENTHS_C,
    warm_tenths_c=WARM_TENTHS_C,
    freeze_tenths_c={str(pct): point for pct, point in FREEZE_TENTHS_C.items()},
)
quote = commands.calculator(
    quote_glycol, "glycol_pct:int", "flow_tenths_litres_per_minute:int", "drop_tenths_c:int"
)
list_loops = commands.lister("subfloor_loops", order="code", filters=("zone", "status"))
add_loop = commands.creator(
    "subfloor_loops", ("code", "zone", "glycol_pct", "flow_tenths_litres_per_minute")
)
isolate = commands.transitioner("subfloor_loops", "isolated")
reinstate = commands.transitioner("subfloor_loops", "active")
retire = commands.transitioner("subfloor_loops", "retired")
reading = commands.delegate(
    record_reading,
    "loop_id:int",
    "recorded_at:datestr",
    "supply_tenths_c:int",
    "return_tenths_c:int",
    "ground_tenths_c:int",
)
list_readings = commands.lister(
    "subfloor_readings",
    order="recorded_at",
    filters=("verdict", "status"),
    int_filters=("loop_id",),
)
position = commands.delegate(loop_position, "loop_id:int", "at:date")
risks = commands.delegate(frost_risks, "at:date")
summary = commands.delegate(subfloor_summary, "window")

COMMANDS = commands.registry(
    "subfloor",
    ("catalogue", "Zones, verdicts, freeze table.", catalogue),
    ("quote", "Freeze point and heat output.", quote),
    ("loops", "Loop register (manager).", list_loops),
    ("loop-add", "Add a heating loop (manager).", add_loop),
    ("isolate", "Isolate a loop (manager).", isolate),
    ("reinstate", "Reinstate a loop (manager).", reinstate),
    ("retire", "Retire a loop (manager).", retire),
    ("reading", "Record a loop reading (operator).", reading),
    ("readings", "Reading register (manager).", list_readings),
    ("position", "Loop position at a date (manager).", position),
    ("risks", "Frost-risk and overdue loops (manager).", risks),
    ("summary", "Subfloor summary over a window (manager).", summary),
)
