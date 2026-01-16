"""Service layer for pest_control: transactional logic over ``pest_control_domain``.

Split from ``pest_control`` so the declarative and transactional
half reads separately from the CLI wiring; ``pest_control``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.pest_control_domain import AREAS as AREAS
from rinkline.pest_control_domain import BAIT_REFILL_PCT as BAIT_REFILL_PCT
from rinkline.pest_control_domain import CHECK_INTERVAL_DAYS as CHECK_INTERVAL_DAYS
from rinkline.pest_control_domain import DEFAULT_INTERVAL_DAYS as DEFAULT_INTERVAL_DAYS
from rinkline.pest_control_domain import PESTS as PESTS
from rinkline.pest_control_domain import PROOFING_REMEDY_DAYS as PROOFING_REMEDY_DAYS
from rinkline.pest_control_domain import PROOFING_SPEC as PROOFING_SPEC
from rinkline.pest_control_domain import READING_SPEC as READING_SPEC
from rinkline.pest_control_domain import SPECS as SPECS
from rinkline.pest_control_domain import STATION_SPEC as STATION_SPEC
from rinkline.pest_control_domain import TREATMENT_SPEC as TREATMENT_SPEC
from rinkline.pest_control_domain import TREATMENT_THRESHOLD_BPS as TREATMENT_THRESHOLD_BPS
from rinkline.pest_control_domain import VISIT_SPEC as VISIT_SPEC
from rinkline.pest_control_domain import _validate_reading as _validate_reading
from rinkline.pest_control_domain import _validate_station as _validate_station
from rinkline.pest_control_domain import _validate_visit as _validate_visit
from rinkline.pest_control_domain import activity_bps as activity_bps
from rinkline.pest_control_domain import bait_needs_refill as bait_needs_refill
from rinkline.pest_control_domain import check_due as check_due
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def record_visit(
    store: Store,
    visited_at: str,
    technician: str,
    stations_checked: int,
    stations_with_take: int,
    take_grams: int,
    station_codes: tuple[str, ...] = (),
) -> Record:
    """Record a visit; checked stations get their clock restarted."""
    parse_ts(visited_at, "visited_at")
    score = activity_bps(stations_with_take, stations_checked)
    with store.transaction():
        entry = store.create(
            "pest_visits",
            {
                "visited_at": visited_at,
                "technician": technician,
                "stations_checked": stations_checked,
                "stations_with_take": stations_with_take,
                "take_grams": take_grams,
                "activity_bps": score,
            },
        )
        for code in station_codes:
            station = store.find("pest_stations", code=code)
            if station is None:
                raise ConflictError(f"unknown station {code!r}")
            store.update("pest_stations", int(station["id"]), {"last_checked_at": visited_at})
    entry["treatment_justified"] = score >= TREATMENT_THRESHOLD_BPS
    return entry


def record_station_reading(
    store: Store,
    station_id: int,
    visit_id: int,
    read_at: str,
    take_grams: int,
    bait_remaining_pct: int,
) -> Record:
    """Read one station; its check clock restarts with the reading."""
    parse_ts(read_at, "read_at")
    with store.transaction():
        entry = store.create(
            "pest_station_readings",
            {
                "station_id": station_id,
                "visit_id": visit_id,
                "read_at": read_at,
                "take_grams": take_grams,
                "bait_remaining_pct": bait_remaining_pct,
            },
        )
        store.update("pest_stations", station_id, {"last_checked_at": read_at})
    entry["needs_refill"] = bait_needs_refill(bait_remaining_pct)
    entry["has_take"] = take_grams > 0
    return entry


def record_treatment(
    store: Store,
    visit_id: int,
    treated_at: str,
    method: str,
    justification: str,
    cost_cents: int,
) -> Record:
    """Treat only on evidence or a recorded justification."""
    visit_row = store.get("pest_visits", visit_id)
    parse_ts(treated_at, "treated_at")
    if int(visit_row["activity_bps"]) < TREATMENT_THRESHOLD_BPS and not justification:
        raise ConflictError("activity is under the treatment threshold; justification required")
    return store.create(
        "pest_treatments",
        {
            "visit_id": visit_row["id"],
            "treated_at": treated_at,
            "method": method,
            "justification": justification,
            "cost_cents": cost_cents,
        },
    )


def open_proofing(store: Store, area: str, defect: str, found_at: str) -> Record:
    """Open a proofing defect with its remedy deadline computed."""
    found = parse_ts(found_at, "found_at")
    return store.create(
        "pest_proofing",
        {
            "area": area,
            "defect": defect,
            "found_at": found_at,
            "deadline_at": format_ts(found + timedelta(days=PROOFING_REMEDY_DAYS)),
        },
    )


def overdue_stations(store: Store, at: datetime) -> list[Record]:
    """Stations past their check interval at an explicit date."""
    rows: list[Record] = []
    for station in store.list("pest_stations", where={"status": "active"}, order="code"):
        last = station.get("last_checked_at")
        if last is None:
            rows.append(
                {
                    "code": station["code"],
                    "area": station["area"],
                    "last_checked_at": None,
                    "days_overdue": None,
                }
            )
            continue
        due = check_due(str(last), str(station["area"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": station["code"],
                    "area": station["area"],
                    "last_checked_at": last,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def pest_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Activity trend, station readings, and treatment cost."""
    visits = store.between("pest_visits", "visited_at", start, end, where={"status": "recorded"})
    readings = store.between(
        "pest_station_readings", "read_at", start, end, where={"status": "recorded"}
    )
    treatments = store.between(
        "pest_treatments", "treated_at", start, end, where={"status": "recorded"}
    )
    proofing_rows = store.list("pest_proofing")
    stations = store.list("pest_stations")
    return {
        "visits": len(visits),
        "latest_activity_bps": int(visits[-1]["activity_bps"]) if visits else 0,
        "peak_activity_bps": max((int(v["activity_bps"]) for v in visits), default=0),
        "station_readings": len(readings),
        "stations_with_take": sum(1 for r in readings if int(r["take_grams"]) > 0),
        "take_grams": commands.total_cents(readings, "take_grams"),
        "stations_needing_refill": sum(
            1 for r in readings if bait_needs_refill(int(r["bait_remaining_pct"]))
        ),
        "treatments": len(treatments),
        "treatment_cost_cents": commands.total_cents(treatments, "cost_cents"),
        "open_proofing": commands.count_where(proofing_rows, "status", "open"),
        "proofing_overdue": sum(
            1
            for row in proofing_rows
            if row["status"] == "open" and parse_ts(str(row["deadline_at"])) < end
        ),
        "stations_by_area": commands.counts_by(
            [s for s in stations if s["status"] == "active"], "area", AREAS
        ),
        "stations_active": commands.count_where(stations, "status", "active"),
    }
