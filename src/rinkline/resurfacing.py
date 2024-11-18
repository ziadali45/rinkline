"""Planned resurfacing: schedule, blades, and operator endorsements.

The sheets slice logs passes that already happened; this slice
plans them and owns the machine side of the work. Rules unique
to planning:
- A plan owns a window (planned-at plus ``window_minutes``) on one
  sheet, and two live plans on that sheet may not overlap, so the
  resurfacer is never double-booked against itself. Back-to-back
  windows are fine; cancelled and missed plans free their slot.
- The reason sets a minimum window: a deep cut needs 45 minutes
  and a flood build 60, because rushing either ruins the surface
  the pass exists to fix. Routine passes may be as short as 15.
- Completing a plan is one transaction: the resurfacing log row,
  the sheet's new thickness, and the plan's completion with the
  log's id. Plans whose window has fully passed at an explicit
  date are swept to ``missed`` rather than lingering as planned.
- A blade is a serialised part: one fitted blade per machine,
  fitting a new one removes the old in the same transaction, and
  the edge angle is exact tenths of a degree (70.0-110.0). Passes
  are counted against the fitted blade, and a blade past 400
  passes is flagged worn in the blade list, because a dull blade
  tears ice instead of shaving it.
- Driving the resurfacer, edger, or forklift needs a live
  endorsement: assessed by name, valid exactly 365 days, one live
  endorsement per person per machine kind, suspendable by a
  manager after an incident. The check answers for an explicit
  date and names why not — missing, expired, or suspended — so a
  duty manager never guesses who may drive.
- Endorsement registers carry staff names and need a manager;
  blade state carries none and stays operator-visible.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.ice_quality import (
    LIVE_STATUSES,
    complete,
    due,
    overdue,
    summary,
    sweep_missed,
    window_end,
)
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "LIVE_STATUSES",
    "complete",
    "due",
    "overdue",
    "summary",
    "sweep_missed",
    "window_end",
]

REASONS = ("routine", "pre_session", "post_game", "deep_cut", "flood_build")
MIN_WINDOW_MINUTES = {
    "routine": 15,
    "pre_session": 15,
    "post_game": 20,
    "deep_cut": 45,
    "flood_build": 60,
}
MAX_WINDOW_MINUTES = 120
BLADE_REASONS = ("worn", "damaged", "scheduled")
MIN_EDGE_ANGLE_TENTHS_DEG = 700
MAX_EDGE_ANGLE_TENTHS_DEG = 1100
BLADE_WORN_PASSES = 400
MACHINE_KINDS = ("resurfacer", "edger", "forklift")
ENDORSEMENT_DAYS = 365


def endorsement_expiry(endorsed_at: str) -> str:
    """Endorsement expiry: exactly 365 days after assessment."""
    return format_ts(parse_ts(endorsed_at, "endorsed_at") + timedelta(days=ENDORSEMENT_DAYS))


def blade_worn(passes: int) -> bool:
    """A blade past the pass ceiling is worn, however it looks."""
    if passes < 0:
        raise ValidationError("passes must not be negative")
    return passes > BLADE_WORN_PASSES


def _validate_plan(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; reopen it before planning")
    reason = str(values["reason"])
    window = int(values["window_minutes"])
    minimum = MIN_WINDOW_MINUTES[reason]
    if window < minimum:
        raise ValidationError(f"{reason} needs a window of at least {minimum} minutes")
    starts = parse_ts(str(values["planned_at"]), "planned_at")
    ends = starts + timedelta(minutes=window)
    for other in store.list("resurfacing_schedules", where={"sheet_id": sheet["id"]}):
        if other["status"] not in LIVE_STATUSES or other["id"] == values.get("id"):
            continue
        other_start = parse_ts(str(other["planned_at"]))
        other_end = other_start + timedelta(minutes=int(other["window_minutes"]))
        if starts < other_end and other_start < ends:
            raise ConflictError(f"sheet already has plan #{other['id']} in that window")


def _validate_blade(store: Store, values: Record) -> None:
    angle = int(values["edge_angle_tenths_deg"])
    if not MIN_EDGE_ANGLE_TENTHS_DEG <= angle <= MAX_EDGE_ANGLE_TENTHS_DEG:
        raise ValidationError(
            f"edge angle must be {MIN_EDGE_ANGLE_TENTHS_DEG}-{MAX_EDGE_ANGLE_TENTHS_DEG} "
            "tenths of a degree"
        )
    if creating(values):
        fitted = store.list(
            "blade_changes",
            where={"machine_name": values["machine_name"], "status": "fitted"},
        )
        # fit_blade removes the old blade first, inside its
        # transaction, so a direct create with one fitted is a clash.
        if fitted:
            raise ConflictError(
                f"{values['machine_name']} already has fitted blade "
                f"{fitted[0]['blade_serial']}; fit through blade-fit"
            )


def _validate_endorsement(store: Store, values: Record) -> None:
    member = store.get("staff_members", int(values["staff_id"]))
    if creating(values):
        if member["status"] != "active":
            raise ConflictError(f"staff member {member['name']!r} is {member['status']}")
        if not values.get("expires_at"):
            values["expires_at"] = endorsement_expiry(str(values["endorsed_at"]))
        live = [
            row
            for row in store.list("operator_endorsements", where={"staff_id": member["id"]})
            if row["machine_kind"] == values["machine_kind"] and row["status"] == "active"
        ]
        if live:
            raise ConflictError(
                f"{member['name']!r} already holds a live {values['machine_kind']} endorsement"
            )


PLAN_SPEC = spec(
    "resurfacing_schedules",
    sheet_id=count(minimum=1),
    planned_at=stamp(),
    window_minutes=count(minimum=15, maximum=MAX_WINDOW_MINUTES, default=30),
    reason=text(choices=REASONS, default="routine"),
    assigned_operator=text(required=False),
    status=status("planned", ("planned", "in_progress", "completed", "cancelled", "missed")),
    completed_at=stamp(required=False),
    log_id=count(minimum=1, required=False),
    notes=text(max_length=300, required=False, default=""),
    transitions={
        "planned": ("in_progress", "completed", "cancelled", "missed"),
        "in_progress": ("completed", "cancelled", "missed"),
    },
    before_create=_validate_plan,
)

BLADE_SPEC = spec(
    "blade_changes",
    machine_name=text(max_length=60),
    blade_serial=text(max_length=60),
    changed_at=stamp(),
    changed_by=text(),
    reason=text(choices=BLADE_REASONS),
    edge_angle_tenths_deg=count(
        minimum=MIN_EDGE_ANGLE_TENTHS_DEG, maximum=MAX_EDGE_ANGLE_TENTHS_DEG
    ),
    status=status("fitted", ("fitted", "removed")),
    removed_at=stamp(required=False),
    passes=count(maximum=100_000, default=0),
    transitions={"fitted": ("removed",)},
    validate=_validate_blade,
)

ENDORSEMENT_SPEC = spec(
    "operator_endorsements",
    staff_id=ref(),
    machine_kind=text(choices=MACHINE_KINDS),
    endorsed_at=stamp(),
    expires_at=stamp(required=False),
    assessor_name=text(),
    status=status("active", ("active", "suspended", "expired", "revoked")),
    transitions={
        "active": ("suspended", "expired", "revoked"),
        "suspended": ("active", "expired", "revoked"),
    },
    validate=_validate_endorsement,
)

SPECS = {s.table: s for s in (PLAN_SPEC, BLADE_SPEC, ENDORSEMENT_SPEC)}


# -- service layer ---------------------------------------------------
def fit_blade(
    store: Store,
    machine_name: str,
    blade_serial: str,
    changed_at: str,
    changed_by: str,
    reason: str,
    edge_angle_tenths_deg: int,
) -> Record:
    """Fit a blade, removing the machine's old blade in one txn."""
    parse_ts(changed_at, "changed_at")
    with store.transaction():
        for old in store.list(
            "blade_changes", where={"machine_name": machine_name, "status": "fitted"}
        ):
            store.transition("blade_changes", int(old["id"]), "removed", {"removed_at": changed_at})
        return store.create(
            "blade_changes",
            {
                "machine_name": machine_name,
                "blade_serial": blade_serial,
                "changed_at": changed_at,
                "changed_by": changed_by,
                "reason": reason,
                "edge_angle_tenths_deg": edge_angle_tenths_deg,
            },
        )


def record_blade_passes(store: Store, machine_name: str, passes: int) -> Record:
    """Add completed passes to the fitted blade's wear count."""
    if passes < 1:
        raise ValidationError("passes must be at least 1")
    fitted = store.list("blade_changes", where={"machine_name": machine_name, "status": "fitted"})
    if not fitted:
        raise ConflictError(f"{machine_name} has no fitted blade")
    blade = fitted[0]
    updated = store.update(
        "blade_changes", int(blade["id"]), {"passes": int(blade["passes"]) + passes}
    )
    updated["worn"] = blade_worn(int(updated["passes"]))
    return updated


def endorse_operator(
    store: Store, staff_id: int, machine_kind: str, endorsed_at: str, assessor_name: str
) -> Record:
    """Endorse a staff member for a machine kind for 365 days."""
    parse_ts(endorsed_at, "endorsed_at")
    return store.create(
        "operator_endorsements",
        {
            "staff_id": staff_id,
            "machine_kind": machine_kind,
            "endorsed_at": endorsed_at,
            "assessor_name": assessor_name,
        },
    )


def endorsement_check(store: Store, staff_id: int, machine_kind: str, at: datetime) -> Record:
    """May this person drive this machine at an explicit date?"""
    if machine_kind not in MACHINE_KINDS:
        raise ValidationError(f"unknown machine kind {machine_kind!r}")
    member = store.get("staff_members", staff_id)
    rows = [
        row
        for row in store.list("operator_endorsements", where={"staff_id": staff_id})
        if row["machine_kind"] == machine_kind
    ]
    result: Record = {
        "staff_id": staff_id,
        "staff_name": member["name"],
        "machine_kind": machine_kind,
        "endorsed": False,
        "reason": "no endorsement recorded",
        "expires_at": None,
    }
    for row in rows:
        if row["status"] == "suspended":
            result["reason"] = "endorsement suspended"
        elif row["status"] == "active" and parse_ts(str(row["expires_at"])) > at:
            result["endorsed"] = True
            result["reason"] = "live endorsement"
            result["expires_at"] = row["expires_at"]
            return result
        elif row["status"] == "active":
            result["reason"] = "endorsement expired"
            result["expires_at"] = row["expires_at"]
    return result


def endorsements_expiring(store: Store, at: datetime, within_days: int = 30) -> list[Record]:
    """Live endorsements expiring inside a horizon (manager)."""
    if not 0 <= within_days <= 365:
        raise ValidationError(f"within_days must be 0-365: {within_days}")
    horizon = at + timedelta(days=within_days)
    rows = []
    for row in store.list("operator_endorsements", where={"status": "active"}, order="expires_at"):
        expires = parse_ts(str(row["expires_at"]))
        if at <= expires <= horizon:
            member = store.get("staff_members", int(row["staff_id"]))
            row["staff_name"] = member["name"]
            row["days_left"] = (expires - at).days
            rows.append(row)
    return rows


# -- CLI layer -------------------------------------------------------
plan_pass = commands.creator(
    "resurfacing_schedules",
    ("sheet_id", "planned_at", "window_minutes", "reason", "assigned_operator", "notes"),
)
list_plans = commands.lister(
    "resurfacing_schedules",
    order="planned_at",
    filters=("reason", "status"),
    int_filters=("sheet_id",),
)
show_plan = commands.shower("resurfacing_schedules")
cancel_plan = commands.transitioner("resurfacing_schedules", "cancelled")
start_plan = commands.transitioner("resurfacing_schedules", "in_progress")
list_blades = commands.lister(
    "blade_changes", order="changed_at", filters=("machine_name", "status")
)
list_endorsements = commands.lister(
    "operator_endorsements",
    order="expires_at",
    filters=("machine_kind", "status"),
    int_filters=("staff_id",),
)
suspend_endorsement = commands.transitioner("operator_endorsements", "suspended")
reinstate_endorsement = commands.transitioner("operator_endorsements", "active")


@commands.options("id", "assigned_operator")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    plan = commands.get_guarded(
        ctx, "resurfacing_schedules", args, LIVE_STATUSES, "plan #{id} is {status}"
    )
    operator = commands.require(args, "assigned_operator")
    return ctx.store.update(
        "resurfacing_schedules", int(plan["id"]), {"assigned_operator": operator}
    )


@commands.options("machine_name", "blade_serial", "changed_at", "reason", "edge_angle_tenths_deg")
def blade_fit(ctx: commands.Context, args: commands.Args) -> Record:
    """Fit a blade; the old blade is removed with it."""
    return fit_blade(
        ctx.store,
        commands.require(args, "machine_name"),
        commands.require(args, "blade_serial"),
        commands.require(args, "changed_at"),
        ctx.actor.name,
        commands.require(args, "reason"),
        commands.require_int(args, "edge_angle_tenths_deg"),
    )


@commands.options("machine_name", "passes")
def blade_passes(ctx: commands.Context, args: commands.Args) -> Record:
    """Count completed passes against the fitted blade."""
    return record_blade_passes(
        ctx.store, commands.require(args, "machine_name"), commands.require_int(args, "passes")
    )


@commands.options("staff_id", "machine_kind", "endorsed_at", "assessor_name")
def endorse(ctx: commands.Context, args: commands.Args) -> Record:
    """Endorse an operator for a machine kind (manager)."""
    return endorse_operator(
        ctx.store,
        commands.require_int(args, "staff_id"),
        commands.require(args, "machine_kind"),
        commands.require(args, "endorsed_at"),
        commands.require(args, "assessor_name"),
    )


@commands.options("staff_id", "machine_kind", "at")
def endorsement_check_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """May this person drive this machine at a date?"""
    return endorsement_check(
        ctx.store,
        commands.require_int(args, "staff_id"),
        commands.require(args, "machine_kind"),
        commands.require_date(args, "at"),
    )


@commands.options("at", "within_days")
def endorsements_expiring_cmd(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Endorsements expiring inside a horizon (manager)."""
    return endorsements_expiring(
        ctx.store,
        commands.require_date(args, "at"),
        commands.optional_int(args, "within_days", 30),
    )


COMMANDS = commands.registry(
    "resurfacing",
    ("plan", "Plan a pass in a sheet window.", plan_pass),
    ("list", "List planned passes by time.", list_plans),
    ("show", "Show one planned pass.", show_plan),
    ("start", "Start a planned pass.", start_plan),
    ("cancel", "Cancel a planned pass.", cancel_plan),
    ("assign", "Assign an operator to a plan.", assign),
    ("blade-fit", "Fit a blade; old blade removed.", blade_fit),
    ("blade-passes", "Count passes against the fitted blade.", blade_passes),
    ("blades", "Blade register by machine.", list_blades),
    ("endorse", "Endorse an operator (manager).", endorse),
    ("endorsements", "Operator endorsements (manager).", list_endorsements),
    ("endorsement-suspend", "Suspend an endorsement (manager).", suspend_endorsement),
    ("endorsement-reinstate", "Reinstate an endorsement (manager).", reinstate_endorsement),
    ("endorsement-check", "May this person drive at a date?", endorsement_check_cmd),
    ("endorsements-expiring", "Endorsements expiring soon (manager).", endorsements_expiring_cmd),
)
