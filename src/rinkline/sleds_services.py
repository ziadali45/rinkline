"""Service layer for sleds: transactional domain logic.

Constants, pure rules, validators, and specs live in
``sleds_domain``; this module keeps the functions that read
and write through the store, and ``sleds`` re-exports them
beside the CLI registry for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.sleds_domain import (
    INSPECTION_DAYS,
    _sled,
)
from rinkline.store import Record, Store


def fit_sled(
    store: Store,
    sled_id: int,
    athlete_name: str,
    hip_width_mm: int,
    fitted_at: str,
    fitted_by: str,
) -> Record:
    """Fit and issue a sled; prior fitting is superseded."""
    parse_ts(fitted_at, "fitted_at")
    with store.transaction():
        for row in store.list("sled_fittings", where={"sled_id": sled_id, "status": "fitted"}):
            store.transition("sled_fittings", int(row["id"]), "superseded")
        fitting = store.create(
            "sled_fittings",
            {
                "sled_id": sled_id,
                "athlete_name": athlete_name,
                "hip_width_mm": hip_width_mm,
                "fitted_at": fitted_at,
                "fitted_by": fitted_by,
            },
        )
        store.transition("para_sleds", sled_id, "issued")
    return fitting


def inspect_sled(
    store: Store,
    sled_id: int,
    inspected_at: str,
    inspector_name: str,
    result: str,
    notes: str = "",
) -> Record:
    """Inspect a frame; cracked retires, repair_needed repairs."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        row = store.create(
            "sled_inspections",
            {
                "sled_id": sled_id,
                "inspected_at": inspected_at,
                "inspector_name": inspector_name,
                "result": result,
                "notes": notes,
            },
        )
        sled = _sled(store, sled_id)
        if result == "cracked" and sled["status"] != "retired":
            if sled["status"] == "issued":
                store.transition("para_sleds", sled_id, "repair")
            store.transition("para_sleds", sled_id, "retired")
        elif result == "repair_needed" and sled["status"] in ("available", "issued"):
            store.transition("para_sleds", sled_id, "repair")
    row["sled_status"] = _sled(store, sled_id)["status"]
    return row


def sled_position(store: Store, sled_id: int, at: datetime) -> Record:
    """Fitting, inspection freshness, and state for one sled."""
    sled = _sled(store, sled_id)
    inspections = [
        row
        for row in store.list("sled_inspections", where={"sled_id": sled_id}, order="inspected_at")
        if row["status"] == "recorded"
    ]
    last = inspections[-1] if inspections else None
    due = None
    if last is not None:
        due = format_ts(parse_ts(str(last["inspected_at"])) + timedelta(days=INSPECTION_DAYS))
    fittings = store.list("sled_fittings", where={"sled_id": sled_id, "status": "fitted"})
    return {
        "sled_id": sled_id,
        "code": sled["code"],
        "status": sled["status"],
        "bucket_width_mm": sled["bucket_width_mm"],
        "blade_spacing_mm": sled["blade_spacing_mm"],
        "fitted_athlete": fittings[-1]["athlete_name"] if fittings else None,
        "last_inspection_result": last["result"] if last else None,
        "inspection_due_at": due,
        "inspection_overdue": last is None or at > parse_ts(str(due)),
    }


def sleds_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fittings and inspections over a window (manager)."""
    fittings = store.between("sled_fittings", "fitted_at", start, end)
    inspections = store.between(
        "sled_inspections",
        "inspected_at",
        start,
        end,
        where={"status": "recorded"},
    )
    sleds = store.list("para_sleds")
    return {
        "sleds": len(sleds),
        "available": commands.count_where(sleds, "status", "available"),
        "issued": commands.count_where(sleds, "status", "issued"),
        "fittings": len(fittings),
        "inspections": len(inspections),
        "cracked_frames": commands.count_where(inspections, "result", "cracked"),
    }
