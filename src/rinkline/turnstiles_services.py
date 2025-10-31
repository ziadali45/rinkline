"""Service layer for turnstiles: transactional logic.

Constants, pure rules, validators, and specs live in
``turnstiles_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.store import Record, Store
from rinkline.turnstiles_domain import (
    ALARM_FLAG_COUNT,
    ALARM_KINDS,
    VARIANCE_TOLERANCE_PCT,
    occupancy,
    throughput_per_hour,
    variance_pct,
)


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
