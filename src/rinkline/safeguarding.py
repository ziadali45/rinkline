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

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, ref, stamp, status, text

SEVERITIES = ("low", "medium", "high")
CATEGORIES = (
    "neglect",
    "physical",
    "emotional",
    "sexual",
    "bullying",
    "exploitation",
    "unsafe_practice",
    "other",
)
REFERRAL_HOURS = {"high": 24, "medium": 72, "low": 0}
OUTCOMES = (
    "no_further_action",
    "support_plan",
    "referred_statutory",
    "staff_disciplinary",
    "barred",
    "unsubstantiated",
)


def referral_deadline(reported_at: str, severity: str) -> str | None:
    """Statutory referral deadline for a severity, or None for low."""
    if severity not in REFERRAL_HOURS:
        raise ValidationError(f"unknown severity {severity!r}")
    hours = REFERRAL_HOURS[severity]
    if not hours:
        return None
    return format_ts(parse_ts(reported_at, "reported_at") + timedelta(hours=hours))


def is_late_referral(reported_at: str, severity: str, referred_at: str) -> bool:
    """True when a referral missed its computed deadline."""
    deadline = referral_deadline(reported_at, severity)
    return deadline is not None and parse_ts(referred_at, "referred_at") > parse_ts(deadline)


def _validate_case(_store: Store, values: Record) -> None:
    if values["severity"] == "high" and not str(values.get("immediate_action") or "").strip():
        raise ValidationError("high severity needs the immediate action taken")


def _validate_action(store: Store, values: Record) -> None:
    case = store.get("safeguarding_cases", int(values["case_id"]))
    if case["status"] == "closed" and "id" not in values:
        raise ConflictError("case is closed; actions cannot be added")
    if parse_ts(str(values["acted_at"])) < parse_ts(str(case["reported_at"])):
        raise ValidationError("action cannot predate the report")


def _validate_bar(_store: Store, values: Record) -> None:
    if not str(values["reason"]).strip():
        raise ValidationError("a bar needs a recorded reason")


CASE_SPEC = Spec(
    table="safeguarding_cases",
    fields=(
        stamp("reported_at"),
        text("reported_by", max_length=60),
        text("subject_ref", max_length=40),
        text("category", choices=CATEGORIES),
        text("severity", choices=SEVERITIES),
        text("immediate_action", max_length=200, required=False, default=""),
        stamp("referral_deadline_at", required=False),
        stamp("referred_at", required=False),
        text("outcome", choices=OUTCOMES, required=False, default=None),
        text("closed_by", max_length=60, required=False, default=""),
        status("open", ("open", "referred", "monitoring", "closed")),
    ),
    transitions={
        "open": ("referred", "monitoring", "closed"),
        "referred": ("monitoring", "closed"),
        "monitoring": ("referred", "closed"),
    },
    validate=_validate_case,
)

ACTION_SPEC = Spec(
    table="safeguarding_actions",
    fields=(
        ref("case_id"),
        stamp("acted_at"),
        text("acted_by", max_length=60),
        text("action", max_length=200),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_action,
)

BAR_SPEC = Spec(
    table="safeguarding_bars",
    fields=(
        text("person_ref", max_length=40),
        stamp("barred_at"),
        text("reason", max_length=200),
        text("barred_by", max_length=60),
        stamp("lifted_at", required=False),
        text("lift_reason", max_length=200, required=False, default=""),
        status("barred", ("barred", "lifted")),
    ),
    transitions={"barred": ("lifted",)},
    validate=_validate_bar,
)

SPECS = {s.table: s for s in (CASE_SPEC, ACTION_SPEC, BAR_SPEC)}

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
    cases = commands.window_rows(ctx.store, "safeguarding_cases", "reported_at", args)
    bars = ctx.store.list("safeguarding_bars")
    return {
        "cases": len(cases),
        "high": commands.count_where(cases, "severity", "high"),
        "open": commands.count_where(cases, "status", "open"),
        "closed": commands.count_where(cases, "status", "closed"),
        "late_referrals": sum(
            1
            for c in cases
            if c.get("referred_at")
            and is_late_referral(str(c["reported_at"]), str(c["severity"]), str(c["referred_at"]))
        ),
        "active_bars": commands.count_where(bars, "status", "barred"),
        "by_category": {name: commands.count_where(cases, "category", name) for name in CATEGORIES},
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
