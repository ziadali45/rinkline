"""Lightning protection: air terminals, earths, and strike counts.

Rules unique to this slice:
- A tall steel roof over a hall of children needs a designed
  lightning system, not a rod and hope. Each air terminal guards
  a rolling-sphere radius stated in metres, and the roof plan
  records which terminals cover which roof zones.
- Earth resistance is measured in exact tenths of an ohm. Above
  ten ohms the earth is a suggestion, so a test past that line
  fails the system until the electrode is improved and retested.
- Strike counters on the down conductors count what actually
  hit. A counter that moved means an inspection before the next
  public session, because a strike can weld a joint open while
  leaving the roof looking untouched.
- Surge protectors on the mains and the scoreboard feed have a
  stated discharge rating in kiloamps; one that has taken a
  strike past its rating is replaced, not trusted.
- The catalogue and terminal list are viewer-safe. Tests and
  counter readings need an operator; commissioning, repair
  money, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

ROOF_ZONES = ("main_hall", "plant_annex", "cafe_block", "entrance_canopy", "mast")
EARTH_LIMIT_TENTHS_OHM = 100
SPHERE_RADII_M = (20, 30, 45, 60)
SURGE_RATINGS_KA = (25, 50, 100)


def earth_passes(resistance_tenths_ohm: int) -> bool:
    """True at or under ten ohms of earth resistance."""
    if resistance_tenths_ohm < 0:
        raise ValidationError("resistance_tenths_ohm cannot be negative")
    return resistance_tenths_ohm <= EARTH_LIMIT_TENTHS_OHM


def protected_area_m2(radius_m: int) -> int:
    """Ground area one terminal guards, pi r squared, whole metres."""
    if radius_m not in SPHERE_RADII_M:
        raise ValidationError(f"radius_m must be one of {SPHERE_RADII_M}")
    return 31416 * radius_m * radius_m // 10000


def surge_survives(rating_ka: int, strike_ka: int) -> bool:
    """True when a surge device stayed inside its rating."""
    if rating_ka not in SURGE_RATINGS_KA:
        raise ValidationError(f"rating_ka must be one of {SURGE_RATINGS_KA}")
    if strike_ka < 0:
        raise ValidationError("strike_ka cannot be negative")
    return strike_ka <= rating_ka


TERMINAL_SPEC = spec(
    "lightning_terminals",
    code=text(max_length=20),
    roof_zone=text(choices=ROOF_ZONES),
    radius_m=count(minimum=20, maximum=60),
    strike_counter=count(maximum=100_000, default=0),
    status=status("in_service", ("in_service", "inspection_due", "damaged", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("inspection_due", "damaged", "retired"),
        "inspection_due": ("in_service", "damaged", "retired"),
        "damaged": ("in_service", "retired"),
    },
)

TEST_SPEC = spec(
    "earth_resistance_tests",
    terminal_id=ref(),
    tested_at=stamp(),
    resistance_tenths_ohm=count(maximum=10_000),
    passed=count(maximum=1, default=0),
    tester_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

STRIKE_SPEC = spec(
    "lightning_strikes",
    terminal_id=ref(),
    struck_at=stamp(),
    counter_after=count(maximum=100_000),
    surge_rating_ka=count(minimum=25, maximum=100),
    surge_strike_ka=count(maximum=500),
    status=status("recorded", ("recorded", "inspected", "void")),
    transitions={"recorded": ("inspected", "void")},
)

REPAIR_SPEC = spec(
    "lightning_repairs",
    terminal_id=ref(),
    repaired_at=stamp(),
    work=text(max_length=120),
    cost_cents=money(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (TERMINAL_SPEC, TEST_SPEC, STRIKE_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def add_terminal(store: Store, code: str, roof_zone: str, radius_m: int) -> Record:
    """Add an air terminal with its rolling-sphere radius."""
    area = protected_area_m2(radius_m)
    entry = store.create(
        "lightning_terminals",
        {"code": code, "roof_zone": roof_zone, "radius_m": radius_m},
    )
    entry["protected_area_m2"] = area
    return entry


def test_earth(
    store: Store, terminal_id: int, tested_at: str, resistance_tenths_ohm: int, tester_name: str
) -> Record:
    """Test an earth; a failed test sidelines the terminal."""
    parse_ts(tested_at, "tested_at")
    passed = earth_passes(resistance_tenths_ohm)
    with store.transaction():
        terminal = store.get("lightning_terminals", terminal_id)
        if terminal["status"] == "retired":
            raise ConflictError(f"terminal {terminal['code']} is retired")
        entry = store.create(
            "earth_resistance_tests",
            {
                "terminal_id": terminal_id,
                "tested_at": tested_at,
                "resistance_tenths_ohm": resistance_tenths_ohm,
                "passed": 1 if passed else 0,
                "tester_name": tester_name,
            },
        )
        target = "in_service" if passed else "inspection_due"
        if terminal["status"] != target and terminal["status"] != "damaged":
            store.update("lightning_terminals", terminal_id, {"status": target})
    entry["limit_tenths_ohm"] = EARTH_LIMIT_TENTHS_OHM
    return entry


def record_strike(
    store: Store,
    terminal_id: int,
    struck_at: str,
    counter_after: int,
    surge_rating_ka: int,
    surge_strike_ka: int,
) -> Record:
    """Record a counter movement; inspection is due at once."""
    parse_ts(struck_at, "struck_at")
    survived = surge_survives(surge_rating_ka, surge_strike_ka)
    with store.transaction():
        terminal = store.get("lightning_terminals", terminal_id)
        if terminal["status"] == "retired":
            raise ConflictError(f"terminal {terminal['code']} is retired")
        if counter_after <= int(terminal["strike_counter"]):
            raise ConflictError("strike counter must move forward to record a strike")
        entry = store.create(
            "lightning_strikes",
            {
                "terminal_id": terminal_id,
                "struck_at": struck_at,
                "counter_after": counter_after,
                "surge_rating_ka": surge_rating_ka,
                "surge_strike_ka": surge_strike_ka,
            },
        )
        store.update(
            "lightning_terminals",
            terminal_id,
            {
                "strike_counter": counter_after,
                "status": "inspection_due" if survived else "damaged",
            },
        )
    entry["surge_survived"] = survived
    entry["new_strikes"] = counter_after - int(terminal["strike_counter"])
    return entry


def inspect_strike(store: Store, strike_id: int, inspected_at: str) -> Record:
    """Inspect after a strike and return the terminal to service."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        strike = store.get("lightning_strikes", strike_id)
        entry = store.transition("lightning_strikes", strike_id, "inspected")
        terminal = store.get("lightning_terminals", int(strike["terminal_id"]))
        if terminal["status"] == "inspection_due":
            store.update("lightning_terminals", int(terminal["id"]), {"status": "in_service"})
    entry["terminal_status"] = store.get("lightning_terminals", int(strike["terminal_id"]))[
        "status"
    ]
    return entry


def record_repair(
    store: Store, terminal_id: int, repaired_at: str, work: str, cost_cents: int
) -> Record:
    """Repair a terminal and return it to service."""
    parse_ts(repaired_at, "repaired_at")
    with store.transaction():
        terminal = store.get("lightning_terminals", terminal_id)
        if terminal["status"] == "retired":
            raise ConflictError(f"terminal {terminal['code']} is retired")
        entry = store.create(
            "lightning_repairs",
            {
                "terminal_id": terminal_id,
                "repaired_at": repaired_at,
                "work": work,
                "cost_cents": cost_cents,
            },
        )
        store.update("lightning_terminals", terminal_id, {"status": "in_service"})
    return entry


def lightning_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tests, strikes, and repair money over a window."""
    return {
        "earth_tests": store.count_between("earth_resistance_tests", "tested_at", start, end),
        "earth_failures": store.count_between(
            "earth_resistance_tests", "tested_at", start, end, {"passed": 0}
        ),
        "strikes": store.count_between("lightning_strikes", "struck_at", start, end),
        "strikes_uninspected": store.count("lightning_strikes", {"status": "recorded"}),
        "repairs": store.count_between("lightning_repairs", "repaired_at", start, end),
        "repair_cost_cents": store.sum_between(
            "lightning_repairs", "cost_cents", "repaired_at", start, end
        ),
        "terminals_by_zone": store.group_counts(
            "lightning_terminals", "roof_zone", choices=ROOF_ZONES
        ),
        "total_strike_counter": store.sum_field("lightning_terminals", "strike_counter"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    roof_zones=ROOF_ZONES,
    earth_limit_tenths_ohm=EARTH_LIMIT_TENTHS_OHM,
    sphere_radii_m=list(SPHERE_RADII_M),
    surge_ratings_ka=list(SURGE_RATINGS_KA),
)
list_terminals = commands.lister(
    "lightning_terminals", order="code", filters=("roof_zone", "status")
)
add = commands.delegate(add_terminal, "code", "roof_zone", "radius_m:int")
test = commands.delegate(
    test_earth, "terminal_id:int", "tested_at", "resistance_tenths_ohm:int", "tester_name"
)
strike = commands.delegate(
    record_strike,
    "terminal_id:int",
    "struck_at",
    "counter_after:int",
    "surge_rating_ka:int",
    "surge_strike_ka:int",
)
inspect = commands.delegate(inspect_strike, "id:int", "inspected_at")
repair = commands.delegate(
    record_repair, "terminal_id:int", "repaired_at", "work", "cost_cents:int"
)
summary = commands.delegate(lightning_summary, "window")

COMMANDS = commands.registry(
    "lightning",
    ("catalogue", "Roof zones, earth limit, radii.", catalogue),
    ("terminals", "Air terminals by roof zone.", list_terminals),
    ("add", "Add a terminal (manager).", add),
    ("earth-test", "Test earth resistance.", test),
    ("strike", "Record a strike counter movement.", strike),
    ("inspect", "Inspect after a strike.", inspect),
    ("repair", "Repair a terminal (manager).", repair),
    ("summary", "Lightning summary (manager).", summary),
)
