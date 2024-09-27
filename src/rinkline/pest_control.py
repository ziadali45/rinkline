"""Pest control: bait stations, activity scores, and treatments.

Rules unique to this slice:
- Every bait station is numbered and mapped; a visit records
  take in grams per station, and the activity score for a visit
  is computed from stations with take over stations checked, in
  basis points, so trends are numbers not adjectives.
- A station not checked within its interval is overdue against
  an explicit date; food areas carry the shorter interval.
- Treatment follows evidence: a chemical treatment can only be
  recorded against a visit whose activity score passes the
  threshold, or with a manager's recorded justification, so
  routine spraying without activity is refused.
- Proofing defects (gaps, broken mesh) open with a remedy clock
  and close only with the fix recorded.
- Station locations near food are manager-only. Visits need an
  operator; stations, treatments, and summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

PESTS = ("rat", "mouse", "cockroach", "fly", "wasp", "pigeon", "ant", "other")
AREAS = ("kitchen", "cafe", "plant_room", "car_park", "roof", "stores", "other")
CHECK_INTERVAL_DAYS = {"kitchen": 28, "cafe": 28}
DEFAULT_INTERVAL_DAYS = 56
TREATMENT_THRESHOLD_BPS = 1_000
PROOFING_REMEDY_DAYS = 30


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


def _validate_station(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("station code must not be blank")


def _validate_visit(store: Store, values: Record) -> None:
    expected = activity_bps(int(values["stations_with_take"]), int(values["stations_checked"]))
    if int(values["activity_bps"]) != expected:
        raise ValidationError(f"activity_bps must be the computed {expected}")


STATION_SPEC = Spec(
    table="pest_stations",
    fields=(
        text("code", max_length=20),
        text("area", choices=AREAS),
        text("location", max_length=80),
        text("target_pest", choices=PESTS),
        stamp("last_checked_at", required=False),
        status("active", ("active", "removed")),
    ),
    unique=("code",),
    transitions={"active": ("removed",)},
    validate=_validate_station,
)

VISIT_SPEC = Spec(
    table="pest_visits",
    fields=(
        stamp("visited_at"),
        text("technician", max_length=60),
        count("stations_checked", minimum=1, maximum=10_000),
        count("stations_with_take", maximum=10_000, default=0),
        count("take_grams", maximum=1_000_000, default=0),
        count("activity_bps", maximum=10_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_visit,
)

TREATMENT_SPEC = Spec(
    table="pest_treatments",
    fields=(
        ref("visit_id"),
        stamp("treated_at"),
        text("method", max_length=60),
        text("justification", max_length=200, required=False, default=""),
        money("cost_cents", default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

PROOFING_SPEC = Spec(
    table="pest_proofing",
    fields=(
        text("area", choices=AREAS),
        text("defect", max_length=200),
        stamp("found_at"),
        stamp("deadline_at"),
        text("fix", max_length=200, required=False, default=""),
        status("open", ("open", "closed")),
    ),
    transitions={"open": ("closed",)},
)

SPECS = {s.table: s for s in (STATION_SPEC, VISIT_SPEC, TREATMENT_SPEC, PROOFING_SPEC)}

catalogue = commands.catalogue_of(
    pests=PESTS,
    areas=AREAS,
    treatment_threshold_bps=TREATMENT_THRESHOLD_BPS,
)
add_station = commands.creator("pest_stations", ("code", "area", "location", "target_pest"))
list_stations = commands.lister("pest_stations", order="code", filters=("area", "status"))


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
    checked = commands.require_int(args, "stations_checked")
    with_take = commands.optional_int(args, "stations_with_take", 0)
    score = activity_bps(with_take, checked)
    codes = [
        code.strip() for code in commands.optional(args, "station_codes").split(",") if code.strip()
    ]
    with ctx.store.transaction():
        entry = ctx.store.create(
            "pest_visits",
            {
                "visited_at": args["visited_at"],
                "technician": commands.require(args, "technician"),
                "stations_checked": checked,
                "stations_with_take": with_take,
                "take_grams": commands.optional_int(args, "take_grams", 0),
                "activity_bps": score,
            },
        )
        for code in codes:
            station = ctx.store.find("pest_stations", code=code)
            if station is None:
                raise ConflictError(f"unknown station {code!r}")
            ctx.store.update(
                "pest_stations", int(station["id"]), {"last_checked_at": args["visited_at"]}
            )
    entry["treatment_justified"] = score >= TREATMENT_THRESHOLD_BPS
    return entry


@commands.options("visit_id", "treated_at", "method", "justification", "cost_cents")
def treat(ctx: commands.Context, args: commands.Args) -> Record:
    """Treat only on evidence or a recorded justification."""
    row = ctx.store.get("pest_visits", commands.require_int(args, "visit_id"))
    commands.require_date(args, "treated_at")
    justification = commands.optional(args, "justification")
    if int(row["activity_bps"]) < TREATMENT_THRESHOLD_BPS and not justification:
        raise ConflictError("activity is under the treatment threshold; justification required")
    return ctx.store.create(
        "pest_treatments",
        {
            "visit_id": row["id"],
            "treated_at": args["treated_at"],
            "method": commands.require(args, "method"),
            "justification": justification,
            "cost_cents": commands.optional_int(args, "cost_cents", 0),
        },
    )


@commands.options("area", "defect", "found_at")
def proofing(ctx: commands.Context, args: commands.Args) -> Record:
    """Open a proofing defect with its remedy deadline computed."""
    commands.require_date(args, "found_at")
    deadline = format_ts(
        parse_ts(args["found_at"], "found_at") + timedelta(days=PROOFING_REMEDY_DAYS)
    )
    return ctx.store.create(
        "pest_proofing",
        {
            "area": commands.require(args, "area"),
            "defect": commands.require(args, "defect"),
            "found_at": args["found_at"],
            "deadline_at": deadline,
        },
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
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for station in ctx.store.list("pest_stations", where={"status": "active"}):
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
        elif parse_ts(check_due(str(last), str(station["area"]))) < at:
            due = check_due(str(last), str(station["area"]))
            rows.append(
                {
                    "code": station["code"],
                    "area": station["area"],
                    "last_checked_at": last,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Activity trend and treatment cost over a window (manager)."""
    visits = commands.window_rows(ctx.store, "pest_visits", "visited_at", args, status="recorded")
    treatments = commands.window_rows(
        ctx.store, "pest_treatments", "treated_at", args, status="recorded"
    )
    proofing_rows = ctx.store.list("pest_proofing")
    return {
        "visits": len(visits),
        "latest_activity_bps": int(visits[-1]["activity_bps"]) if visits else 0,
        "peak_activity_bps": max((int(v["activity_bps"]) for v in visits), default=0),
        "treatments": len(treatments),
        "treatment_cost_cents": commands.total_cents(treatments, "cost_cents"),
        "open_proofing": commands.count_where(proofing_rows, "status", "open"),
        "stations_active": ctx.store.count("pest_stations", where={"status": "active"}),
    }


COMMANDS = (
    commands.cmd("pests catalogue", "Pests, areas, threshold.", catalogue),
    commands.cmd("pests station-add", "Add a station (manager).", add_station),
    commands.cmd("pests stations", "Station map (manager).", list_stations),
    commands.cmd("pests visit", "Record a technician visit.", visit),
    commands.cmd("pests treat", "Record a treatment (manager).", treat),
    commands.cmd("pests proofing", "Open a proofing defect.", proofing),
    commands.cmd("pests close-proofing", "Close proofing (manager).", close_proofing),
    commands.cmd("pests overdue", "Stations past check interval.", overdue),
    commands.cmd("pests summary", "Pest summary (manager).", summary),
)
