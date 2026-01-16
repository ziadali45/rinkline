"""Pest control domain: activity thresholds and visit specs.

Pests, areas, treatment threshold, bait refill rule, station/
visit/reading validators, and specs, split from recording visits.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

PESTS = ("rat", "mouse", "cockroach", "fly", "wasp", "pigeon", "ant", "other")
AREAS = ("kitchen", "cafe", "plant_room", "car_park", "roof", "stores", "other")
CHECK_INTERVAL_DAYS = {"kitchen": 28, "cafe": 28}
DEFAULT_INTERVAL_DAYS = 56
TREATMENT_THRESHOLD_BPS = 1_000
PROOFING_REMEDY_DAYS = 30
BAIT_REFILL_PCT = 25


def activity_bps(stations_with_take: int, stations_checked: int) -> int:
    """Activity score in basis points from take over checked."""
    if stations_checked < 1:
        raise ValidationError("a visit must check at least one station")
    if stations_with_take > stations_checked:
        raise ValidationError("take cannot pass stations checked")
    return stations_with_take * 10_000 // stations_checked


def check_due(last_checked_at: str, area: str) -> str:
    """Next check due from the area interval, explicit date."""
    days = CHECK_INTERVAL_DAYS.get(area, DEFAULT_INTERVAL_DAYS)
    return format_ts(parse_ts(last_checked_at, "last_checked_at") + timedelta(days=days))


def bait_needs_refill(bait_remaining_pct: int) -> bool:
    """True when bait is at or under the refill percent."""
    if not 0 <= bait_remaining_pct <= 100:
        raise ValidationError("bait_remaining_pct must be 0-100")
    return bait_remaining_pct <= BAIT_REFILL_PCT


def _validate_station(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("station code must not be blank")


def _validate_visit(_store: Store, values: Record) -> None:
    expected = activity_bps(int(values["stations_with_take"]), int(values["stations_checked"]))
    if int(values["activity_bps"]) != expected:
        raise ValidationError(f"activity_bps must be the computed {expected}")


def _validate_reading(store: Store, values: Record) -> None:
    station = store.get("pest_stations", int(values["station_id"]))
    if station["status"] == "removed" and "id" not in values:
        raise ConflictError(f"station {station['code']} is removed")
    siblings = store.list(
        "pest_station_readings",
        where={"visit_id": values["visit_id"], "station_id": values["station_id"]},
    )
    if any(row["id"] != values.get("id") for row in siblings):
        raise ConflictError("station already read on this visit")


STATION_SPEC = spec(
    "pest_stations",
    code=text(max_length=20),
    area=text(choices=AREAS),
    location=text(max_length=80),
    target_pest=text(choices=PESTS),
    last_checked_at=stamp(required=False),
    status=status("active", ("active", "removed")),
    unique=("code",),
    transitions={"active": ("removed",)},
    validate=_validate_station,
)
VISIT_SPEC = spec(
    "pest_visits",
    visited_at=stamp(),
    technician=text(max_length=60),
    stations_checked=count(minimum=1, maximum=10_000),
    stations_with_take=count(maximum=10_000, default=0),
    take_grams=count(maximum=1_000_000, default=0),
    activity_bps=count(maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_visit,
)
READING_SPEC = spec(
    "pest_station_readings",
    station_id=ref(),
    visit_id=ref(),
    read_at=stamp(),
    take_grams=count(maximum=100_000, default=0),
    bait_remaining_pct=count(maximum=100, default=100),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)
TREATMENT_SPEC = spec(
    "pest_treatments",
    visit_id=ref(),
    treated_at=stamp(),
    method=text(max_length=60),
    justification=text(max_length=200, required=False, default=""),
    cost_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)
PROOFING_SPEC = spec(
    "pest_proofing",
    area=text(choices=AREAS),
    defect=text(max_length=200),
    found_at=stamp(),
    deadline_at=stamp(),
    fix=text(max_length=200, required=False, default=""),
    status=status("open", ("open", "closed")),
    transitions={"open": ("closed",)},
)
SPECS = {
    s.table: s for s in (STATION_SPEC, VISIT_SPEC, READING_SPEC, TREATMENT_SPEC, PROOFING_SPEC)
}
