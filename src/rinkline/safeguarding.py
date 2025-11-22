"""Safeguarding: concerns about children and vulnerable skaters.

Rules unique to this slice:
- This is the most sensitive register in the building. The policy
  catalogue is viewer-safe; every case-level command needs a
  manager, and closing a case or reading the full register needs
  an admin. No case detail ever appears in a viewer or operator
  command, and summaries count cases without naming anyone.
- A concern is triaged against a fixed clock: high severity must
  be referred to the statutory authority within 24 hours of the
  explicit report time, medium within 72 hours. The deadline is
  computed at creation and a late referral is recorded as late,
  never backdated.
- A case cannot close without a recorded outcome and a second
  pair of eyes: the closer must differ from the reporter.
- Staff vetting bars are absolute: a barred person cannot be
  assigned to a session role while the bar stands, and lifting a
  bar needs an admin with a recorded reason.
- Dates are explicit operator-supplied instants throughout;
  nothing here reads the clock to decide urgency.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.safeguarding_domain import ACTION_SPEC as ACTION_SPEC
from rinkline.safeguarding_domain import BAR_SPEC as BAR_SPEC
from rinkline.safeguarding_domain import CASE_SPEC as CASE_SPEC
from rinkline.safeguarding_domain import (
    CATEGORIES,
    OUTCOMES,
    REFERRAL_HOURS,
    SEVERITIES,
)
from rinkline.safeguarding_domain import SPECS as SPECS
from rinkline.safeguarding_domain import is_late_referral as is_late_referral
from rinkline.safeguarding_domain import referral_deadline as referral_deadline
from rinkline.store import Record

catalogue = commands.catalogue_of(
    categories=CATEGORIES,
    severities=SEVERITIES,
    referral_hours=dict(REFERRAL_HOURS),
    outcomes=OUTCOMES,
)
list_cases = commands.lister(
    "safeguarding_cases", order="reported_at", filters=("severity", "status")
)
list_bars = commands.lister("safeguarding_bars", order="barred_at", filters=("status",))


@commands.options("reported_at", "subject_ref", "category", "severity", "immediate_action")
def report(ctx: commands.Context, args: commands.Args) -> Record:
    """Open a case; the referral deadline is computed, not typed."""
    commands.require_date(args, "reported_at")
    severity = commands.require(args, "severity")
    values: Record = {
        "reported_at": args["reported_at"],
        "reported_by": ctx.actor.name,
        "subject_ref": commands.require(args, "subject_ref"),
        "category": commands.require(args, "category"),
        "severity": severity,
        "immediate_action": commands.optional(args, "immediate_action"),
    }
    deadline = referral_deadline(args["reported_at"], severity)
    if deadline is not None:
        values["referral_deadline_at"] = deadline
    return ctx.store.create("safeguarding_cases", values)


@commands.options("id", "referred_at")
def refer(ctx: commands.Context, args: commands.Args) -> Record:
    """Refer a case to the statutory authority; lateness is kept."""
    commands.require_date(args, "referred_at")
    case = ctx.store.get("safeguarding_cases", commands.require_int(args, "id"))
    late = is_late_referral(str(case["reported_at"]), str(case["severity"]), args["referred_at"])
    with ctx.store.transaction():
        done = ctx.store.transition(
            "safeguarding_cases",
            int(case["id"]),
            "referred",
            {"referred_at": args["referred_at"]},
        )
        ctx.store.create(
            "safeguarding_actions",
            {
                "case_id": case["id"],
                "acted_at": args["referred_at"],
                "acted_by": ctx.actor.name,
                "action": "referred late" if late else "referred within deadline",
            },
        )
    done["late_referral"] = late
    return done


@commands.options("case_id", "acted_at", "action")
def act(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an action on an open case (manager)."""
    commands.require_date(args, "acted_at")
    return ctx.store.create(
        "safeguarding_actions",
        {
            "case_id": commands.require_int(args, "case_id"),
            "acted_at": args["acted_at"],
            "acted_by": ctx.actor.name,
            "action": commands.require(args, "action"),
        },
    )


@commands.options("id", "outcome", "at")
def close(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a case with an outcome; closer differs from reporter."""
    commands.require_date(args, "at")
    case = ctx.store.get("safeguarding_cases", commands.require_int(args, "id"))
    if ctx.actor.name == case["reported_by"]:
        raise ConflictError("the reporter cannot close their own case")
    outcome = commands.require(args, "outcome")
    if outcome not in OUTCOMES:
        raise ValidationError(f"unknown outcome {outcome!r}")
    return ctx.store.transition(
        "safeguarding_cases",
        int(case["id"]),
        "closed",
        {"outcome": outcome, "closed_by": ctx.actor.name},
    )


@commands.options("person_ref", "barred_at", "reason")
def bar(ctx: commands.Context, args: commands.Args) -> Record:
    """Bar a person from session roles (admin)."""
    commands.require_date(args, "barred_at")
    existing = ctx.store.find(
        "safeguarding_bars", person_ref=commands.require(args, "person_ref"), status="barred"
    )
    if existing is not None:
        raise ConflictError("person is already barred")
    return ctx.store.create(
        "safeguarding_bars",
        {
            "person_ref": args["person_ref"],
            "barred_at": args["barred_at"],
            "reason": commands.require(args, "reason"),
            "barred_by": ctx.actor.name,
        },
    )


@commands.options("id", "lifted_at", "lift_reason")
def lift_bar(ctx: commands.Context, args: commands.Args) -> Record:
    """Lift a bar with a recorded reason (admin)."""
    commands.require_date(args, "lifted_at")
    return ctx.store.transition(
        "safeguarding_bars",
        commands.require_int(args, "id"),
        "lifted",
        {"lifted_at": args["lifted_at"], "lift_reason": commands.require(args, "lift_reason")},
    )


@commands.options("person_ref")
def check_bar(ctx: commands.Context, args: commands.Args) -> Record:
    """Whether a person is currently barred (manager)."""
    row = ctx.store.find(
        "safeguarding_bars", person_ref=commands.require(args, "person_ref"), status="barred"
    )
    return {"person_ref": args["person_ref"], "barred": row is not None}


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open cases past their referral deadline at an explicit date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for case in ctx.store.list("safeguarding_cases", where={"status": "open"}):
        deadline = case.get("referral_deadline_at")
        if deadline and parse_ts(str(deadline)) < at:
            rows.append(
                {
                    "id": case["id"],
                    "severity": case["severity"],
                    "category": case["category"],
                    "referral_deadline_at": deadline,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Case counts only; no names leave this command (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # Late referrals depend on each case's severity deadline, so
    # that one figure still reads the window's cases; every
    # count beside it aggregates in SQL.
    cases = window.rows("safeguarding_cases", "reported_at")
    return {
        "cases": len(cases),
        "high": window.count("safeguarding_cases", "reported_at", severity="high"),
        "open": window.count("safeguarding_cases", "reported_at", status="open"),
        "closed": window.count("safeguarding_cases", "reported_at", status="closed"),
        "late_referrals": sum(
            1
            for c in cases
            if c.get("referred_at")
            and is_late_referral(str(c["reported_at"]), str(c["severity"]), str(c["referred_at"]))
        ),
        "active_bars": ctx.store.count("safeguarding_bars", {"status": "barred"}),
        "by_category": ctx.store.group_counts(
            "safeguarding_cases",
            "category",
            window=("reported_at", start, end),
            choices=tuple(CATEGORIES),
        ),
    }


COMMANDS = (
    commands.cmd("safeguarding catalogue", "Policy categories and clocks.", catalogue),
    commands.cmd("safeguarding report", "Open a case (manager).", report),
    commands.cmd("safeguarding refer", "Refer to authority (manager).", refer),
    commands.cmd("safeguarding act", "Record a case action (manager).", act),
    commands.cmd("safeguarding check-bar", "Check a bar (manager).", check_bar),
    commands.cmd("safeguarding overdue", "Cases past referral deadline (manager).", overdue),
    commands.cmd("safeguarding summary", "Case counts, no names (manager).", summary),
    commands.cmd("safeguarding cases", "Full case register (admin).", list_cases),
    commands.cmd("safeguarding bars", "Bar register (admin).", list_bars),
    commands.cmd("safeguarding close", "Close a case (admin).", close),
    commands.cmd("safeguarding bar", "Bar a person (admin).", bar),
    commands.cmd("safeguarding lift-bar", "Lift a bar (admin).", lift_bar),
)
