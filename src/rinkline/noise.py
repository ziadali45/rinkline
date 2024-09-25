"""Noise: licence limits at the boundary, complaints, and plant.

Rules unique to this slice:
- The premises licence sets boundary limits by period: day,
  evening, and night each carry their own decibel ceiling in
  tenths. A reading is judged against the period its explicit
  timestamp falls in, computed here once.
- A breach is not an opinion: a reading over its period limit is
  recorded as a breach in the same transaction, and three
  breaches in a rolling window the operator names escalate to a
  licence review flag in the summary.
- Complaints link to the nearest reading only when one exists
  within the hour; an unlinked complaint still counts, because
  residents do not carry sound meters.
- Plant sources (compressors, dehumidifiers, car park) carry
  their own rated levels, and a source measured over its rating
  by more than the tolerance is flagged for maintenance.
- Limits are viewer-safe. Readings and complaints need an
  operator; sources, complaint closure, and summary need manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

PERIOD_LIMITS_TENTHS_DB = {"day": 550, "evening": 500, "night": 450}
SOURCES = ("compressor", "dehumidifier", "car_park", "music", "crowd", "plant_other")
RATING_TOLERANCE_TENTHS = 30
ESCALATION_BREACHES = 3


def period_for(recorded_at: str) -> str:
    """Licence period for an explicit timestamp, by UTC hour."""
    hour = parse_ts(recorded_at, "recorded_at").hour
    if 7 <= hour < 19:
        return "day"
    if 19 <= hour < 23:
        return "evening"
    return "night"


def is_breach(recorded_at: str, level_tenths_db: int) -> bool:
    """True when a level passes its period licence limit."""
    return level_tenths_db > PERIOD_LIMITS_TENTHS_DB[period_for(recorded_at)]


def _validate_reading(_store: Store, values: Record) -> None:
    if not 200 <= int(values["level_tenths_db"]) <= 1400:
        raise ValidationError("level_tenths_db must be 200-1400")


def _validate_complaint(_store: Store, values: Record) -> None:
    if not str(values["description"]).strip():
        raise ValidationError("complaint needs a description")


SOURCE_SPEC = Spec(
    table="noise_sources",
    fields=(
        text("name", max_length=60),
        text("source", choices=SOURCES),
        count("rated_tenths_db", minimum=200, maximum=1400),
        text("location", max_length=60),
        status("active", ("active", "muted", "removed")),
    ),
    unique=("name",),
    transitions={"active": ("muted", "removed"), "muted": ("active", "removed")},
)

READING_SPEC = Spec(
    table="noise_readings",
    fields=(
        stamp("recorded_at"),
        text("boundary_point", max_length=60),
        count("level_tenths_db", minimum=200, maximum=1400),
        text("period", choices=tuple(PERIOD_LIMITS_TENTHS_DB)),
        text("verdict", choices=("within", "breach")),
        ref("source_id", required=False),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

COMPLAINT_SPEC = Spec(
    table="noise_complaints",
    fields=(
        stamp("received_at"),
        text("area", max_length=60),
        text("description", max_length=200),
        ref("reading_id", required=False),
        text("outcome", max_length=200, required=False, default=""),
        status("open", ("open", "investigating", "closed")),
    ),
    transitions={"open": ("investigating", "closed"), "investigating": ("closed",)},
    validate=_validate_complaint,
)

SPECS = {s.table: s for s in (SOURCE_SPEC, READING_SPEC, COMPLAINT_SPEC)}

catalogue = commands.catalogue_of(
    period_limits_tenths_db=dict(PERIOD_LIMITS_TENTHS_DB),
    sources=SOURCES,
    escalation_breaches=ESCALATION_BREACHES,
)
add_source = commands.creator("noise_sources", ("name", "source", "rated_tenths_db", "location"))
list_sources = commands.lister("noise_sources", order="name", filters=("status",))


@commands.options("recorded_at", "boundary_point", "level_tenths_db", "source_id")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a boundary reading; period and verdict computed."""
    commands.require_date(args, "recorded_at")
    level = commands.require_int(args, "level_tenths_db")
    period = period_for(args["recorded_at"])
    breach = is_breach(args["recorded_at"], level)
    over_rating = False
    values: Record = {
        "recorded_at": args["recorded_at"],
        "boundary_point": commands.require(args, "boundary_point"),
        "level_tenths_db": level,
        "period": period,
        "verdict": "breach" if breach else "within",
    }
    if args.get("source_id"):
        source = ctx.store.get("noise_sources", commands.require_int(args, "source_id"))
        values["source_id"] = source["id"]
        over_rating = level > int(source["rated_tenths_db"]) + RATING_TOLERANCE_TENTHS
    entry = ctx.store.create("noise_readings", values)
    entry["limit_tenths_db"] = PERIOD_LIMITS_TENTHS_DB[period]
    if args.get("source_id"):
        entry["over_rating"] = over_rating
    return entry


@commands.options("received_at", "area", "description")
def complain(ctx: commands.Context, args: commands.Args) -> Record:
    """Log a complaint, linking a reading within the hour if any."""
    received = commands.require_date(args, "received_at")
    linked: int | None = None
    for reading in ctx.store.list("noise_readings", order="recorded_at"):
        delta = abs((parse_ts(str(reading["recorded_at"])) - received).total_seconds())
        if delta <= 3600:
            linked = int(reading["id"])
    values: Record = {
        "received_at": args["received_at"],
        "area": commands.require(args, "area"),
        "description": commands.require(args, "description"),
    }
    if linked is not None:
        values["reading_id"] = linked
    entry = ctx.store.create("noise_complaints", values)
    entry["linked_reading"] = linked is not None
    return entry


@commands.options("id", "outcome", "at")
def close_complaint(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a complaint with its outcome (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition(
        "noise_complaints",
        commands.require_int(args, "id"),
        "closed",
        {"outcome": commands.require(args, "outcome")},
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Breaches, complaints, and licence escalation (manager)."""
    readings = commands.window_rows(
        ctx.store, "noise_readings", "recorded_at", args, status="recorded"
    )
    complaints = commands.window_rows(ctx.store, "noise_complaints", "received_at", args)
    breaches = commands.count_where(readings, "verdict", "breach")
    return {
        "readings": len(readings),
        "breaches": breaches,
        "licence_review": breaches >= ESCALATION_BREACHES,
        "loudest_tenths_db": max((int(r["level_tenths_db"]) for r in readings), default=0),
        "complaints": len(complaints),
        "open_complaints": commands.count_where(complaints, "status", "open"),
        "by_period": {
            name: commands.count_where(readings, "period", name) for name in PERIOD_LIMITS_TENTHS_DB
        },
        "breaches_by_period": {
            name: sum(1 for r in readings if r["period"] == name and r["verdict"] == "breach")
            for name in PERIOD_LIMITS_TENTHS_DB
        },
    }


COMMANDS = (
    commands.cmd("noise catalogue", "Licence limits by period.", catalogue),
    commands.cmd("noise sources", "Noise sources.", list_sources),
    commands.cmd("noise source-add", "Add a source (manager).", add_source),
    commands.cmd("noise record", "Record a boundary reading.", record),
    commands.cmd("noise complain", "Log a complaint.", complain),
    commands.cmd("noise close", "Close a complaint (manager).", close_complaint),
    commands.cmd("noise summary", "Noise summary (manager).", summary),
)
