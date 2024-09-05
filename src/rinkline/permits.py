"""Permits and licences: the paper that lets the rink open.

Rules unique to this slice:
- Expiry is computed, not typed twice. A permit carries its
  validity in whole months; renewal extends from the later of the
  current expiry and the renewal date, so renewing early never
  shortens cover and renewing late never backdates it.
- Month arithmetic clamps to the end of shorter months: a permit
  issued on 31 January for one month expires on 28 February, the
  same rule the issuing authority applies, not 3 March.
- A failed audit suspends the permit in the same transaction that
  records the audit. There is no window where the audit says fail
  and the permit still reads active.
- Expiring and lapsed are computed against an explicit date the
  operator supplies. Nothing here reads the clock, so a report for
  next month's board meeting is the same report tomorrow.
- The permit catalogue is viewer-safe. Recording audits needs an
  operator; adding permits, renewing, suspending, and the fee
  summary need a manager because they change legal standing.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

CATEGORIES = ("occupancy", "music", "food", "alcohol", "plant", "signage", "event", "other")
AUDIT_OUTCOMES = ("pass", "conditional", "fail")
RENEWAL_WARNING_DAYS = 60


def add_months(moment: datetime, months: int) -> datetime:
    """Calendar months later, day clamped to the target month's end."""
    if months < 0:
        raise ValidationError("months must not be negative")
    index = moment.month - 1 + months
    year = moment.year + index // 12
    month = index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def renewed_expiry(current_expires_at: str, renewed_at: str, validity_months: int) -> str:
    """Renewal extends from the later of expiry and renewal date."""
    base = max(parse_ts(current_expires_at), parse_ts(renewed_at, "renewed_at"))
    return format_ts(add_months(base, validity_months))


def days_until(expires_at: str, at: str) -> int:
    """Whole days from an explicit date until expiry, signed."""
    return (parse_ts(expires_at) - parse_ts(at, "at")).days


def _validate_permit(_store: Store, values: Record) -> None:
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["issued_at"])):
        raise ValidationError("permit expires_at must be after issued_at")
    if not 1 <= int(values["validity_months"]) <= 120:
        raise ValidationError("validity_months must be 1-120")


def _validate_renewal(store: Store, values: Record) -> None:
    permit = store.get("permits", int(values["permit_id"]))
    if permit["status"] in ("surrendered",) and "id" not in values:
        raise ConflictError(f"permit {permit['name']} is surrendered")
    if parse_ts(str(values["new_expires_at"])) <= parse_ts(str(values["renewed_at"])):
        raise ValidationError("new_expires_at must be after renewed_at")


def _validate_audit(store: Store, values: Record) -> None:
    permit = store.get("permits", int(values["permit_id"]))
    if permit["status"] == "surrendered" and "id" not in values:
        raise ConflictError(f"permit {permit['name']} is surrendered")
    if values["outcome"] == "pass" and int(values["findings_count"]) > 0:
        raise ValidationError("a passing audit cannot carry open findings")


PERMIT_SPEC = Spec(
    table="permits",
    fields=(
        text("name", max_length=80),
        text("authority", max_length=80),
        text("reference", max_length=40),
        text("category", choices=CATEGORIES),
        stamp("issued_at"),
        stamp("expires_at"),
        count("validity_months", minimum=1, maximum=120),
        money("fee_cents", default=0),
        status("active", ("active", "suspended", "expired", "surrendered")),
    ),
    unique=("reference",),
    transitions={
        "active": ("suspended", "expired", "surrendered"),
        "suspended": ("active", "expired", "surrendered"),
        "expired": ("active", "surrendered"),
    },
    validate=_validate_permit,
)

RENEWAL_SPEC = Spec(
    table="permit_renewals",
    fields=(
        ref("permit_id"),
        stamp("renewed_at"),
        stamp("new_expires_at"),
        money("fee_cents"),
        text("reference", max_length=40),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_renewal,
)

AUDIT_SPEC = Spec(
    table="permit_audits",
    fields=(
        ref("permit_id"),
        stamp("audited_at"),
        text("auditor", max_length=80),
        text("outcome", choices=AUDIT_OUTCOMES),
        count("findings_count", maximum=1_000, default=0),
        stamp("findings_due_at", required=False),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_audit,
)

SPECS = {spec.table: spec for spec in (PERMIT_SPEC, RENEWAL_SPEC, AUDIT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Categories and the renewal warning window; viewer-safe."""
    return {
        "categories": list(CATEGORIES),
        "audit_outcomes": list(AUDIT_OUTCOMES),
        "renewal_warning_days": RENEWAL_WARNING_DAYS,
    }


add_permit = commands.creator(
    "permits",
    (
        "name",
        "authority",
        "reference",
        "category",
        "issued_at",
        "expires_at",
        "validity_months",
        "fee_cents",
    ),
)
list_permits = commands.lister("permits", order="expires_at", filters=("category", "status"))
surrender = commands.transitioner("permits", "surrendered")


@commands.options("id", "renewed_at", "fee_cents", "reference")
def renew(ctx: commands.Context, args: commands.Args) -> Record:
    """Renew a permit, extending expiry by its validity (manager)."""
    permit = ctx.store.get("permits", commands.require_int(args, "id"))
    if permit["status"] == "surrendered":
        raise ConflictError(f"permit {permit['name']} is surrendered")
    renewed_at = commands.require(args, "renewed_at")
    commands.require_date(args, "renewed_at")
    new_expiry = renewed_expiry(
        str(permit["expires_at"]), renewed_at, int(permit["validity_months"])
    )
    fee = commands.require_int(args, "fee_cents")
    if fee < 0:
        raise ValidationError("fee_cents must not be negative")
    with ctx.store.transaction():
        renewal = ctx.store.create(
            "permit_renewals",
            {
                "permit_id": permit["id"],
                "renewed_at": renewed_at,
                "new_expires_at": new_expiry,
                "fee_cents": fee,
                "reference": commands.require(args, "reference"),
            },
        )
        changes: Record = {"expires_at": new_expiry}
        if permit["status"] in ("expired", "suspended"):
            changes["status"] = "active"
        ctx.store.update("permits", int(permit["id"]), changes)
    renewal["permit"] = permit["name"]
    return renewal


@commands.options(
    "permit_id", "audited_at", "auditor", "outcome", "findings_count", "findings_due_at"
)
def audit(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an authority audit; a fail suspends the permit at once."""
    permit = ctx.store.get("permits", commands.require_int(args, "permit_id"))
    commands.require_date(args, "audited_at")
    values: Record = {
        "permit_id": permit["id"],
        "audited_at": args["audited_at"],
        "auditor": commands.require(args, "auditor"),
        "outcome": commands.require(args, "outcome"),
        "findings_count": commands.optional_int(args, "findings_count", 0),
    }
    if args.get("findings_due_at"):
        commands.require_date(args, "findings_due_at")
        values["findings_due_at"] = args["findings_due_at"]
    with ctx.store.transaction():
        entry = ctx.store.create("permit_audits", values)
        if values["outcome"] == "fail" and permit["status"] == "active":
            ctx.store.transition("permits", int(permit["id"]), "suspended")
            entry["permit_suspended"] = True
        else:
            entry["permit_suspended"] = False
    return entry


@commands.options("at", "within_days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Live permits expiring within a horizon of an explicit date."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", RENEWAL_WARNING_DAYS)
    if not 0 <= within <= 730:
        raise ValidationError(f"within_days must be 0-730: {within}")
    rows: list[Record] = []
    horizon = format_ts(at + timedelta(days=within + 1))
    for permit in ctx.store.list_between(
        "permits", "expires_at", format_ts(at), horizon, where={"status": "active"}
    ):
        rows.append(
            {
                "name": permit["name"],
                "category": permit["category"],
                "reference": permit["reference"],
                "expires_at": permit["expires_at"],
                "days_left": days_until(str(permit["expires_at"]), args["at"]),
            }
        )
    return rows


@commands.options("at")
def lapsed(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Permits already past expiry at an explicit date (manager)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for permit in ctx.store.list_between(
        "permits", "expires_at", "0001-01-01T00:00:00Z", format_ts(at)
    ):
        if permit["status"] in ("active", "suspended", "expired"):
            rows.append(
                {
                    "name": permit["name"],
                    "category": permit["category"],
                    "status": permit["status"],
                    "expires_at": permit["expires_at"],
                    "days_lapsed": -days_until(str(permit["expires_at"]), args["at"]),
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Renewal fees and audit outcomes over a window (manager)."""
    renewals = commands.window_rows(ctx.store, "permit_renewals", "renewed_at", args)
    audits = commands.window_rows(ctx.store, "permit_audits", "audited_at", args)
    permits = ctx.store.list("permits")
    return {
        "permits": len(permits),
        "active": sum(1 for row in permits if row["status"] == "active"),
        "suspended": sum(1 for row in permits if row["status"] == "suspended"),
        "renewals": sum(1 for row in renewals if row["status"] == "recorded"),
        "renewal_fees_cents": sum(
            int(row["fee_cents"]) for row in renewals if row["status"] == "recorded"
        ),
        "audits": len(audits),
        "failed_audits": sum(1 for row in audits if row["outcome"] == "fail"),
        "open_findings": sum(
            int(row["findings_count"]) for row in audits if row["status"] == "recorded"
        ),
    }


COMMANDS = (
    commands.cmd("permits catalogue", "Categories and warning window.", catalogue),
    commands.cmd("permits add", "Add a permit (manager).", add_permit),
    commands.cmd("permits list", "List permits (manager).", list_permits),
    commands.cmd("permits renew", "Renew a permit (manager).", renew),
    commands.cmd("permits audit", "Record an authority audit.", audit),
    commands.cmd("permits expiring", "Permits expiring soon.", expiring),
    commands.cmd("permits lapsed", "Permits past expiry (manager).", lapsed),
    commands.cmd("permits surrender", "Surrender a permit (manager).", surrender),
    commands.cmd("permits summary", "Fees and audits summary (manager).", summary),
)
