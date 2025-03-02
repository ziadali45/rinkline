"""Heat recovery: compressor waste heat warming the showers.

Rules unique to this slice:
- The refrigeration plant rejects heat that used to warm the sky.
  The recovery loop captures it into the domestic hot-water tank,
  and the capture is metered in exact kilowatt-hour tenths so the
  saving is a number, not a brochure claim.
- Recovery only counts when the loop outlet beats the tank by at
  least five degrees; below that the pump moves water and calls
  it progress. Temperatures are tenths of a degree Celsius.
- Captured heat is valued at the gas price it displaces, in exact
  cents per kilowatt-hour, and pump electricity is subtracted in
  the same record so net saving cannot be flattered.
- Legionella control still wins: the tank must reach 60.0 C on
  its weekly pasteurisation run whether recovered heat got it
  there or the boiler did, and a short run is flagged, not filed.
- The catalogue and loop list are viewer-safe. Readings need an
  operator; tariffs, loop commissioning, and the summary (money)
  need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

LOOP_KINDS = ("desuperheater", "condenser_reclaim", "oil_cooler", "ice_melt_return")
MIN_LIFT_TENTHS_C = 50
PASTEURISE_TENTHS_C = 600
DEFAULT_GAS_CENTS_PER_KWH = 9
DEFAULT_PUMP_CENTS_PER_KWH = 28


def net_saving_cents(
    captured_kwh_tenths: int,
    pump_kwh_tenths: int,
    gas_cents_per_kwh: int = DEFAULT_GAS_CENTS_PER_KWH,
    pump_cents_per_kwh: int = DEFAULT_PUMP_CENTS_PER_KWH,
) -> int:
    """Displaced gas value minus pump electricity, exact cents."""
    if min(captured_kwh_tenths, pump_kwh_tenths) < 0:
        raise ValidationError("energy tenths cannot be negative")
    gross = captured_kwh_tenths * gas_cents_per_kwh // 10
    pump = pump_kwh_tenths * pump_cents_per_kwh // 10
    return gross - pump


def lift_tenths_c(outlet_tenths_c: int, tank_tenths_c: int) -> int:
    """How far the loop outlet sits above the tank, in tenths."""
    return outlet_tenths_c - tank_tenths_c


def recovery_counts(outlet_tenths_c: int, tank_tenths_c: int) -> bool:
    """True when the lift is worth running the pump for."""
    return lift_tenths_c(outlet_tenths_c, tank_tenths_c) >= MIN_LIFT_TENTHS_C


LOOP_SPEC = spec(
    "heat_recovery_loops",
    code=text(max_length=20),
    kind=text(choices=LOOP_KINDS),
    gas_cents_per_kwh=count(minimum=1, maximum=200, default=DEFAULT_GAS_CENTS_PER_KWH),
    pump_cents_per_kwh=count(minimum=1, maximum=200, default=DEFAULT_PUMP_CENTS_PER_KWH),
    status=status("running", ("running", "bypassed", "fault", "retired")),
    unique=("code",),
    transitions={
        "running": ("bypassed", "fault", "retired"),
        "bypassed": ("running", "retired"),
        "fault": ("running", "retired"),
    },
)

READING_SPEC = spec(
    "heat_recovery_readings",
    loop_id=ref(),
    read_at=stamp(),
    outlet_tenths_c=count(minimum=-100, maximum=1200),
    tank_tenths_c=count(minimum=0, maximum=1000),
    captured_kwh_tenths=count(maximum=1_000_000),
    pump_kwh_tenths=count(maximum=1_000_000),
    counted=count(maximum=1, default=0),
    net_saving_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

PASTEURISE_SPEC = spec(
    "tank_pasteurisations",
    run_at=stamp(),
    peak_tenths_c=count(minimum=0, maximum=1000),
    held_minutes=count(maximum=600),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (LOOP_SPEC, READING_SPEC, PASTEURISE_SPEC)}


# -- service layer ---------------------------------------------------
def commission_loop(
    store: Store, code: str, kind: str, gas_cents_per_kwh: int, pump_cents_per_kwh: int
) -> Record:
    """Commission a recovery loop with its stated tariffs."""
    return store.create(
        "heat_recovery_loops",
        {
            "code": code,
            "kind": kind,
            "gas_cents_per_kwh": gas_cents_per_kwh,
            "pump_cents_per_kwh": pump_cents_per_kwh,
        },
    )


def record_reading(
    store: Store,
    loop_id: int,
    read_at: str,
    outlet_tenths_c: int,
    tank_tenths_c: int,
    captured_kwh_tenths: int,
    pump_kwh_tenths: int,
) -> Record:
    """Meter one interval; low-lift capture is recorded at zero."""
    parse_ts(read_at, "read_at")
    with store.transaction():
        loop = store.get_in("heat_recovery_loops", loop_id, ("running",), "heat recovery loop")
        counted = recovery_counts(outlet_tenths_c, tank_tenths_c)
        saving = (
            net_saving_cents(
                captured_kwh_tenths,
                pump_kwh_tenths,
                int(loop["gas_cents_per_kwh"]),
                int(loop["pump_cents_per_kwh"]),
            )
            if counted
            else 0
        )
        if saving < 0:
            raise ConflictError("pump electricity outweighs the heat captured")
        entry = store.create(
            "heat_recovery_readings",
            {
                "loop_id": loop_id,
                "read_at": read_at,
                "outlet_tenths_c": outlet_tenths_c,
                "tank_tenths_c": tank_tenths_c,
                "captured_kwh_tenths": captured_kwh_tenths if counted else 0,
                "pump_kwh_tenths": pump_kwh_tenths,
                "counted": 1 if counted else 0,
                "net_saving_cents": saving,
            },
        )
    entry["lift_tenths_c"] = lift_tenths_c(outlet_tenths_c, tank_tenths_c)
    return entry


def pasteurise_tank(
    store: Store, run_at: str, peak_tenths_c: int, held_minutes: int, operator_name: str
) -> Record:
    """Weekly tank pasteurisation: 60.0 C held for thirty minutes."""
    parse_ts(run_at, "run_at")
    passed = peak_tenths_c >= PASTEURISE_TENTHS_C and held_minutes >= 30
    entry = store.create(
        "tank_pasteurisations",
        {
            "run_at": run_at,
            "peak_tenths_c": peak_tenths_c,
            "held_minutes": held_minutes,
            "passed": 1 if passed else 0,
            "operator_name": operator_name,
        },
    )
    entry["required_tenths_c"] = PASTEURISE_TENTHS_C
    entry["shortfall_tenths_c"] = max(0, PASTEURISE_TENTHS_C - peak_tenths_c)
    return entry


def set_loop_status(store: Store, loop_id: int, target: str, at: str) -> Record:
    """Bypass, fault, or restore a loop at an explicit stamp."""
    parse_ts(at, "at")
    if target not in ("running", "bypassed", "fault", "retired"):
        raise ValidationError("target must be running, bypassed, fault, or retired")
    return store.transition("heat_recovery_loops", loop_id, target)


def heat_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Captured energy, net saving, and pasteurisation verdicts."""
    return {
        "readings": store.count_between("heat_recovery_readings", "read_at", start, end),
        "counted_readings": store.count_between(
            "heat_recovery_readings", "read_at", start, end, {"counted": 1}
        ),
        "captured_kwh_tenths": store.sum_between(
            "heat_recovery_readings", "captured_kwh_tenths", "read_at", start, end
        ),
        "pump_kwh_tenths": store.sum_between(
            "heat_recovery_readings", "pump_kwh_tenths", "read_at", start, end
        ),
        "net_saving_cents": store.sum_between(
            "heat_recovery_readings", "net_saving_cents", "read_at", start, end
        ),
        "pasteurisations": store.count_between("tank_pasteurisations", "run_at", start, end),
        "pasteurisation_failures": store.count_between(
            "tank_pasteurisations", "run_at", start, end, {"passed": 0}
        ),
        "loops_by_kind": store.group_counts("heat_recovery_loops", "kind", choices=LOOP_KINDS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    loop_kinds=LOOP_KINDS,
    min_lift_tenths_c=MIN_LIFT_TENTHS_C,
    pasteurise_tenths_c=PASTEURISE_TENTHS_C,
    default_gas_cents_per_kwh=DEFAULT_GAS_CENTS_PER_KWH,
    default_pump_cents_per_kwh=DEFAULT_PUMP_CENTS_PER_KWH,
)
list_loops = commands.lister("heat_recovery_loops", order="code", filters=("kind", "status"))
commission = commands.delegate(
    commission_loop, "code", "kind", "gas_cents_per_kwh:int=9", "pump_cents_per_kwh:int=28"
)
reading = commands.delegate(
    record_reading,
    "loop_id:int",
    "read_at",
    "outlet_tenths_c:int",
    "tank_tenths_c:int",
    "captured_kwh_tenths:int",
    "pump_kwh_tenths:int",
)
pasteurise = commands.delegate(
    pasteurise_tank, "run_at", "peak_tenths_c:int", "held_minutes:int", "operator_name"
)
loop_status = commands.delegate(set_loop_status, "id:int", "target", "at")
summary = commands.delegate(heat_summary, "window")

COMMANDS = commands.registry(
    "heatrecovery",
    ("catalogue", "Loop kinds, lift floor, tariffs.", catalogue),
    ("loops", "Heat recovery loops.", list_loops),
    ("commission", "Commission a loop (manager).", commission),
    ("reading", "Meter a recovery interval.", reading),
    ("pasteurise", "Record tank pasteurisation.", pasteurise),
    ("loop-status", "Bypass, fault, or restore a loop.", loop_status),
    ("summary", "Heat recovery summary (manager).", summary),
)
