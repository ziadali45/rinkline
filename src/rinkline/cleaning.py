"""Cleaning zones and hygiene audits: scored areas, corrective discipline.

Rules unique to this slice:
- An audit scores four areas out of 25 each: floors, toilets,
  lockers, and glass. The total out of 100 and the result are
  derived, never typed: 80+ passes, 60-79 is advisory, under 60
  fails. Any single area under 10 fails the audit outright however
  good the rest is, because one filthy toilet block is the thing
  a visitor remembers.
- A failing audit opens corrective action due 24 hours after the
  audit; an advisory opens it due in 72 hours. Corrective action
  is closed by an explicit completion date, and closing late is
  recorded as late, not quietly backdated.
- Zones carry an area in square metres and a cleaning frequency
  in hours. A zone is due when its latest audit is older than
  its frequency at an explicit date, or it has never been
  audited. Retired zones drop out of the due list.
- The auditor is the authenticated actor. Audits cannot be
  recorded for retired zones.
- Hygiene results are not sensitive: zone lists, latest results,
  and due lists are viewer-safe. Recording audits and closing
  corrective action need an operator; adding or retiring zones
  and the summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, stamp, status, text

AREAS = ("floors", "toilets", "lockers", "glass")
AREA_MAX = 25
AREA_FAIL_BELOW = 10
PASS_TOTAL = 80
ADVISORY_TOTAL = 60
FAIL_CORRECTIVE_HOURS = 24
ADVISORY_CORRECTIVE_HOURS = 72
MIN_FREQUENCY_HOURS = 1
MAX_FREQUENCY_HOURS = 168


def result_for(scores: dict[str, int]) -> Record:
    """Derived total and result for four area scores, exact bands."""
    for area in AREAS:
        value = scores.get(area)
        if value is None or not 0 <= value <= AREA_MAX:
            raise ValidationError(f"{area}_score must be 0-{AREA_MAX}: {value}")
    total = sum(scores[area] for area in AREAS)
    weakest = min(AREAS, key=lambda area: scores[area])
    if scores[weakest] < AREA_FAIL_BELOW or total < ADVISORY_TOTAL:
        result = "fail"
    elif total < PASS_TOTAL:
        result = "advisory"
    else:
        result = "pass"
    return {"total_score": total, "result": result, "weakest_area": weakest}


def corrective_due(result: str, audited_at: str) -> str | None:
    """Corrective deadline for a result, or None for a pass."""
    hours = {"fail": FAIL_CORRECTIVE_HOURS, "advisory": ADVISORY_CORRECTIVE_HOURS}.get(result)
    if hours is None:
        return None
    return format_ts(parse_ts(audited_at, "audited_at") + timedelta(hours=hours))


def _validate_zone(_store: Store, values: Record) -> None:
    if float(values["area_m2"]) <= 0:
        raise ValidationError("area_m2 must be positive")
    frequency = int(values["frequency_hours"])
    if not MIN_FREQUENCY_HOURS <= frequency <= MAX_FREQUENCY_HOURS:
        raise ValidationError(
            f"frequency_hours must be {MIN_FREQUENCY_HOURS}-{MAX_FREQUENCY_HOURS}: {frequency}"
        )


def _validate_audit(store: Store, values: Record) -> None:
    zone = store.get("cleaning_zones", int(values["zone_id"]))
    if zone["status"] == "retired" and values["status"] == "recorded":
        raise ConflictError(f"zone {zone['name']!r} is retired and is not audited")
    scored = result_for({area: int(values[f"{area}_score"]) for area in AREAS})
    values["total_score"] = scored["total_score"]
    values["result"] = scored["result"]
    if values["status"] == "recorded":
        values["corrective_due_at"] = corrective_due(
            str(scored["result"]), str(values["audited_at"])
        )
        if scored["result"] != "pass":
            values["status"] = "action_required"


ZONE_SPEC = Spec(
    table="cleaning_zones",
    fields=(
        text("name"),
        Field("area_m2", "float", minimum=0, maximum=100_000),
        count("frequency_hours", minimum=1, maximum=MAX_FREQUENCY_HOURS),
        status("active", ("active", "retired")),
    ),
    unique=("name",),
    transitions={"active": ("retired",)},
    validate=_validate_zone,
)

AUDIT_SPEC = Spec(
    table="cleaning_audits",
    fields=(
        Field("zone_id", "int", immutable=True),
        stamp("audited_at"),
        text("auditor_name"),
        count("floors_score", maximum=AREA_MAX, default=0),
        count("toilets_score", maximum=AREA_MAX, default=0),
        count("lockers_score", maximum=AREA_MAX, default=0),
        count("glass_score", maximum=AREA_MAX, default=0),
        count("total_score", maximum=100, default=0),
        text("result", choices=("pass", "advisory", "fail"), default="pass"),
        stamp("corrective_due_at", required=False),
        status("recorded", ("recorded", "action_required", "corrected", "corrected_late")),
    ),
    transitions={"action_required": ("corrected", "corrected_late")},
    validate=_validate_audit,
)

SPECS = {spec.table: spec for spec in (ZONE_SPEC, AUDIT_SPEC)}

add_zone = commands.creator("cleaning_zones", ("name", "area_m2", "frequency_hours"))
list_zones = commands.lister("cleaning_zones", order="name", filters=("status",))
retire_zone = commands.transitioner("cleaning_zones", "retired")
list_audits = commands.lister(
    "cleaning_audits", order="audited_at", filters=("result", "status"), int_filters=("zone_id",)
)


@commands.options(
    "zone_id", "audited_at", "floors_score", "toilets_score", "lockers_score", "glass_score"
)
def audit(ctx: commands.Context, args: commands.Args) -> Record:
    entry = ctx.store.create(
        "cleaning_audits",
        {
            "zone_id": commands.require_int(args, "zone_id"),
            "audited_at": commands.require(args, "audited_at"),
            "auditor_name": ctx.actor.name,
            **{f"{area}_score": commands.require_int(args, f"{area}_score") for area in AREAS},
        },
    )
    entry["weakest_area"] = result_for({area: int(entry[f"{area}_score"]) for area in AREAS})[
        "weakest_area"
    ]
    return entry


@commands.options("id", "at")
def correct(ctx: commands.Context, args: commands.Args) -> Record:
    """Close corrective action; late closure is named as late."""
    entry = commands.get_guarded(
        ctx, "cleaning_audits", args, ("action_required",), "audit #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["audited_at"])):
        raise ValidationError("correction date is before the audit")
    due_at = entry["corrective_due_at"]
    late = due_at is not None and at > parse_ts(str(due_at))
    done = ctx.store.transition(
        "cleaning_audits", int(entry["id"]), "corrected_late" if late else "corrected"
    )
    done["late"] = late
    return done


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest audit per zone, zone order, viewer-safe."""
    by_zone: dict[int, Record] = {}
    for row in ctx.store.list("cleaning_audits", order="audited_at"):
        by_zone[int(row["zone_id"])] = row
    return [by_zone[zone_id] for zone_id in sorted(by_zone)]


@commands.options("at")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Zones whose latest audit is older than their frequency."""
    at = commands.require_date(args, "at")
    latest_by_zone: dict[int, Record] = {}
    for row in ctx.store.list("cleaning_audits", order="audited_at"):
        latest_by_zone[int(row["zone_id"])] = row
    rows: list[Record] = []
    for zone in ctx.store.list("cleaning_zones", where={"status": "active"}, order="name"):
        last = latest_by_zone.get(int(zone["id"]))
        if last is None:
            zone["last_audited_at"] = None
            zone["overdue_hours"] = None
            rows.append(zone)
            continue
        deadline = parse_ts(str(last["audited_at"])) + timedelta(hours=int(zone["frequency_hours"]))
        if at >= deadline:
            zone["last_audited_at"] = last["audited_at"]
            zone["overdue_hours"] = round((at - deadline).total_seconds() / 3_600, 1)
            rows.append(zone)
    return rows


@commands.options()
def actions(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Open corrective actions, earliest deadline first."""
    rows = ctx.store.list("cleaning_audits", where={"status": "action_required"})
    return sorted(rows, key=lambda row: str(row["corrective_due_at"] or ""))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "cleaning_audits", "audited_at", args)
    by_result = {"pass": 0, "advisory": 0, "fail": 0}
    area_totals = {area: 0 for area in AREAS}
    for row in rows:
        by_result[str(row["result"])] += 1
        for area in AREAS:
            area_totals[area] += int(row[f"{area}_score"])
    return {
        "audits": len(rows),
        "by_result": by_result,
        "average_total": (
            round(sum(int(row["total_score"]) for row in rows) / len(rows), 2) if rows else None
        ),
        "area_averages": {
            area: round(area_totals[area] / len(rows), 2) if rows else None for area in AREAS
        },
        "corrected_late": sum(1 for row in rows if row["status"] == "corrected_late"),
        "open_actions": ctx.store.count("cleaning_audits", where={"status": "action_required"}),
    }


COMMANDS = (
    commands.cmd("cleaning zone-add", "Add a cleaning zone (manager).", add_zone),
    commands.cmd("cleaning zones", "List cleaning zones.", list_zones),
    commands.cmd("cleaning zone-retire", "Retire a zone (manager).", retire_zone),
    commands.cmd("cleaning audit", "Score an audit; result derived.", audit),
    commands.cmd("cleaning audits", "List hygiene audits.", list_audits),
    commands.cmd("cleaning correct", "Close corrective action.", correct),
    commands.cmd("cleaning latest", "Latest audit per zone.", latest),
    commands.cmd("cleaning due", "Zones past their cleaning frequency.", due),
    commands.cmd("cleaning actions", "Open corrective actions.", actions),
    commands.cmd("cleaning summary", "Audit outcomes over a window (manager).", summary),
)
