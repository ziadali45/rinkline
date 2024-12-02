"""Dryland: off-ice gym slots, fitness tests, training blocks.

Rules unique to this slice:
- The gym holds 24 athletes a slot; a squad booking that would
  take a slot past capacity is refused, and slots cannot overlap
  in the same gym space.
- Fitness tests are exact measures, never adjectives: vertical
  jump in centimetres, 30 m sprint in hundredths of a second,
  plank in seconds. A test outside human range for the measure
  (a 900 cm jump) is a typing error and is refused.
- A training block is 4-12 weeks with a stated sessions-per-week;
  total planned sessions is computed, and a block whose end date
  disagrees with its weeks is refused.
- Strength loads are kilograms in tenths, and a one-rep-max
  estimate uses the Epley formula kept in tenths, so progress is
  comparable without float drift.
- Individual test results are sensitive for minors: registers are
  manager-only; the catalogue and slot list are public.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, clash_in, count, spec, stamp, status, text

GYM_CAPACITY = 24
SPACES = ("main_gym", "shooting_lane", "studio")
TEST_RANGES = {
    "vertical_jump_cm": (5, 120),
    "sprint_30m_hundredths": (300, 900),
    "plank_seconds": (5, 900),
    "beep_test_level_tenths": (10, 250),
    "pull_ups": (0, 60),
}
MIN_BLOCK_WEEKS = 4
MAX_BLOCK_WEEKS = 12


def epley_one_rep_max_tenths_kg(load_tenths_kg: int, reps: int) -> int:
    """Epley estimate in tenths of a kilogram, floored exactly."""
    if load_tenths_kg < 1:
        raise ValidationError("load must be at least 0.1 kg")
    if not 1 <= reps <= 30:
        raise ValidationError(f"reps must be 1-30: {reps}")
    if reps == 1:
        return load_tenths_kg
    return load_tenths_kg * (30 + reps) // 30


def block_sessions(weeks: int, sessions_per_week: int) -> int:
    if not MIN_BLOCK_WEEKS <= weeks <= MAX_BLOCK_WEEKS:
        raise ValidationError(f"weeks must be {MIN_BLOCK_WEEKS}-{MAX_BLOCK_WEEKS}")
    if not 1 <= sessions_per_week <= 6:
        raise ValidationError("sessions_per_week must be 1-6")
    return weeks * sessions_per_week


def _validate_slot(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts:
        raise ValidationError("slot ends_at must be after starts_at")
    if int(values["athletes"]) > GYM_CAPACITY:
        raise ValidationError(f"the gym holds {GYM_CAPACITY} athletes a slot")
    clash = clash_in(
        store.list("dryland_slots", where={"space": values["space"]}),
        starts,
        ends,
        exclude_id=values.get("id"),
    )
    if clash is not None and clash["status"] == "booked":
        raise ConflictError(f"overlaps dryland slot #{clash['id']} in {values['space']}")


def _validate_test(_store: Store, values: Record) -> None:
    low, high = TEST_RANGES[str(values["test_kind"])]
    if not low <= int(values["result"]) <= high:
        raise ValidationError(
            f"{values['test_kind']} result must be {low}-{high}: {values['result']}"
        )


def _validate_block(_store: Store, values: Record) -> None:
    planned = block_sessions(int(values["weeks"]), int(values["sessions_per_week"]))
    values["planned_sessions"] = planned
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    expected_end = starts + timedelta(weeks=int(values["weeks"]))
    if parse_ts(str(values["ends_at"]), "ends_at") != expected_end:
        raise ValidationError(
            f"ends_at must be starts_at plus {values['weeks']} weeks: {format_ts(expected_end)}"
        )


SLOT_SPEC = spec(
    "dryland_slots",
    space=text(choices=SPACES),
    squad_name=text(),
    starts_at=stamp(),
    ends_at=stamp(),
    athletes=count(minimum=1, maximum=GYM_CAPACITY),
    coach_name=text(),
    status=status("booked", ("booked", "completed", "cancelled")),
    transitions={"booked": ("completed", "cancelled")},
    validate=_validate_slot,
)

TEST_SPEC = spec(
    "dryland_tests",
    athlete_name=text(),
    age_group=text(choices=("u11", "u13", "u15", "u18", "senior")),
    test_kind=text(choices=tuple(TEST_RANGES)),
    result=count(minimum=0, maximum=10_000),
    tested_at=stamp(),
    tester_name=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_test,
)

BLOCK_SPEC = spec(
    "dryland_blocks",
    squad_name=text(),
    focus=text(choices=("strength", "speed", "endurance", "mobility", "mixed")),
    starts_at=stamp(),
    ends_at=stamp(),
    weeks=count(minimum=MIN_BLOCK_WEEKS, maximum=MAX_BLOCK_WEEKS),
    sessions_per_week=count(minimum=1, maximum=6),
    planned_sessions=count(minimum=0, maximum=200, default=0),
    status=status("planned", ("planned", "active", "completed", "cancelled")),
    transitions={
        "planned": ("active", "cancelled"),
        "active": ("completed", "cancelled"),
    },
    validate=_validate_block,
)

SPECS = {s.table: s for s in (SLOT_SPEC, TEST_SPEC, BLOCK_SPEC)}


# -- service layer ---------------------------------------------------
def athlete_progress(store: Store, athlete_name: str, test_kind: str) -> Record:
    """First, latest, and best result for one athlete and test."""
    rows = [
        row
        for row in store.list(
            "dryland_tests",
            where={"athlete_name": athlete_name, "test_kind": test_kind},
            order="tested_at",
        )
        if row["status"] == "recorded"
    ]
    if test_kind not in TEST_RANGES:
        raise ValidationError(f"unknown test kind {test_kind!r}")
    lower_is_better = test_kind == "sprint_30m_hundredths"
    results = [int(row["result"]) for row in rows]
    return {
        "athlete_name": athlete_name,
        "test_kind": test_kind,
        "tests": len(rows),
        "first_result": results[0] if results else None,
        "latest_result": results[-1] if results else None,
        "best_result": (min(results) if lower_is_better else max(results)) if results else None,
        "improvement": (
            (results[0] - results[-1]) if lower_is_better else (results[-1] - results[0])
        )
        if len(results) >= 2
        else None,
    }


def slot_utilisation(store: Store, start: datetime, end: datetime) -> Record:
    """Booked athlete-places against capacity over a window."""
    slots = store.list_between(
        "dryland_slots",
        "starts_at",
        format_ts(start),
        format_ts(end),
        where={"status": "booked"},
    )
    places = commands.total_cents(slots, "athletes")
    capacity = len(slots) * GYM_CAPACITY
    return {
        "slots": len(slots),
        "athlete_places_booked": places,
        "athlete_places_capacity": capacity,
        "utilisation_bps": places * 10_000 // capacity if capacity else 0,
        "by_space": commands.counts_by(slots, "space", SPACES),
    }


def dryland_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Slots, tests, and blocks over a window (manager)."""
    tests = store.list_between(
        "dryland_tests",
        "tested_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    blocks = store.list_between("dryland_blocks", "starts_at", format_ts(start), format_ts(end))
    return {
        "tests_recorded": len(tests),
        "athletes_tested": len({str(row["athlete_name"]) for row in tests}),
        "blocks_starting": len(blocks),
        "planned_sessions": commands.total_cents(blocks, "planned_sessions"),
        **slot_utilisation(store, start, end),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    spaces=SPACES,
    gym_capacity=GYM_CAPACITY,
    test_ranges={kind: list(bounds) for kind, bounds in TEST_RANGES.items()},
    block_weeks=[MIN_BLOCK_WEEKS, MAX_BLOCK_WEEKS],
)
list_slots = commands.lister(
    "dryland_slots", order="starts_at", filters=("space", "status", "squad_name")
)
book_slot = commands.creator(
    "dryland_slots",
    ("space", "squad_name", "starts_at", "ends_at", "athletes", "coach_name"),
)
complete_slot = commands.dated_transitioner("dryland_slots", "completed")
record_test = commands.creator(
    "dryland_tests",
    ("athlete_name", "age_group", "test_kind", "result", "tested_at", "tester_name"),
)
list_tests = commands.lister(
    "dryland_tests", order="tested_at", filters=("athlete_name", "test_kind", "age_group")
)
add_block = commands.creator(
    "dryland_blocks",
    ("squad_name", "focus", "starts_at", "ends_at", "weeks", "sessions_per_week"),
)
list_blocks = commands.lister(
    "dryland_blocks", order="starts_at", filters=("squad_name", "focus", "status")
)


@commands.options("athlete_name", "test_kind")
def progress(ctx: commands.Context, args: commands.Args) -> Record:
    """One athlete's progress on one test (manager)."""
    return athlete_progress(
        ctx.store, commands.require(args, "athlete_name"), commands.require(args, "test_kind")
    )


@commands.options("load_tenths_kg", "reps")
def one_rep_max(_ctx: commands.Context, args: commands.Args) -> Record:
    load = commands.require_int(args, "load_tenths_kg")
    reps = commands.require_int(args, "reps")
    return {
        "load_tenths_kg": load,
        "reps": reps,
        "one_rep_max_tenths_kg": epley_one_rep_max_tenths_kg(load, reps),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Dryland summary over a window (manager)."""
    start, end = commands.date_window(args)
    return dryland_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "dryland",
    ("catalogue", "Spaces, capacity, test ranges.", catalogue),
    ("slots", "Gym slot bookings.", list_slots),
    ("book", "Book a gym slot for a squad.", book_slot),
    ("complete", "Complete a gym slot.", complete_slot),
    ("test-record", "Record a fitness test (manager).", record_test),
    ("tests", "Fitness test register (manager).", list_tests),
    ("progress", "Athlete progress on a test (manager).", progress),
    ("block-add", "Plan a training block (manager).", add_block),
    ("blocks", "Training block register (manager).", list_blocks),
    ("one-rep-max", "Epley one-rep-max estimate.", one_rep_max),
    ("summary", "Dryland summary over a window (manager).", summary),
)
