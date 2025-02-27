"""Team benches and gates: latches, capacity, and bottle racks.

Rules unique to this slice:
- A bench gate that swings open mid-shift is a collision with a
  door. Latches are checked before every game, and the check
  states the latch throw in exact millimetres; under eight
  millimetres of engagement the gate is chained shut and the
  bench is flagged until the latch is replaced.
- Bench capacity is seated players, stated per bench. A roster
  larger than the bench puts players standing in the gate swing,
  so the game-day allocation refuses the overflow by count.
- Water bottles live in numbered racks, one per player, because
  a shared bottle is how a whole roster catches the same cold.
  Rack slots are counted and a missing bottle is a named slot.
- Gate hinges are greased on a stated interval in days; the due
  date derives from the last greasing stamp, and an overdue
  gate is listed before it starts to sag and scrape the ice.
- The catalogue and bench list are viewer-safe. Checks and
  allocations need an operator; bench changes, repair money,
  and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

BENCH_SIDES = ("home", "away", "penalty_adjacent", "officials")
MIN_THROW_MM = 8
GREASE_INTERVAL_DAYS = 90
BOTTLE_SLOTS_PER_RACK = 25


def latch_ok(throw_mm: int) -> bool:
    """True when latch engagement holds a gate against a check."""
    if throw_mm < 0 or throw_mm > 60:
        raise ValidationError("throw_mm must sit between 0 and 60")
    return throw_mm >= MIN_THROW_MM


def grease_due_at(last_greased_at: str) -> str:
    """Next hinge greasing date, ninety days after the last."""
    return format_ts(
        parse_ts(last_greased_at, "last_greased_at") + timedelta(days=GREASE_INTERVAL_DAYS)
    )


def bottles_missing(slots: int, present: int) -> int:
    """Named rack slots with no bottle, never negative."""
    if slots < 0 or present < 0 or present > slots:
        raise ValidationError("present cannot pass slots")
    return slots - present


BENCH_SPEC = spec(
    "team_benches",
    code=text(max_length=20),
    side=text(choices=BENCH_SIDES),
    capacity=count(minimum=1, maximum=60),
    bottle_slots=count(maximum=100, default=BOTTLE_SLOTS_PER_RACK),
    last_greased_at=stamp(),
    status=status("in_service", ("in_service", "gate_chained", "repair", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("gate_chained", "repair", "retired"),
        "gate_chained": ("in_service", "repair", "retired"),
        "repair": ("in_service", "retired"),
    },
)

CHECK_SPEC = spec(
    "bench_gate_checks",
    bench_id=ref(),
    checked_at=stamp(),
    throw_mm=count(maximum=60),
    passed=count(maximum=1, default=0),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

ALLOCATION_SPEC = spec(
    "bench_allocations",
    bench_id=ref(),
    game_label=text(max_length=80),
    roster=count(minimum=1, maximum=60),
    bottles_present=count(maximum=100),
    allocated_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

REPAIR_SPEC = spec(
    "bench_repairs",
    bench_id=ref(),
    repaired_at=stamp(),
    work=text(max_length=120),
    cost_cents=money(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (BENCH_SPEC, CHECK_SPEC, ALLOCATION_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def add_bench(
    store: Store, code: str, side: str, capacity: int, bottle_slots: int, last_greased_at: str
) -> Record:
    """Add a bench with seated capacity and bottle rack slots."""
    parse_ts(last_greased_at, "last_greased_at")
    entry = store.create(
        "team_benches",
        {
            "code": code,
            "side": side,
            "capacity": capacity,
            "bottle_slots": bottle_slots,
            "last_greased_at": last_greased_at,
        },
    )
    entry["grease_due_at"] = grease_due_at(last_greased_at)
    return entry


def check_gate(
    store: Store, bench_id: int, checked_at: str, throw_mm: int, checker_name: str
) -> Record:
    """Check a gate latch; short throw chains the gate shut."""
    parse_ts(checked_at, "checked_at")
    passed = latch_ok(throw_mm)
    with store.transaction():
        bench = store.get("team_benches", bench_id)
        if bench["status"] == "retired":
            raise ConflictError(f"bench {bench['code']} is retired")
        entry = store.create(
            "bench_gate_checks",
            {
                "bench_id": bench_id,
                "checked_at": checked_at,
                "throw_mm": throw_mm,
                "passed": 1 if passed else 0,
                "checker_name": checker_name,
            },
        )
        if not passed and bench["status"] == "in_service":
            store.update("team_benches", bench_id, {"status": "gate_chained"})
        elif passed and bench["status"] == "gate_chained":
            store.update("team_benches", bench_id, {"status": "in_service"})
    entry["min_throw_mm"] = MIN_THROW_MM
    return entry


def allocate_bench(
    store: Store,
    bench_id: int,
    game_label: str,
    roster: int,
    bottles_present: int,
    allocated_at: str,
) -> Record:
    """Allocate a bench to a game inside capacity and rack counts."""
    parse_ts(allocated_at, "allocated_at")
    with store.transaction():
        bench = store.get_in("team_benches", bench_id, ("in_service",), "team bench")
        if roster > int(bench["capacity"]):
            raise ConflictError(
                f"roster {roster} passes bench {bench['code']} capacity {bench['capacity']}"
            )
        entry = store.create(
            "bench_allocations",
            {
                "bench_id": bench_id,
                "game_label": game_label,
                "roster": roster,
                "bottles_present": bottles_present,
                "allocated_at": allocated_at,
            },
        )
    entry["bottles_missing"] = bottles_missing(int(bench["bottle_slots"]), bottles_present)
    entry["seats_spare"] = int(bench["capacity"]) - roster
    return entry


def grease_hinges(store: Store, bench_id: int, greased_at: str) -> Record:
    """Grease gate hinges and restart the ninety-day clock."""
    parse_ts(greased_at, "greased_at")
    bench = store.get("team_benches", bench_id)
    if bench["status"] == "retired":
        raise ConflictError(f"bench {bench['code']} is retired")
    entry = store.update("team_benches", bench_id, {"last_greased_at": greased_at})
    entry["grease_due_at"] = grease_due_at(greased_at)
    return entry


def grease_overdue(store: Store, at: datetime) -> list[Record]:
    """Benches whose hinge greasing date has passed, oldest first."""
    rows: list[Record] = []
    for bench in store.list("team_benches", order="last_greased_at"):
        if bench["status"] == "retired":
            continue
        due = parse_ts(grease_due_at(str(bench["last_greased_at"])))
        if due < at:
            rows.append(
                {
                    "code": bench["code"],
                    "grease_due_at": format_ts(due),
                    "days_overdue": (at - due).days,
                }
            )
    return rows


def record_repair(
    store: Store, bench_id: int, repaired_at: str, work: str, cost_cents: int
) -> Record:
    """Repair a bench and return it to service."""
    parse_ts(repaired_at, "repaired_at")
    with store.transaction():
        bench = store.get("team_benches", bench_id)
        if bench["status"] == "retired":
            raise ConflictError(f"bench {bench['code']} is retired")
        entry = store.create(
            "bench_repairs",
            {
                "bench_id": bench_id,
                "repaired_at": repaired_at,
                "work": work,
                "cost_cents": cost_cents,
            },
        )
        store.update("team_benches", bench_id, {"status": "in_service"})
    return entry


def bench_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Checks, allocations, and repair money over a window."""
    return {
        "gate_checks": store.count_between("bench_gate_checks", "checked_at", start, end),
        "gate_failures": store.count_between(
            "bench_gate_checks", "checked_at", start, end, {"passed": 0}
        ),
        "allocations": store.count_between("bench_allocations", "allocated_at", start, end),
        "players_seated": store.sum_between(
            "bench_allocations", "roster", "allocated_at", start, end
        ),
        "repairs": store.count_between("bench_repairs", "repaired_at", start, end),
        "repair_cost_cents": store.sum_between(
            "bench_repairs", "cost_cents", "repaired_at", start, end
        ),
        "benches_by_side": store.group_counts("team_benches", "side", choices=BENCH_SIDES),
        "gates_chained": store.count("team_benches", {"status": "gate_chained"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    bench_sides=BENCH_SIDES,
    min_throw_mm=MIN_THROW_MM,
    grease_interval_days=GREASE_INTERVAL_DAYS,
    bottle_slots_per_rack=BOTTLE_SLOTS_PER_RACK,
)
list_benches = commands.lister("team_benches", order="code", filters=("side", "status"))
add = commands.delegate(
    add_bench, "code", "side", "capacity:int", "bottle_slots:int=25", "last_greased_at"
)
check = commands.delegate(check_gate, "bench_id:int", "checked_at", "throw_mm:int", "checker_name")
allocate = commands.delegate(
    allocate_bench,
    "bench_id:int",
    "game_label",
    "roster:int",
    "bottles_present:int",
    "allocated_at",
)
grease = commands.delegate(grease_hinges, "id:int", "greased_at")
overdue = commands.delegate(grease_overdue, "at:date")
repair = commands.delegate(record_repair, "bench_id:int", "repaired_at", "work", "cost_cents:int")
summary = commands.delegate(bench_summary, "window")

COMMANDS = commands.registry(
    "benches",
    ("catalogue", "Sides, latch throw, grease interval.", catalogue),
    ("list", "Team benches.", list_benches),
    ("add", "Add a bench (manager).", add),
    ("gate-check", "Check a gate latch throw.", check),
    ("allocate", "Allocate a bench to a game.", allocate),
    ("grease", "Grease gate hinges.", grease),
    ("grease-overdue", "Benches past greasing (manager).", overdue),
    ("repair", "Repair a bench (manager).", repair),
    ("summary", "Bench summary (manager).", summary),
)
