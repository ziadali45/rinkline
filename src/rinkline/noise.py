"""Noise: licence limits at the boundary, complaints, and plant.

Rules unique to this slice:
- The premises licence sets boundary limits by period: day,
  evening, and night each carry their own decibel ceiling in
  tenths. A reading is judged against the period its explicit
  timestamp falls in, computed here once, never by the operator
  choosing a friendlier period after the fact.
- A breach is not an opinion: a reading over its period limit is
  recorded as a breach in the same transaction, and three
  breaches in a window the operator names escalate to a licence
  review flag in the summary. The flag is computed from stored
  verdicts, so voiding a reading is the only way to clear it.
- Complaints link to the nearest reading only when one exists
  within the hour; an unlinked complaint still counts, because
  residents do not carry sound meters. The search is a bound
  SQL window around the complaint time, not a table scan.
- Complaints carry a response deadline in exact days from the
  received date by period severity: a night complaint is due a
  response sooner than a day one, and the overdue list is
  driven by an explicit ``--at`` date.
- Plant sources (compressors, dehumidifiers, car park) carry
  their own rated levels, and a source measured over its rating
  by more than the tolerance is flagged for maintenance.
- Mitigation actions are the follow-through: each names a
  source, an exact cost in cents, and a due date. An action
  completed after its due date is recorded late, not quietly
  re-dated, and open overdue actions surface in the summary.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate. Database validation runs
  inside the store transaction that writes the row.
- Limits are viewer-safe. Readings and complaints need an
  operator; sources, complaint closure, mitigations, and the
  summary need a manager, because complaint text and mitigation
  spend are not public information.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

PERIOD_LIMITS_TENTHS_DB = {"day": 550, "evening": 500, "night": 450}
SOURCES = ("compressor", "dehumidifier", "car_park", "music", "crowd", "plant_other")
RATING_TOLERANCE_TENTHS = 30
ESCALATION_BREACHES = 3
LINK_WINDOW_SECONDS = 3600
RESPONSE_DAYS = {"day": 5, "evening": 3, "night": 1}
MITIGATION_KINDS = ("enclosure", "silencer", "reschedule", "barrier", "maintenance", "other")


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


def excess_tenths_db(recorded_at: str, level_tenths_db: int) -> int:
    """Tenths of a decibel over the period limit; zero when within."""
    return max(0, level_tenths_db - PERIOD_LIMITS_TENTHS_DB[period_for(recorded_at)])


def response_due_at(received_at: str) -> str:
    """Response deadline from the complaint's own period severity."""
    received = parse_ts(received_at, "received_at")
    return format_ts(received + timedelta(days=RESPONSE_DAYS[period_for(received_at)]))


def _validate_reading(_store: Store, values: Record) -> None:
    if not 200 <= int(values["level_tenths_db"]) <= 1400:
        raise ValidationError("level_tenths_db must be 200-1400")
    expected = period_for(str(values["recorded_at"]))
    if values["period"] != expected:
        raise ValidationError(f"period must be {expected} for that timestamp")
    verdict = (
        "breach"
        if is_breach(str(values["recorded_at"]), int(values["level_tenths_db"]))
        else "within"
    )
    if values["verdict"] != verdict:
        raise ValidationError(f"verdict must be {verdict} for that level")


def _validate_complaint(_store: Store, values: Record) -> None:
    if not str(values["description"]).strip():
        raise ValidationError("complaint needs a description")


def _validate_mitigation(store: Store, values: Record) -> None:
    source = store.get("noise_sources", int(values["source_id"]))
    if source["status"] == "removed" and "id" not in values:
        raise ValidationError("cannot plan mitigation for a removed source")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["planned_at"])):
        raise ValidationError("mitigation due_at must be after planned_at")


SOURCE_SPEC = spec(
    "noise_sources",
    name=text(max_length=60),
    source=text(choices=SOURCES),
    rated_tenths_db=count(minimum=200, maximum=1400),
    location=text(max_length=60),
    status=status("active", ("active", "muted", "removed")),
    unique=("name",),
    transitions={"active": ("muted", "removed"), "muted": ("active", "removed")},
)

READING_SPEC = spec(
    "noise_readings",
    recorded_at=stamp(),
    boundary_point=text(max_length=60),
    level_tenths_db=count(minimum=200, maximum=1400),
    period=text(choices=tuple(PERIOD_LIMITS_TENTHS_DB)),
    verdict=text(choices=("within", "breach")),
    source_id=ref(required=False),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

COMPLAINT_SPEC = spec(
    "noise_complaints",
    received_at=stamp(),
    area=text(max_length=60),
    description=text(max_length=200),
    reading_id=ref(required=False),
    outcome=text(max_length=200, required=False, default=""),
    status=status("open", ("open", "investigating", "closed")),
    transitions={"open": ("investigating", "closed"), "investigating": ("closed",)},
    validate=_validate_complaint,
)

MITIGATION_SPEC = spec(
    "noise_mitigations",
    source_id=ref(),
    kind=text(choices=MITIGATION_KINDS),
    planned_at=stamp(),
    due_at=stamp(),
    cost_cents=money(),
    completed_at=stamp(required=False),
    status=status("planned", ("planned", "in_progress", "done", "dropped")),
    transitions={
        "planned": ("in_progress", "done", "dropped"),
        "in_progress": ("done", "dropped"),
    },
    validate=_validate_mitigation,
)

SPECS = {s.table: s for s in (SOURCE_SPEC, READING_SPEC, COMPLAINT_SPEC, MITIGATION_SPEC)}


# -- service layer ---------------------------------------------------
def record_reading(
    store: Store,
    recorded_at: str,
    boundary_point: str,
    level_tenths_db: int,
    source_id: int | None = None,
) -> Record:
    """Record a boundary reading; period, verdict, excess computed."""
    parse_ts(recorded_at, "recorded_at")
    period = period_for(recorded_at)
    values: Record = {
        "recorded_at": recorded_at,
        "boundary_point": boundary_point,
        "level_tenths_db": level_tenths_db,
        "period": period,
        "verdict": "breach" if is_breach(recorded_at, level_tenths_db) else "within",
    }
    over_rating = False
    if source_id is not None:
        source = store.get("noise_sources", source_id)
        values["source_id"] = source["id"]
        over_rating = level_tenths_db > int(source["rated_tenths_db"]) + RATING_TOLERANCE_TENTHS
    entry = store.create("noise_readings", values)
    entry["limit_tenths_db"] = PERIOD_LIMITS_TENTHS_DB[period]
    entry["excess_tenths_db"] = excess_tenths_db(recorded_at, level_tenths_db)
    if source_id is not None:
        entry["over_rating"] = over_rating
    return entry


def log_complaint(store: Store, received_at: str, area: str, description: str) -> Record:
    """Log a complaint, linking the nearest reading within the hour."""
    received = parse_ts(received_at, "received_at")
    nearby = store.list_between(
        "noise_readings",
        "recorded_at",
        format_ts(received - timedelta(seconds=LINK_WINDOW_SECONDS)),
        format_ts(received + timedelta(seconds=LINK_WINDOW_SECONDS + 1)),
        where={"status": "recorded"},
    )
    linked: int | None = None
    nearest: float | None = None
    for reading in nearby:
        delta = abs((parse_ts(str(reading["recorded_at"])) - received).total_seconds())
        if delta <= LINK_WINDOW_SECONDS and (nearest is None or delta < nearest):
            linked, nearest = int(reading["id"]), delta
    values: Record = {"received_at": received_at, "area": area, "description": description}
    if linked is not None:
        values["reading_id"] = linked
    entry = store.create("noise_complaints", values)
    entry["linked_reading"] = linked is not None
    entry["response_due_at"] = response_due_at(received_at)
    return entry


def overdue_complaints(store: Store, at: datetime) -> list[Record]:
    """Open complaints past their response deadline at ``at``."""
    rows: list[Record] = []
    for complaint in store.list("noise_complaints", order="received_at"):
        if complaint["status"] == "closed":
            continue
        due = parse_ts(response_due_at(str(complaint["received_at"])))
        if due < at:
            rows.append(
                {
                    "id": complaint["id"],
                    "area": complaint["area"],
                    "received_at": complaint["received_at"],
                    "response_due_at": format_ts(due),
                    "days_overdue": (at - due).days,
                    "status": complaint["status"],
                }
            )
    return rows


def complete_mitigation(store: Store, mitigation_id: int, completed_at: str) -> Record:
    """Complete an action; lateness is computed, never re-dated."""
    completed = parse_ts(completed_at, "completed_at")
    with store.transaction():
        entry = store.transition(
            "noise_mitigations", mitigation_id, "done", {"completed_at": completed_at}
        )
    entry["late"] = completed > parse_ts(str(entry["due_at"]))
    entry["days_late"] = max(0, (completed - parse_ts(str(entry["due_at"]))).days)
    return entry


def noise_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Breaches, complaints, mitigations, and licence escalation."""
    readings = store.list_between(
        "noise_readings",
        "recorded_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    complaints = store.list_between(
        "noise_complaints", "received_at", format_ts(start), format_ts(end)
    )
    mitigations = store.list("noise_mitigations")
    breaches = commands.count_where(readings, "verdict", "breach")
    return {
        "readings": len(readings),
        "breaches": breaches,
        "licence_review": breaches >= ESCALATION_BREACHES,
        "loudest_tenths_db": max((int(r["level_tenths_db"]) for r in readings), default=0),
        "worst_excess_tenths_db": max(
            (excess_tenths_db(str(r["recorded_at"]), int(r["level_tenths_db"])) for r in readings),
            default=0,
        ),
        "complaints": len(complaints),
        "open_complaints": commands.count_where(complaints, "status", "open"),
        "linked_complaints": sum(1 for c in complaints if c["reading_id"] is not None),
        "by_period": commands.counts_by(readings, "period", tuple(PERIOD_LIMITS_TENTHS_DB)),
        "breaches_by_period": {
            name: sum(1 for r in readings if r["period"] == name and r["verdict"] == "breach")
            for name in PERIOD_LIMITS_TENTHS_DB
        },
        "mitigations_by_status": commands.counts_by(
            mitigations, "status", ("planned", "in_progress", "done", "dropped")
        ),
        "mitigation_spend_cents": commands.sum_where(mitigations, "cost_cents", "status", "done"),
        "mitigations_overdue": sum(
            1
            for row in mitigations
            if row["status"] in ("planned", "in_progress") and parse_ts(str(row["due_at"])) < end
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    period_limits_tenths_db=dict(PERIOD_LIMITS_TENTHS_DB),
    sources=SOURCES,
    escalation_breaches=ESCALATION_BREACHES,
    response_days=dict(RESPONSE_DAYS),
    mitigation_kinds=MITIGATION_KINDS,
)
add_source = commands.creator("noise_sources", ("name", "source", "rated_tenths_db", "location"))
list_sources = commands.lister("noise_sources", order="name", filters=("status",))
add_mitigation = commands.creator(
    "noise_mitigations", ("source_id", "kind", "planned_at", "due_at", "cost_cents")
)
list_mitigations = commands.lister(
    "noise_mitigations", order="due_at", filters=("status",), int_filters=("source_id",)
)


@commands.options("recorded_at", "boundary_point", "level_tenths_db", "source_id")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a boundary reading; period and verdict computed."""
    commands.require_date(args, "recorded_at")
    return record_reading(
        ctx.store,
        args["recorded_at"],
        commands.require(args, "boundary_point"),
        commands.require_int(args, "level_tenths_db"),
        commands.require_int(args, "source_id") if args.get("source_id") else None,
    )


@commands.options("received_at", "area", "description")
def complain(ctx: commands.Context, args: commands.Args) -> Record:
    """Log a complaint, linking a reading within the hour if any."""
    commands.require_date(args, "received_at")
    return log_complaint(
        ctx.store,
        args["received_at"],
        commands.require(args, "area"),
        commands.require(args, "description"),
    )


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


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Complaints past response deadline at a date (manager)."""
    return overdue_complaints(ctx.store, commands.require_date(args, "at"))


@commands.options("id", "completed_at")
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a mitigation action (manager)."""
    commands.require_date(args, "completed_at")
    return complete_mitigation(ctx.store, commands.require_int(args, "id"), args["completed_at"])


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Noise summary (manager)."""
    start, end = commands.date_window(args)
    return noise_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "noise",
    ("catalogue", "Licence limits by period.", catalogue),
    ("sources", "Noise sources.", list_sources),
    ("source-add", "Add a source (manager).", add_source),
    ("record", "Record a boundary reading.", record),
    ("complain", "Log a complaint.", complain),
    ("close", "Close a complaint (manager).", close_complaint),
    ("overdue", "Complaints past response deadline (manager).", overdue),
    ("mitigation-add", "Plan a mitigation (manager).", add_mitigation),
    ("mitigations", "List mitigations (manager).", list_mitigations),
    ("mitigation-complete", "Complete a mitigation (manager).", complete),
    ("summary", "Noise summary (manager).", summary),
)
