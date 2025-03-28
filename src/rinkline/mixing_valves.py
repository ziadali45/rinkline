"""Thermostatic mixing valves: blended water that cannot scald.

Rules unique to this slice:
- Showers and basins blend stored hot water down at the outlet.
  Temperatures are tenths of a degree Celsius, and a valve passes
  only when mixed water sits in the 38.0 to 43.0 C band at the
  stated hot and cold supplies — cooler invites legionella in the
  dead leg, hotter scalds a child who cannot step away quickly.
- The fail-safe is the point of the valve: cut the cold supply
  and the hot must shut within ten seconds. A test states the
  shutoff seconds it measured; a valve that blends beautifully
  but never shuts is a failed valve, and its status says so.
- A failed valve is isolated in the same transaction that records
  the failing test, and only a passing retest after a cartridge
  service returns it. Cartridge changes state their cost and the
  next service date explicitly; nothing is due "in a year".
- The catalogue and valve list are viewer-safe. Tests are
  operator work; cartridge money and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

VALVE_KINDS = ("tmv2", "tmv3", "group_mixer", "point_of_use")
MIN_MIXED_TENTHS_C = 380
MAX_MIXED_TENTHS_C = 430
MAX_SHUTOFF_SECONDS = 10
MIN_HOT_SUPPLY_TENTHS_C = 550


def mixed_in_band(mixed_tenths_c: int) -> bool:
    """True when blended water sits inside the safe band."""
    return MIN_MIXED_TENTHS_C <= mixed_tenths_c <= MAX_MIXED_TENTHS_C


def test_passes(hot_tenths_c: int, mixed_tenths_c: int, shutoff_seconds: int) -> bool:
    """Pass only with a real hot supply, in-band mix, fast shutoff."""
    if shutoff_seconds < 0:
        raise ValidationError("shutoff_seconds cannot be negative")
    return (
        hot_tenths_c >= MIN_HOT_SUPPLY_TENTHS_C
        and mixed_in_band(mixed_tenths_c)
        and shutoff_seconds <= MAX_SHUTOFF_SECONDS
    )


def blend_hot_bps(hot_tenths_c: int, cold_tenths_c: int, mixed_tenths_c: int) -> int:
    """Hot fraction of the blend in basis points, from temperatures."""
    if hot_tenths_c <= cold_tenths_c:
        raise ValidationError("hot_tenths_c must sit above cold_tenths_c")
    if not cold_tenths_c <= mixed_tenths_c <= hot_tenths_c:
        raise ValidationError("mixed_tenths_c must sit between cold and hot")
    return (mixed_tenths_c - cold_tenths_c) * 10_000 // (hot_tenths_c - cold_tenths_c)


VALVE_SPEC = spec(
    "mixing_valves",
    code=text(max_length=20),
    kind=text(choices=VALVE_KINDS),
    location=text(max_length=80),
    setpoint_tenths_c=count(minimum=300, maximum=500),
    status=status("in_service", ("in_service", "failed", "isolated", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("failed", "isolated", "retired"),
        "failed": ("isolated", "in_service", "retired"),
        "isolated": ("in_service", "retired"),
    },
)

TEST_SPEC = recorded_spec(
    "mixing_valve_tests",
    valve_id=ref(),
    tested_at=stamp(),
    hot_tenths_c=count(minimum=0, maximum=1000),
    cold_tenths_c=count(minimum=-50, maximum=600),
    mixed_tenths_c=count(minimum=0, maximum=1000),
    shutoff_seconds=count(maximum=600),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

SERVICE_SPEC = recorded_spec(
    "mixing_valve_services",
    valve_id=ref(),
    serviced_at=stamp(),
    cartridge_kind=text(max_length=40),
    cost_cents=money(),
    next_service_at=stamp(),
)

ISOLATION_SPEC = recorded_spec(
    "mixing_valve_isolations",
    valve_id=ref(),
    isolated_at=stamp(),
    reason=text(max_length=120),
    operator_name=text(max_length=80),
)

SPECS = specs_of(VALVE_SPEC, TEST_SPEC, SERVICE_SPEC, ISOLATION_SPEC)


# -- service layer ---------------------------------------------------
def register_valve(
    store: Store, code: str, kind: str, location: str, setpoint_tenths_c: int
) -> Record:
    """Register a valve; the setpoint itself must sit in band."""
    if not mixed_in_band(setpoint_tenths_c):
        raise ValidationError("setpoint_tenths_c must sit inside the safe band")
    return store.add(
        "mixing_valves",
        code=code,
        kind=kind,
        location=location,
        setpoint_tenths_c=setpoint_tenths_c,
    )


def test_valve(
    store: Store,
    valve_id: int,
    tested_at: str,
    hot_tenths_c: int,
    cold_tenths_c: int,
    mixed_tenths_c: int,
    shutoff_seconds: int,
    operator_name: str,
) -> Record:
    """Test blend and fail-safe; failure isolates the valve at once."""
    parse_ts(tested_at, "tested_at")
    blend = blend_hot_bps(hot_tenths_c, cold_tenths_c, mixed_tenths_c)
    passed = test_passes(hot_tenths_c, mixed_tenths_c, shutoff_seconds)
    with store.transaction():
        valve = store.get_in(
            "mixing_valves", valve_id, ("in_service", "failed", "isolated"), "mixing valve"
        )
        entry = store.add(
            "mixing_valve_tests",
            valve_id=valve_id,
            tested_at=tested_at,
            hot_tenths_c=hot_tenths_c,
            cold_tenths_c=cold_tenths_c,
            mixed_tenths_c=mixed_tenths_c,
            shutoff_seconds=shutoff_seconds,
            passed=1 if passed else 0,
            operator_name=operator_name,
        )
        if passed and valve["status"] != "in_service":
            store.transition("mixing_valves", valve_id, "in_service")
        if not passed and valve["status"] == "in_service":
            store.transition("mixing_valves", valve_id, "failed")
    entry["blend_hot_bps"] = blend
    entry["setpoint_deviation_tenths_c"] = mixed_tenths_c - int(valve["setpoint_tenths_c"])
    return entry


def service_valve(
    store: Store,
    valve_id: int,
    serviced_at: str,
    cartridge_kind: str,
    cost_cents: int,
    next_service_at: str,
) -> Record:
    """Replace the cartridge; next service is an explicit date."""
    serviced = parse_ts(serviced_at, "serviced_at")
    next_service = parse_ts(next_service_at, "next_service_at")
    if next_service <= serviced:
        raise ValidationError("next_service_at must sit after serviced_at")
    with store.transaction():
        store.get_in(
            "mixing_valves", valve_id, ("failed", "isolated", "in_service"), "mixing valve"
        )
        entry = store.add(
            "mixing_valve_services",
            valve_id=valve_id,
            serviced_at=serviced_at,
            cartridge_kind=cartridge_kind,
            cost_cents=cost_cents,
            next_service_at=next_service_at,
        )
    return entry


def isolate_valve(
    store: Store, valve_id: int, isolated_at: str, reason: str, operator_name: str
) -> Record:
    """Isolate a valve for a stated reason at an explicit stamp."""
    parse_ts(isolated_at, "isolated_at")
    with store.transaction():
        valve = store.get_in("mixing_valves", valve_id, ("in_service", "failed"), "mixing valve")
        entry = store.add(
            "mixing_valve_isolations",
            valve_id=valve_id,
            isolated_at=isolated_at,
            reason=reason,
            operator_name=operator_name,
        )
        store.transition("mixing_valves", valve_id, "isolated")
    entry["previous_status"] = valve["status"]
    return entry


def retire_valve(store: Store, valve_id: int, at: str) -> Record:
    """Retire a valve; a live outlet must be isolated first."""
    parse_ts(at, "at")
    valve = store.get("mixing_valves", valve_id)
    if valve["status"] == "in_service":
        raise ConflictError("isolate the valve before retiring it")
    return store.transition("mixing_valves", valve_id, "retired")


def valve_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tests, failures, isolations, and cartridge money over a window."""
    w = store.window(start, end)
    return {
        "tests": w.count("mixing_valve_tests", "tested_at"),
        "tests_failed": w.count("mixing_valve_tests", "tested_at", passed=0),
        "services": w.count("mixing_valve_services", "serviced_at"),
        "cartridge_cost_cents": w.total("mixing_valve_services", "cost_cents", "serviced_at"),
        "isolations": w.count("mixing_valve_isolations", "isolated_at"),
        "valves_by_kind": w.groups("mixing_valves", "kind", VALVE_KINDS),
        "valves_by_status": w.groups(
            "mixing_valves", "status", ("in_service", "failed", "isolated", "retired")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    valve_kinds=VALVE_KINDS,
    min_mixed_tenths_c=MIN_MIXED_TENTHS_C,
    max_mixed_tenths_c=MAX_MIXED_TENTHS_C,
    max_shutoff_seconds=MAX_SHUTOFF_SECONDS,
    min_hot_supply_tenths_c=MIN_HOT_SUPPLY_TENTHS_C,
)
list_valves = commands.lister("mixing_valves", order="code", filters=("kind", "status"))
register = commands.delegate(register_valve, "code", "kind", "location", "setpoint_tenths_c:int")
test = commands.delegate(
    test_valve,
    "valve_id:int",
    "tested_at",
    "hot_tenths_c:int",
    "cold_tenths_c:int",
    "mixed_tenths_c:int",
    "shutoff_seconds:int",
    "operator_name",
)
service = commands.delegate(
    service_valve,
    "valve_id:int",
    "serviced_at",
    "cartridge_kind",
    "cost_cents:int",
    "next_service_at",
)
isolate = commands.delegate(isolate_valve, "valve_id:int", "isolated_at", "reason", "operator_name")
retire = commands.delegate(retire_valve, "id:int", "at")
summary = commands.delegate(valve_summary, "window")

COMMANDS = commands.registry(
    "mixingvalves",
    ("catalogue", "Valve kinds and the safe blend band.", catalogue),
    ("valves", "Thermostatic mixing valves.", list_valves),
    ("register", "Register a valve (manager).", register),
    ("test", "Test blend and fail-safe shutoff.", test),
    ("service", "Replace a cartridge (manager).", service),
    ("isolate", "Isolate a valve.", isolate),
    ("retire", "Retire an isolated valve (manager).", retire),
    ("summary", "Mixing valve summary (manager).", summary),
)
