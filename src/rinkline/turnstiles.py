"""Turnstiles: entry counts reconciled against admissions sold.

Rules unique to this slice:
- Counters only move forward. A reading below the previous
  reading for a lane is refused as a counter fault or reset
  without record; resets are explicit events with a reason and
  the authenticated actor stamped by the server, never typed.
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
- Lane closures are planned windows with a reason: a counter
  reading inside a closure window for that lane is refused,
  because a closed lane that counts people is either a fault
  or people climbing it, and either way it is not data. Closures
  for one lane may not overlap each other.
- Throughput is exact: counted entries per lane over the window
  divided by whole window hours, so a lane doing twice the work
  of its neighbour is visible before it wears out.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate. Counter and closure checks
  run inside the creating transaction.
- Lane locations are viewer-safe. Readings need an operator;
  lanes, closures, resets, and reconciliation need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, overlaps, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

LANE_KINDS = ("entry", "exit", "bidirectional", "accessible")
ALARM_KINDS = ("tailgate", "forced", "wrong_way", "jam")
CLOSURE_REASONS = ("maintenance", "event", "fault", "cleaning", "other")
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


def throughput_per_hour(counted: int, start: datetime, end: datetime) -> int:
    """Counted entries per whole window hour, exact floor."""
    hours = int((end - start).total_seconds() // 3600)
    if hours < 1:
        raise ValidationError("window must cover at least one whole hour")
    return counted // hours


def _validate_reading(store: Store, values: Record) -> None:
    lane = store.get("turnstile_lanes", int(values["lane_id"]))
    if lane["status"] == "out_of_service" and "id" not in values:
        raise ConflictError(f"lane {lane['code']} is out of service")
    # Entry and exit counters are separate dials on the same lane;
    # each is checked against its own previous reading only.
    previous = store.latest(
        "turnstile_readings",
        where={"lane_id": values["lane_id"], "direction": values["direction"]},
        order="recorded_at",
    )
    if (
        previous is not None
        and "id" not in values
        and int(values["counter"]) < int(previous["counter"])
    ):
        raise ValidationError("counter went backwards; record a reset with a reason")
    if "id" not in values:
        recorded = parse_ts(str(values["recorded_at"]))
        for closure in store.list(
            "turnstile_closures", where={"lane_id": values["lane_id"], "status": "planned"}
        ):
            if parse_ts(str(closure["starts_at"])) <= recorded < parse_ts(str(closure["ends_at"])):
                raise ConflictError(f"lane {lane['code']} is closed at that time")


def _validate_closure(store: Store, values: Record) -> None:
    starts, ends = parse_ts(str(values["starts_at"])), parse_ts(str(values["ends_at"]))
    if ends <= starts:
        raise ValidationError("closure ends_at must be after starts_at")
    for other in store.list(
        "turnstile_closures", where={"lane_id": values["lane_id"], "status": "planned"}
    ):
        if other["id"] == values.get("id"):
            continue
        if overlaps(
            starts, ends, parse_ts(str(other["starts_at"])), parse_ts(str(other["ends_at"]))
        ):
            raise ConflictError("closure overlaps another closure for that lane")


LANE_SPEC = spec(
    "turnstile_lanes",
    code=text(max_length=20),
    location=text(max_length=60),
    kind=text(choices=LANE_KINDS),
    status=status("in_service", ("in_service", "out_of_service", "removed")),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "removed"),
        "out_of_service": ("in_service", "removed"),
    },
)

READING_SPEC = spec(
    "turnstile_readings",
    lane_id=ref(),
    recorded_at=stamp(),
    counter=count(maximum=100_000_000),
    direction=text(choices=("entry", "exit")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

ALARM_SPEC = spec(
    "turnstile_alarms",
    lane_id=ref(),
    alarmed_at=stamp(),
    kind=text(choices=ALARM_KINDS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

RESET_SPEC = spec(
    "turnstile_resets",
    lane_id=ref(),
    reset_at=stamp(),
    counter_before=count(maximum=100_000_000),
    reason=text(max_length=120),
    reset_by=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

CLOSURE_SPEC = spec(
    "turnstile_closures",
    lane_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    reason=text(choices=CLOSURE_REASONS),
    note=text(max_length=120, required=False, default=""),
    status=status("planned", ("planned", "cancelled", "done")),
    transitions={"planned": ("cancelled", "done")},
    validate=_validate_closure,
)

SPECS = {s.table: s for s in (LANE_SPEC, READING_SPEC, ALARM_SPEC, RESET_SPEC, CLOSURE_SPEC)}


# -- service layer ---------------------------------------------------
def counter_delta(store: Store, start: datetime, end: datetime, direction: str) -> int:
    """Counted movement in a direction: per-lane counter deltas."""
    total = 0
    for lane in store.list("turnstile_lanes"):
        rows = store.list_between(
            "turnstile_readings",
            "recorded_at",
            format_ts(start),
            format_ts(end),
            where={"lane_id": lane["id"], "direction": direction, "status": "recorded"},
        )
        if len(rows) >= 2:
            total += int(rows[-1]["counter"]) - int(rows[0]["counter"])
        elif rows:
            total += int(rows[0]["counter"])
    return total


def record_reset(
    store: Store, lane_id: int, reset_at: str, counter_before: int, reason: str, actor_name: str
) -> Record:
    """Record an explicit counter reset, actor stamped by server."""
    lane = store.get("turnstile_lanes", lane_id)
    parse_ts(reset_at, "reset_at")
    return store.create(
        "turnstile_resets",
        {
            "lane_id": lane["id"],
            "reset_at": reset_at,
            "counter_before": counter_before,
            "reason": reason,
            "reset_by": actor_name,
        },
    )


def reconcile_counts(store: Store, start: datetime, end: datetime, admitted: int) -> Record:
    """Counted entries against admissions sold, exact variance."""
    counted = counter_delta(store, start, end, "entry")
    exits = counter_delta(store, start, end, "exit")
    variance = variance_pct(counted, admitted)
    inside = occupancy(counted, exits)
    return {
        "counted_entries": counted,
        "counted_exits": exits,
        "occupancy": inside,
        "occupancy_fault": inside < 0,
        "admitted": admitted,
        "variance": counted - admitted,
        "variance_pct": variance,
        "flagged": abs(variance) > VARIANCE_TOLERANCE_PCT,
        "entries_per_hour": throughput_per_hour(counted, start, end),
    }


def lane_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Lane alarms, counted flow, and closures over a window."""
    alarms = store.list_between(
        "turnstile_alarms",
        "alarmed_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    closures = store.list_between(
        "turnstile_closures", "starts_at", format_ts(start), format_ts(end)
    )
    lanes = store.list("turnstile_lanes")
    codes = {int(lane["id"]): str(lane["code"]) for lane in lanes}
    by_lane: dict[str, int] = {}
    for alarm in alarms:
        code = codes[int(alarm["lane_id"])]
        by_lane[code] = by_lane.get(code, 0) + 1
    entries = counter_delta(store, start, end, "entry")
    exits = counter_delta(store, start, end, "exit")
    return {
        "lanes": len(lanes),
        "lanes_by_status": commands.counts_by(
            lanes, "status", ("in_service", "out_of_service", "removed")
        ),
        "lanes_in_service": commands.count_where(lanes, "status", "in_service"),
        "counted_entries": entries,
        "counted_exits": exits,
        "occupancy": occupancy(entries, exits),
        "alarms": len(alarms),
        "alarms_by_kind": commands.counts_by(alarms, "kind", ALARM_KINDS),
        "flagged_lanes": sorted(code for code, n in by_lane.items() if n >= ALARM_FLAG_COUNT),
        "alarms_by_lane": by_lane,
        "closures": len(closures),
        "closure_minutes": sum(
            int((parse_ts(str(r["ends_at"])) - parse_ts(str(r["starts_at"]))).total_seconds() // 60)
            for r in closures
            if r["status"] != "cancelled"
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    lane_kinds=LANE_KINDS,
    alarm_kinds=ALARM_KINDS,
    closure_reasons=CLOSURE_REASONS,
    variance_tolerance_pct=VARIANCE_TOLERANCE_PCT,
)
add_lane = commands.creator("turnstile_lanes", ("code", "location", "kind"))
list_lanes = commands.lister("turnstile_lanes", order="code", filters=("status",))
record_reading = commands.creator(
    "turnstile_readings", ("lane_id", "recorded_at", "counter", "direction")
)
record_alarm = commands.creator("turnstile_alarms", ("lane_id", "alarmed_at", "kind"))
add_closure = commands.creator(
    "turnstile_closures", ("lane_id", "starts_at", "ends_at", "reason", "note")
)
list_closures = commands.lister(
    "turnstile_closures", order="starts_at", filters=("status",), int_filters=("lane_id",)
)
cancel_closure = commands.dated_transitioner("turnstile_closures", "cancelled")


@commands.options("lane_id", "reset_at", "counter_before", "reason")
def reset(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an explicit counter reset with its reason (manager)."""
    commands.require_date(args, "reset_at")
    return record_reset(
        ctx.store,
        commands.require_int(args, "lane_id"),
        args["reset_at"],
        commands.require_int(args, "counter_before"),
        commands.require(args, "reason"),
        ctx.actor.name,
    )


@commands.options("from", "to", "admitted")
def reconcile(ctx: commands.Context, args: commands.Args) -> Record:
    """Counted entries against admissions sold, exact variance."""
    start, end = commands.date_window(args)
    return reconcile_counts(ctx.store, start, end, commands.require_int(args, "admitted"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Lane alarms and counted flow over a window (manager)."""
    start, end = commands.date_window(args)
    return lane_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "turnstiles",
    ("catalogue", "Lane kinds and tolerance.", catalogue),
    ("lanes", "List lanes.", list_lanes),
    ("lane-add", "Add a lane (manager).", add_lane),
    ("record", "Record a counter reading.", record_reading),
    ("alarm", "Record a lane alarm.", record_alarm),
    ("closure-add", "Plan a lane closure (manager).", add_closure),
    ("closures", "List lane closures (manager).", list_closures),
    ("closure-cancel", "Cancel a lane closure (manager).", cancel_closure),
    ("reset", "Record a counter reset (manager).", reset),
    ("reconcile", "Reconcile counts (manager).", reconcile),
    ("summary", "Turnstile summary (manager).", summary),
)
