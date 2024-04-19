"""Certification lifecycle checks and coach continuing education.

Verify, expire, expiring, and the clearance check moved here from
``certifications`` so that module keeps the register; this module
owns whether a coach is currently cleared and still learning.

Education rules unique to this slice:
- A course carries 1-40 credits, recorded against one coach with
  its provider and completion date. The same coach cannot record
  the same course on the same date twice, however it is spelled.
- Recording is not verifying, exactly as with certificates: a
  manager verifies against the course certificate, stamping who
  and when, and only verified credits count toward compliance.
- Compliance is 20 verified credits completed in the 365 days
  before an explicit date. Older credits age out of the window,
  so a coach who stops learning drifts out of compliance visibly
  instead of coasting on a course from years ago.
- The compliance answer names credits held, credits missing, and
  the oldest credit still counting, so the coach knows what to
  book next. Course records are manager-read; the compliance
  answer itself is operator-safe.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

# kind -> validity in days from issue
VALIDITY_DAYS: dict[str, int] = {
    "coaching_level": 1_095,
    "first_aid": 730,
    "safeguarding": 1_095,
    "concussion": 365,
    "background_check": 730,
}
REQUIRED_KINDS = tuple(VALIDITY_DAYS)
LIVE_STATUSES = ("recorded", "verified", "suspended")

REQUIRED_CREDITS = 20
CREDIT_WINDOW_DAYS = 365
MAX_COURSE_CREDITS = 40


def is_current(certificate: Record, at: str) -> bool:
    moment = parse_ts(at, "at")
    return (
        certificate["status"] == "verified"
        and parse_ts(str(certificate["issued_at"])) <= moment
        and moment < parse_ts(str(certificate["expires_at"]))
    )


def _validate_education(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    course = str(values["course_name"]).strip().lower()
    completed = parse_ts(str(values["completed_at"]), "completed_at")
    for other in store.list("coach_education", where={"coach_id": coach["id"]}):
        if other["id"] == values.get("id"):
            continue
        same_course = str(other["course_name"]).strip().lower() == course
        same_day = parse_ts(str(other["completed_at"])).date() == completed.date()
        if same_course and same_day:
            raise ConflictError(
                f"coach already recorded {values['course_name']!r} on {completed.date()}"
            )


EDUCATION_SPEC = Spec(
    table="coach_education",
    fields=(
        ref("coach_id"),
        text("course_name", 120),
        text("provider", 120),
        count("credits", minimum=1, maximum=MAX_COURSE_CREDITS),
        stamp("completed_at"),
        text("certificate_ref", 60, required=False, default=""),
        status("recorded", ("recorded", "verified", "rejected")),
        text("verified_by", required=False),
        stamp("verified_at", required=False),
    ),
    transitions={"recorded": ("verified", "rejected")},
    before_create=_validate_education,
)

SPECS = {EDUCATION_SPEC.table: EDUCATION_SPEC}

record_education = commands.creator(
    "coach_education",
    ("coach_id", "course_name", "provider", "credits", "completed_at", "certificate_ref"),
)
list_education = commands.lister(
    "coach_education", order="completed_at", filters=("status",), int_filters=("coach_id",)
)


@commands.options("id", "at")
def verify_education(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "coach_education", args, ("recorded",), "education record #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["completed_at"])):
        raise ValidationError("verification is before the course was completed")
    return ctx.store.transition(
        "coach_education",
        int(entry["id"]),
        "verified",
        {"verified_by": ctx.actor.name, "verified_at": format_ts(at)},
    )


@commands.options("id")
def reject_education(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "coach_education", args, ("recorded",), "education record #{id} is {status}"
    )
    return ctx.store.transition("coach_education", int(entry["id"]), "rejected")


def credits_in_window(store: Store, coach_id: int, at: str) -> tuple[int, str | None]:
    """Verified credits in the window before ``at``, oldest counting."""
    moment = parse_ts(at, "at")
    window_start = moment - timedelta(days=CREDIT_WINDOW_DAYS)
    total = 0
    oldest: str | None = None
    for row in store.list("coach_education", where={"coach_id": coach_id}, order="completed_at"):
        if row["status"] != "verified":
            continue
        completed = parse_ts(str(row["completed_at"]))
        if window_start < completed <= moment:
            total += int(row["credits"])
            if oldest is None:
                oldest = str(row["completed_at"])
    return total, oldest


@commands.options("coach_id", "at")
def education_compliance(ctx: commands.Context, args: commands.Args) -> Record:
    coach = ctx.store.get("coaches", commands.require_int(args, "coach_id"))
    at = commands.require(args, "at")
    parse_ts(at, "at")
    credits, oldest = credits_in_window(ctx.store, int(coach["id"]), at)
    pending = sum(
        int(row["credits"])
        for row in ctx.store.list("coach_education", where={"coach_id": coach["id"]})
        if row["status"] == "recorded"
    )
    return {
        "coach_id": coach["id"],
        "coach_name": coach["name"],
        "at": format_ts(parse_ts(at, "at")),
        "required_credits": REQUIRED_CREDITS,
        "window_days": CREDIT_WINDOW_DAYS,
        "verified_credits": credits,
        "pending_credits": pending,
        "credits_missing": max(0, REQUIRED_CREDITS - credits),
        "compliant": credits >= REQUIRED_CREDITS,
        "oldest_counting_at": oldest,
    }


@commands.options("at")
def education_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Compliance across every coach at an explicit date (manager)."""
    at = commands.require(args, "at")
    parse_ts(at, "at")
    rows: list[Record] = []
    for coach in ctx.store.list("coaches", order="name"):
        credits, _oldest = credits_in_window(ctx.store, int(coach["id"]), at)
        rows.append(
            {
                "coach_id": coach["id"],
                "coach_name": coach["name"],
                "verified_credits": credits,
                "compliant": credits >= REQUIRED_CREDITS,
            }
        )
    compliant = sum(1 for row in rows if row["compliant"])
    return {
        "at": format_ts(parse_ts(at, "at")),
        "coaches": len(rows),
        "compliant": compliant,
        "non_compliant": len(rows) - compliant,
        "rows": rows,
    }


@commands.options("id", "at")
def verify(ctx: commands.Context, args: commands.Args) -> Record:
    """Verify against the physical certificate, inside its window."""
    certificate = commands.get_guarded(
        ctx, "coach_certifications", args, ("recorded",), "certificate #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(certificate["issued_at"])):
        raise ValidationError("verification is before the certificate was issued")
    if at >= parse_ts(str(certificate["expires_at"])):
        raise ConflictError(f"certificate expired at {certificate['expires_at']}")
    return ctx.store.transition(
        "coach_certifications",
        int(certificate["id"]),
        "verified",
        {"verified_by": ctx.actor.name, "verified_at": format_ts(at)},
    )


@commands.options("at")
def expire(ctx: commands.Context, args: commands.Args) -> Record:
    """Sweep live certificates past expiry as of an explicit date."""
    at = commands.require_date(args, "at")
    expired_ids: list[int] = []
    with ctx.store.transaction():
        for certificate in ctx.store.list("coach_certifications", order="expires_at"):
            if certificate["status"] not in LIVE_STATUSES:
                continue
            if parse_ts(str(certificate["expires_at"])) <= at:
                ctx.store.transition("coach_certifications", int(certificate["id"]), "expired")
                expired_ids.append(int(certificate["id"]))
    return {"at": format_ts(at), "expired_ids": expired_ids, "expired": len(expired_ids)}


@commands.options("at", "within_days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Live certificates expiring within a window from an explicit date."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", 60)
    if within < 0:
        raise ValidationError("within_days must not be negative")
    horizon = at + timedelta(days=within)
    rows = []
    for certificate in ctx.store.list("coach_certifications", order="expires_at"):
        if certificate["status"] not in LIVE_STATUSES:
            continue
        expires = parse_ts(str(certificate["expires_at"]))
        if at <= expires <= horizon:
            certificate["days_left"] = (expires - at).days
            rows.append(certificate)
    return rows


@commands.options("coach_id", "at")
def coach_status(ctx: commands.Context, args: commands.Args) -> Record:
    """Clearance answer at a date, naming every missing or stale kind."""
    coach = ctx.store.get("coaches", commands.require_int(args, "coach_id"))
    at = commands.require(args, "at")
    parse_ts(at, "at")
    held = ctx.store.list("coach_certifications", where={"coach_id": coach["id"]})
    current: dict[str, Record] = {}
    for certificate in held:
        if is_current(certificate, at):
            kind = str(certificate["kind"])
            if kind not in current or str(certificate["expires_at"]) > str(
                current[kind]["expires_at"]
            ):
                current[kind] = certificate
    missing = [kind for kind in REQUIRED_KINDS if kind not in current]
    coaching = current.get("coaching_level")
    level_ok = coaching is not None and int(coaching["level"]) >= int(coach["certified_level"])
    return {
        "coach_id": coach["id"],
        "coach_name": coach["name"],
        "at": format_ts(parse_ts(at, "at")),
        "cleared": not missing and level_ok,
        "missing_or_stale": missing,
        "certified_level": coach["certified_level"],
        "verified_coaching_level": int(coaching["level"]) if coaching else None,
        "expires_at_by_kind": {
            kind: current[kind]["expires_at"] for kind in REQUIRED_KINDS if kind in current
        },
    }


COMMANDS = (
    commands.cmd("certifications verify", "Verify a recorded certificate.", verify),
    commands.cmd("certifications expire", "Expire certificates past validity.", expire),
    commands.cmd("certifications expiring", "Certificates expiring within a window.", expiring),
    commands.cmd("certifications coach-status", "Clearance check for one coach.", coach_status),
    commands.cmd(
        "certifications education-record",
        "Record a continuing-education course.",
        record_education,
    ),
    commands.cmd(
        "certifications education-list", "List education records (manager).", list_education
    ),
    commands.cmd(
        "certifications education-verify", "Verify an education record.", verify_education
    ),
    commands.cmd(
        "certifications education-reject", "Reject an education record.", reject_education
    ),
    commands.cmd(
        "certifications education-compliance",
        "Credit compliance for one coach.",
        education_compliance,
    ),
    commands.cmd(
        "certifications education-summary",
        "Compliance across coaches (manager).",
        education_summary,
    ),
)
