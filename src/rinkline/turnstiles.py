"""Turnstiles: entry counts reconciled against admissions sold.

Rules unique to this slice:
- Counters only move forward. A reading below the previous
  reading for a lane is refused as a counter fault or reset
  without record; resets are explicit events with a reason.
- Entries for a period are the counter delta, never a typed
  total. Reconciliation compares that delta with admissions the
  operator supplies for the same window and reports the exact
  variance; variance past the tolerance is flagged, not rounded.
- A lane in free-exit mode counts exits separately, and occupancy
  is entries minus exits, never below zero: a negative computed
  occupancy means a counting fault and is reported as such.
- Tailgating alarms are recorded with the lane and explicit
  time; three alarms in a session window flag the lane for
  staffing review in the summary.
- Lane locations are viewer-safe. Readings need an operator;
  lanes, resets, and reconciliation need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

LANE_KINDS = ("entry", "exit", "bidirectional", "accessible")
VARIANCE_TOLERANCE_PCT = 2
ALARM_FLAG_COUNT = 3


def variance_pct(counted: int, admitted: int) -> int:
    """Signed variance in whole percent of admissions, exact floor."""
    if admitted < 1:
        raise ValidationError("admitted must be at least 1 to reconcile")
    return (counted - admitted) * 100 // admitted


def occupancy(entries: int, exits: int) -> int:
    """People inside; negative means a counting fault, reported."""
    return entries - exits


def _validate_reading(store: Store, values: Record) -> None:
    lane = store.get("turnstile_lanes", int(values["lane_id"]))
    if lane["status"] == "out_of_service" and "id" not in values:
        raise ConflictError(f"lane {lane['code']} is out of service")
    previous = store.latest(
        "turnstile_readings", where={"lane_id": values["lane_id"]}, order="recorded_at"
    )
    if (
        previous is not None
        and "id" not in values
        and int(values["counter"]) < int(previous["counter"])
    ):
        raise ValidationError("counter went backwards; record a reset with a reason")


LANE_SPEC = Spec(
    table="turnstile_lanes",
    fields=(
        text("code", max_length=20),
        text("location", max_length=60),
        text("kind", choices=LANE_KINDS),
        status("in_service", ("in_service", "out_of_service", "removed")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "removed"),
        "out_of_service": ("in_service", "removed"),
    },
)

READING_SPEC = Spec(
    table="turnstile_readings",
    fields=(
        ref("lane_id"),
        stamp("recorded_at"),
        count("counter", maximum=100_000_000),
        text("direction", choices=("entry", "exit")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

ALARM_SPEC = Spec(
    table="turnstile_alarms",
    fields=(
        ref("lane_id"),
        stamp("alarmed_at"),
        text("kind", choices=("tailgate", "forced", "wrong_way", "jam")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

RESET_SPEC = Spec(
    table="turnstile_resets",
    fields=(
        ref("lane_id"),
        stamp("reset_at"),
        count("counter_before", maximum=100_000_000),
        text("reason", max_length=120),
        text("reset_by", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (LANE_SPEC, READING_SPEC, ALARM_SPEC, RESET_SPEC)}

catalogue = commands.catalogue_of(
    lane_kinds=LANE_KINDS,
    variance_tolerance_pct=VARIANCE_TOLERANCE_PCT,
)
add_lane = commands.creator("turnstile_lanes", ("code", "location", "kind"))
list_lanes = commands.lister("turnstile_lanes", order="code", filters=("status",))
record_reading = commands.creator(
    "turnstile_readings", ("lane_id", "recorded_at", "counter", "direction")
)
record_alarm = commands.creator("turnstile_alarms", ("lane_id", "alarmed_at", "kind"))


@commands.options("lane_id", "reset_at", "counter_before", "reason")
def reset(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an explicit counter reset with its reason (manager)."""
    lane = ctx.store.get("turnstile_lanes", commands.require_int(args, "lane_id"))
    commands.require_date(args, "reset_at")
    return ctx.store.create(
        "turnstile_resets",
        {
            "lane_id": lane["id"],
            "reset_at": args["reset_at"],
            "counter_before": commands.require_int(args, "counter_before"),
            "reason": commands.require(args, "reason"),
            "reset_by": ctx.actor.name,
        },
    )


def _delta(ctx: commands.Context, args: commands.Args, direction: str) -> int:
    total = 0
    for lane in ctx.store.list("turnstile_lanes"):
        rows = commands.window_rows(
            ctx.store,
            "turnstile_readings",
            "recorded_at",
            args,
            where={"lane_id": lane["id"], "direction": direction},
            status="recorded",
        )
        if len(rows) >= 2:
            total += int(rows[-1]["counter"]) - int(rows[0]["counter"])
        elif rows:
            total += int(rows[0]["counter"])
    return total


@commands.options("from", "to", "admitted")
def reconcile(ctx: commands.Context, args: commands.Args) -> Record:
    """Counted entries against admissions sold, exact variance."""
    admitted = commands.require_int(args, "admitted")
    counted = _delta(ctx, args, "entry")
    exits = _delta(ctx, args, "exit")
    variance = variance_pct(counted, admitted)
    return {
        "counted_entries": counted,
        "counted_exits": exits,
        "occupancy": occupancy(counted, exits),
        "admitted": admitted,
        "variance": counted - admitted,
        "variance_pct": variance,
        "flagged": abs(variance) > VARIANCE_TOLERANCE_PCT,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Lane alarms and counted flow over a window (manager)."""
    alarms = commands.window_rows(
        ctx.store, "turnstile_alarms", "alarmed_at", args, status="recorded"
    )
    lanes = ctx.store.list("turnstile_lanes")
    by_lane: dict[str, int] = {}
    for alarm in alarms:
        lane = ctx.store.get("turnstile_lanes", int(alarm["lane_id"]))
        by_lane[str(lane["code"])] = by_lane.get(str(lane["code"]), 0) + 1
    return {
        "lanes": len(lanes),
        "lanes_in_service": commands.count_where(lanes, "status", "in_service"),
        "counted_entries": _delta(ctx, args, "entry"),
        "counted_exits": _delta(ctx, args, "exit"),
        "alarms": len(alarms),
        "flagged_lanes": sorted(code for code, n in by_lane.items() if n >= ALARM_FLAG_COUNT),
        "alarms_by_lane": by_lane,
    }


COMMANDS = (
    commands.cmd("turnstiles catalogue", "Lane kinds and tolerance.", catalogue),
    commands.cmd("turnstiles lanes", "List lanes.", list_lanes),
    commands.cmd("turnstiles lane-add", "Add a lane (manager).", add_lane),
    commands.cmd("turnstiles record", "Record a counter reading.", record_reading),
    commands.cmd("turnstiles alarm", "Record a lane alarm.", record_alarm),
    commands.cmd("turnstiles reset", "Record a counter reset (manager).", reset),
    commands.cmd("turnstiles reconcile", "Reconcile counts (manager).", reconcile),
    commands.cmd("turnstiles summary", "Turnstile summary (manager).", summary),
)
