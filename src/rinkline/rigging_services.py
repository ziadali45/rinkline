"""Service layer for rigging: transactional domain logic.

Constants, pure rules, validators, and specs live in
``rigging_domain``; this module keeps the functions that read
and write through the store, and ``rigging`` re-exports them
beside the CLI registry for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.rigging_domain import (
    EQUIPMENT,
    INSPECTION_DAYS,
    _point,
    current_load_tenths_kg,
    utilisation_bps,
    working_limit_tenths_kg,
)
from rinkline.store import Record, Store


def inspect_point(
    store: Store,
    point_id: int,
    inspected_at: str,
    inspector_name: str,
    result: str,
    defect: str = "",
    shock_load: bool = False,
) -> Record:
    """Inspect a point; failure removes it, pass re-dates it."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        row = store.create(
            "rigging_inspections",
            {
                "point_id": point_id,
                "inspected_at": inspected_at,
                "inspector_name": inspector_name,
                "result": result,
                "defect": defect,
                "shock_load": 1 if shock_load else 0,
            },
        )
        point = _point(store, point_id)
        if result == "fail" and point["status"] == "in_service":
            store.transition("rigging_points", point_id, "out_of_service")
        elif result == "pass":
            store.update("rigging_points", point_id, {"inspected_at": inspected_at})
            if point["status"] == "out_of_service":
                store.transition("rigging_points", point_id, "in_service")
    row["point_status"] = _point(store, point_id)["status"]
    return row


def strike_load(store: Store, load_id: int, struck_at: str) -> Record:
    """Strike (remove) a hung load, freeing point capacity."""
    moment = parse_ts(struck_at, "struck_at")
    load = store.get("rigging_loads", load_id)
    if moment < parse_ts(str(load["hung_at"])):
        raise ValidationError("struck_at cannot precede hung_at")
    updated = store.transition("rigging_loads", load_id, "struck", {"struck_at": struck_at})
    updated["point_load_tenths_kg"] = current_load_tenths_kg(store, int(load["point_id"]))
    return updated


def point_position(store: Store, point_id: int, at: datetime) -> Record:
    """Load, limit, and inspection state for one point."""
    point = _point(store, point_id)
    load = current_load_tenths_kg(store, point_id)
    limit = working_limit_tenths_kg(int(point["rated_kg"]))
    due = parse_ts(str(point["inspected_at"])) + timedelta(days=INSPECTION_DAYS)
    return {
        "point_id": point_id,
        "code": point["code"],
        "status": point["status"],
        "rated_kg": point["rated_kg"],
        "working_limit_tenths_kg": limit,
        "current_load_tenths_kg": load,
        "headroom_tenths_kg": limit - load,
        "utilisation_bps": utilisation_bps(int(point["rated_kg"]), load),
        "inspection_due_at": format_ts(due),
        "inspection_overdue": at > due,
    }


def rigging_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loads hung and inspections over a window (manager)."""
    loads = store.between("rigging_loads", "hung_at", start, end)
    inspections = store.between(
        "rigging_inspections",
        "inspected_at",
        start,
        end,
        where={"status": "recorded"},
    )
    points = store.list("rigging_points")
    return {
        "points": len(points),
        "out_of_service": commands.count_where(points, "status", "out_of_service"),
        "loads_hung": len(loads),
        "by_equipment": commands.counts_by(loads, "equipment", EQUIPMENT),
        "inspections": len(inspections),
        "inspection_failures": commands.count_where(inspections, "result", "fail"),
    }
