"""Game clock: sync checks, period timing, and horn tests.

Rules unique to this slice:
- The scoreboard clock is synced against a reference before a
  game; drift is measured in exact milliseconds and a check
  beyond 500 ms fails. A clock whose latest check failed, or
  whose last pass is older than seven days at the stated game
  time, is not cleared to run a game — the clearance answer names
  the reason instead of returning a bare boolean.
- Period length depends on the level (20 minutes senior, 15
  junior, 12 youth, 10 mini) and is computed, never typed. A
  recorded period that ran short or long against its level is
  flagged with the exact variance in seconds; stoppages are
  counted and totalled separately so a long period caused by
  whistles reads differently from a clock error.
- The horn is tested in decibels at the far bench; below 85 dB
  the test fails, because a horn the far bench cannot hear is
  decoration. A failed horn test takes the clock out of service
  in the same transaction until a passing test returns it.
- Clock list and clearance are viewer-safe (no names beyond the
  checker). Sync checks, period records, and horn tests need an
  operator; adding clocks and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

LEVEL_PERIOD_MINUTES = {"senior": 20, "junior": 15, "youth": 12, "mini": 10}
LEVELS = tuple(LEVEL_PERIOD_MINUTES)
DRIFT_LIMIT_MS = 500
SYNC_VALID_DAYS = 7
HORN_MIN_DB = 85
PERIOD_VARIANCE_TOLERANCE_SECONDS = 30


def period_seconds(level: str) -> int:
    """Regulation period length in seconds for a level."""
    try:
        return LEVEL_PERIOD_MINUTES[level] * 60
    except KeyError:
        raise ValidationError(f"level must be one of {LEVELS}: {level!r}") from None


def sync_ok(drift_ms: int) -> bool:
    """True when clock drift is inside the half-second limit."""
    return abs(drift_ms) <= DRIFT_LIMIT_MS


def horn_ok(decibels: int) -> bool:
    """True when the horn is audible at the far bench."""
    if not 0 <= decibels <= 140:
        raise ValidationError("decibels must be 0-140")
    return decibels >= HORN_MIN_DB


def _validate_period(_store: Store, values: Record) -> None:
    expected = period_seconds(str(values["level"]))
    if int(values["regulation_seconds"]) != expected:
        raise ValidationError(f"regulation_seconds must be the computed {expected}")
    variance = int(values["played_seconds"]) - expected
    if int(values["variance_seconds"]) != variance:
        raise ValidationError(f"variance_seconds must be the computed {variance}")


CLOCK_SPEC = spec(
    "game_clocks",
    code=text(max_length=20),
    sheet_label=text(max_length=60),
    display_digits=count(minimum=3, maximum=6, default=4),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

SYNC_SPEC = spec(
    "clock_sync_checks",
    clock_id=ref(),
    checked_at=stamp(),
    drift_ms=count(minimum=-60_000, maximum=60_000, default=0),
    passed=flag(),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

PERIOD_SPEC = spec(
    "period_timings",
    clock_id=ref(),
    game_label=text(max_length=80),
    level=text(choices=LEVELS),
    period_number=count(minimum=1, maximum=6),
    played_seconds=count(maximum=7_200),
    regulation_seconds=count(maximum=7_200),
    variance_seconds=count(minimum=-7_200, maximum=7_200, default=0),
    stoppages=count(maximum=500, default=0),
    stoppage_seconds=count(maximum=7_200, default=0),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_period,
)

HORN_SPEC = spec(
    "horn_tests",
    clock_id=ref(),
    tested_at=stamp(),
    decibels=count(maximum=140),
    passed=flag(),
    tester_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (CLOCK_SPEC, SYNC_SPEC, PERIOD_SPEC, HORN_SPEC)}


# -- service layer ---------------------------------------------------
def record_sync(
    store: Store, clock_id: int, checked_at: str, drift_ms: int, checker_name: str
) -> Record:
    """Sync-check a clock; the verdict derives from the drift."""
    parse_ts(checked_at, "checked_at")
    clock = store.get("game_clocks", clock_id)
    if clock["status"] == "retired":
        raise ConflictError(f"clock {clock['code']} is retired")
    entry = store.create(
        "clock_sync_checks",
        {
            "clock_id": clock_id,
            "checked_at": checked_at,
            "drift_ms": drift_ms,
            "passed": 1 if sync_ok(drift_ms) else 0,
            "checker_name": checker_name,
        },
    )
    entry["drift_limit_ms"] = DRIFT_LIMIT_MS
    entry["valid_until"] = format_ts(parse_ts(checked_at) + timedelta(days=SYNC_VALID_DAYS))
    return entry


def clock_clearance(store: Store, clock_id: int, at: datetime) -> Record:
    """Whether a clock may run a game at an explicit instant."""
    clock = store.get("game_clocks", clock_id)
    checks = store.list(
        "clock_sync_checks",
        where={"clock_id": clock_id, "status": "recorded"},
        order="checked_at",
    )
    latest = checks[-1] if checks else None
    if clock["status"] != "in_service":
        reason = f"clock is {clock['status']}"
    elif latest is None:
        reason = "no sync check recorded"
    elif not int(latest["passed"]):
        reason = f"latest sync check failed at {latest['checked_at']}"
    elif parse_ts(str(latest["checked_at"])) + timedelta(days=SYNC_VALID_DAYS) < at:
        reason = f"sync check from {latest['checked_at']} is stale"
    else:
        reason = "synced and in service"
    return {
        "clock_id": clock_id,
        "code": clock["code"],
        "cleared": reason == "synced and in service",
        "reason": reason,
        "latest_drift_ms": int(latest["drift_ms"]) if latest else None,
        "latest_checked_at": latest["checked_at"] if latest else None,
    }


def record_period(
    store: Store,
    clock_id: int,
    game_label: str,
    level: str,
    period_number: int,
    played_seconds: int,
    stoppages: int,
    stoppage_seconds: int,
    recorded_at: str,
) -> Record:
    """Record a played period against its regulation length."""
    parse_ts(recorded_at, "recorded_at")
    regulation = period_seconds(level)
    entry = store.create(
        "period_timings",
        {
            "clock_id": clock_id,
            "game_label": game_label,
            "level": level,
            "period_number": period_number,
            "played_seconds": played_seconds,
            "regulation_seconds": regulation,
            "variance_seconds": played_seconds - regulation,
            "stoppages": stoppages,
            "stoppage_seconds": stoppage_seconds,
            "recorded_at": recorded_at,
        },
    )
    entry["within_tolerance"] = (
        abs(played_seconds - regulation) <= PERIOD_VARIANCE_TOLERANCE_SECONDS
    )
    return entry


def record_horn_test(
    store: Store, clock_id: int, tested_at: str, decibels: int, tester_name: str
) -> Record:
    """Test the horn; a failure sidelines the clock at once."""
    parse_ts(tested_at, "tested_at")
    passed = horn_ok(decibels)
    with store.transaction():
        clock = store.get("game_clocks", clock_id)
        entry = store.create(
            "horn_tests",
            {
                "clock_id": clock_id,
                "tested_at": tested_at,
                "decibels": decibels,
                "passed": 1 if passed else 0,
                "tester_name": tester_name,
            },
        )
        if not passed and clock["status"] == "in_service":
            store.transition("game_clocks", clock_id, "out_of_service")
        elif passed and clock["status"] == "out_of_service":
            store.transition("game_clocks", clock_id, "in_service")
    entry["clock_status"] = store.get("game_clocks", clock_id)["status"]
    return entry


def clock_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sync, period variance, stoppages, and horn results."""
    return {
        "sync_checks": store.count_between("clock_sync_checks", "checked_at", start, end),
        "sync_failed": store.count_between(
            "clock_sync_checks", "checked_at", start, end, {"passed": 0}
        ),
        "periods": store.count_between("period_timings", "recorded_at", start, end),
        "periods_by_level": store.group_counts(
            "period_timings", "level", window=("recorded_at", start, end), choices=LEVELS
        ),
        "stoppages": store.sum_between("period_timings", "stoppages", "recorded_at", start, end),
        "stoppage_seconds": store.sum_between(
            "period_timings", "stoppage_seconds", "recorded_at", start, end
        ),
        "horn_tests": store.count_between("horn_tests", "tested_at", start, end),
        "horn_failed": store.count_between("horn_tests", "tested_at", start, end, {"passed": 0}),
        "clocks_in_service": store.count("game_clocks", {"status": "in_service"}),
        "clocks_out_of_service": store.count("game_clocks", {"status": "out_of_service"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    levels=LEVELS,
    period_minutes=dict(LEVEL_PERIOD_MINUTES),
    drift_limit_ms=DRIFT_LIMIT_MS,
    sync_valid_days=SYNC_VALID_DAYS,
    horn_min_db=HORN_MIN_DB,
)
add_clock = commands.creator("game_clocks", ("code", "sheet_label", "display_digits"))
list_clocks = commands.lister("game_clocks", order="code", filters=("status",))
retire_clock = commands.dated_transitioner("game_clocks", "retired")
sync = commands.delegate(
    record_sync, "clock_id:int", "checked_at", "drift_ms:int=0", "checker_name"
)
clearance = commands.delegate(clock_clearance, "clock_id:int", "at:date")
period = commands.delegate(
    record_period,
    "clock_id:int",
    "game_label",
    "level",
    "period_number:int",
    "played_seconds:int",
    "stoppages:int=0",
    "stoppage_seconds:int=0",
    "recorded_at",
)
horn = commands.delegate(
    record_horn_test, "clock_id:int", "tested_at", "decibels:int", "tester_name"
)
summary = commands.delegate(clock_summary, "window")

COMMANDS = commands.registry(
    "gameclock",
    ("catalogue", "Levels, drift and horn limits.", catalogue),
    ("clock-add", "Add a game clock (manager).", add_clock),
    ("clocks", "Game clocks.", list_clocks),
    ("clock-retire", "Retire a clock (manager).", retire_clock),
    ("sync", "Record a sync check.", sync),
    ("clearance", "May this clock run a game?", clearance),
    ("period", "Record a played period.", period),
    ("horn-test", "Test the horn in decibels.", horn),
    ("summary", "Game clock summary (manager).", summary),
)
