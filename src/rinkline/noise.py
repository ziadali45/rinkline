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

from rinkline import commands
from rinkline.noise_services import (
    COMPLAINT_SPEC,
    ESCALATION_BREACHES,
    LINK_WINDOW_SECONDS,
    MITIGATION_KINDS,
    MITIGATION_SPEC,
    PERIOD_LIMITS_TENTHS_DB,
    RATING_TOLERANCE_TENTHS,
    READING_SPEC,
    RESPONSE_DAYS,
    SOURCE_SPEC,
    SOURCES,
    SPECS,
    complete_mitigation,
    excess_tenths_db,
    is_breach,
    log_complaint,
    noise_summary,
    overdue_complaints,
    period_for,
    record_reading,
    response_due_at,
)
from rinkline.store import Record

__all__ = [
    "COMMANDS",
    "COMPLAINT_SPEC",
    "ESCALATION_BREACHES",
    "LINK_WINDOW_SECONDS",
    "MITIGATION_KINDS",
    "MITIGATION_SPEC",
    "PERIOD_LIMITS_TENTHS_DB",
    "RATING_TOLERANCE_TENTHS",
    "READING_SPEC",
    "RESPONSE_DAYS",
    "SOURCES",
    "SOURCE_SPEC",
    "SPECS",
    "complete_mitigation",
    "excess_tenths_db",
    "is_breach",
    "log_complaint",
    "noise_summary",
    "overdue_complaints",
    "period_for",
    "record_reading",
    "response_due_at",
]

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
