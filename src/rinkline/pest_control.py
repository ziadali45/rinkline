"""Pest control: bait stations, activity scores, and treatments.

Rules unique to this slice:
- Every bait station is numbered and mapped; a visit records
  take in grams per station, and the activity score for a visit
  is computed from stations with take over stations checked, in
  basis points, so trends are numbers not adjectives. A stored
  score that disagrees with its counts is refused.
- Per-station readings sit under a visit: take in exact grams
  and bait remaining in exact percent per station, so the one
  hot station in a quiet visit is visible instead of averaged
  away. A reading restarts that station's check clock in the
  same transaction, and a station reading cannot be recorded
  twice for the same visit.
- A station not checked within its interval is overdue against
  an explicit date; food areas carry the shorter interval, and
  a station never checked is overdue with no date invented.
- Treatment follows evidence: a chemical treatment can only be
  recorded against a visit whose activity score passes the
  threshold, or with a manager's recorded justification, so
  routine spraying without activity is refused.
- Proofing defects (gaps, broken mesh) open with a remedy clock
  and close only with the fix recorded; open defects past their
  deadline are counted in the summary against the window end.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Station locations near food are manager-only. Visits and
  station readings need an operator; stations, readings
  register, treatments, and summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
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
    visits = store.list_between(
        "pest_visits",
        "visited_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    readings = store.list_between(
        "pest_station_readings",
        "read_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    treatments = store.list_between(
        "pest_treatments",
        "treated_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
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


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    pests=PESTS,
    areas=AREAS,
    treatment_threshold_bps=TREATMENT_THRESHOLD_BPS,
    bait_refill_pct=BAIT_REFILL_PCT,
)
add_station = commands.creator("pest_stations", ("code", "area", "location", "target_pest"))
list_stations = commands.lister("pest_stations", order="code", filters=("area", "status"))
list_readings = commands.lister(
    "pest_station_readings", order="read_at", filters=("status",), int_filters=("station_id",)
)


@commands.options(
    "visited_at",
    "technician",
    "stations_checked",
    "stations_with_take",
    "take_grams",
    "station_codes",
)
def visit(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a visit; checked stations get their clock restarted."""
    commands.require_date(args, "visited_at")
    codes = tuple(
        code.strip() for code in commands.optional(args, "station_codes").split(",") if code.strip()
    )
    return record_visit(
        ctx.store,
        args["visited_at"],
        commands.require(args, "technician"),
        commands.require_int(args, "stations_checked"),
        commands.optional_int(args, "stations_with_take", 0),
        commands.optional_int(args, "take_grams", 0),
        codes,
    )


@commands.options("station_id", "visit_id", "read_at", "take_grams", "bait_remaining_pct")
def station_reading(ctx: commands.Context, args: commands.Args) -> Record:
    """Read one bait station: take grams and bait remaining."""
    commands.require_date(args, "read_at")
    return record_station_reading(
        ctx.store,
        commands.require_int(args, "station_id"),
        commands.require_int(args, "visit_id"),
        args["read_at"],
        commands.optional_int(args, "take_grams", 0),
        commands.optional_int(args, "bait_remaining_pct", 100),
    )


@commands.options("visit_id", "treated_at", "method", "justification", "cost_cents")
def treat(ctx: commands.Context, args: commands.Args) -> Record:
    """Treat only on evidence or a recorded justification."""
    commands.require_date(args, "treated_at")
    return record_treatment(
        ctx.store,
        commands.require_int(args, "visit_id"),
        args["treated_at"],
        commands.require(args, "method"),
        commands.optional(args, "justification"),
        commands.optional_int(args, "cost_cents", 0),
    )


@commands.options("area", "defect", "found_at")
def proofing(ctx: commands.Context, args: commands.Args) -> Record:
    """Open a proofing defect with its remedy deadline computed."""
    commands.require_date(args, "found_at")
    return open_proofing(
        ctx.store,
        commands.require(args, "area"),
        commands.require(args, "defect"),
        args["found_at"],
    )


@commands.options("id", "fix", "at")
def close_proofing(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a proofing defect with the fix recorded (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition(
        "pest_proofing",
        commands.require_int(args, "id"),
        "closed",
        {"fix": commands.require(args, "fix")},
    )


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Stations past their check interval at an explicit date."""
    return overdue_stations(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Activity trend and treatment cost over a window (manager)."""
    start, end = commands.date_window(args)
    return pest_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "pests",
    ("catalogue", "Pests, areas, threshold.", catalogue),
    ("station-add", "Add a station (manager).", add_station),
    ("stations", "Station map (manager).", list_stations),
    ("visit", "Record a technician visit.", visit),
    ("station-reading", "Read one bait station.", station_reading),
    ("readings", "Station readings (manager).", list_readings),
    ("treat", "Record a treatment (manager).", treat),
    ("proofing", "Open a proofing defect.", proofing),
    ("close-proofing", "Close proofing (manager).", close_proofing),
    ("overdue", "Stations past check interval.", overdue),
    ("summary", "Pest summary (manager).", summary),
)
