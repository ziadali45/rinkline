"""Contractors and permits to work: insurance first, then the job.

Rules unique to this slice:
- No permit outlives the contractor's insurance or accreditation:
  the permit window must sit inside both, checked in the write
  transaction, so renewing paperwork late cannot retro-fit a job.
- Hot work (welding, grinding, roofing torches) needs a named fire
  watch and a sixty-minute watch after the work ends; the permit
  records both and cannot close before the watch period elapses.
- Two permits may not run in the same zone at the same time when
  either is hot work or electrical isolation: overlapping quiet
  work (painting beside plumbing) is allowed, overlapping
  ignition or isolation work is not.
- A permit is signed off by name at close, with the actual finish
  explicit; an overrun past the permitted end is recorded as
  overrun minutes rather than quietly editing the window.
- Company contacts and permit supervisors are personal data:
  registers and the permit list need a manager. Opening and
  closing a permit on the day needs an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, ref, stamp, status, text

WORK_KINDS = ("hot_work", "electrical", "plumbing", "roofing", "painting", "refrigeration")
EXCLUSIVE_KINDS = ("hot_work", "electrical")
ZONES = ("plant_room", "roof", "concourse", "rink_side", "changing", "car_park")
FIRE_WATCH_MINUTES = 60
MAX_PERMIT_DAYS = 14


def _validate_company(_store: Store, values: Record) -> None:
    insured_from = parse_ts(str(values["insurance_from"]), "insurance_from")
    insured_to = parse_ts(str(values["insurance_expires_at"]), "insurance_expires_at")
    if insured_to <= insured_from:
        raise ValidationError("insurance must expire after it starts")
    accredited_to = parse_ts(str(values["accreditation_expires_at"]))
    if accredited_to <= insured_from:
        raise ValidationError("accreditation must outlast the insurance start")


def _validate_permit(store: Store, values: Record) -> None:
    company = store.get("contractors", int(values["contractor_id"]))
    if values["status"] == "open" and company["status"] != "approved":
        raise ConflictError(f"contractor {company['name']} is {company['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "permit to work")
    if ends - starts > timedelta(days=MAX_PERMIT_DAYS):
        raise ValidationError(f"one permit runs at most {MAX_PERMIT_DAYS} days")
    if starts < parse_ts(str(company["insurance_from"])):
        raise ConflictError("permit starts before the insurance cover begins")
    if ends > parse_ts(str(company["insurance_expires_at"])):
        raise ConflictError("permit ends after the insurance expires")
    if ends > parse_ts(str(company["accreditation_expires_at"])):
        raise ConflictError("permit ends after the accreditation expires")
    if str(values["kind"]) == "hot_work" and not str(values.get("fire_watch_name") or "").strip():
        raise ValidationError("hot work needs a named fire_watch_name")
    for other in store.list("work_permits", where={"zone": values["zone"]}):
        if other["status"] != "open" or values.get("id") == other["id"]:
            continue
        if str(values["kind"]) not in EXCLUSIVE_KINDS and str(other["kind"]) not in EXCLUSIVE_KINDS:
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end and other_start < ends:
            raise ConflictError(
                f"zone {values['zone']} already has exclusive permit #{other['id']}"
            )


COMPANY_SPEC = Spec(
    table="contractors",
    fields=(
        text("name", max_length=80),
        email("contact_email"),
        text("trade", choices=WORK_KINDS),
        stamp("insurance_from"),
        stamp("insurance_expires_at"),
        stamp("accreditation_expires_at"),
        count("insurance_cover_cents", maximum=10_000_000_00, default=0),
        status("approved", ("approved", "suspended", "removed")),
    ),
    transitions={"approved": ("suspended", "removed"), "suspended": ("approved", "removed")},
    validate=_validate_company,
)

PERMIT_SPEC = Spec(
    table="work_permits",
    fields=(
        ref("contractor_id"),
        text("kind", choices=WORK_KINDS),
        text("zone", choices=ZONES),
        text("supervisor_name", max_length=60),
        text("fire_watch_name", max_length=60, required=False),
        stamp("starts_at"),
        stamp("ends_at"),
        stamp("closed_at", required=False),
        text("signed_off_by", max_length=60, required=False),
        count("overrun_minutes", maximum=100_000, default=0),
        status("open", ("open", "closed", "revoked")),
    ),
    transitions={"open": ("closed", "revoked")},
    validate=_validate_permit,
)

SPECS = {spec.table: spec for spec in (COMPANY_SPEC, PERMIT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Work kinds and permit rules; no companies, viewer-safe."""
    return {
        "work_kinds": list(WORK_KINDS),
        "exclusive_kinds": list(EXCLUSIVE_KINDS),
        "zones": list(ZONES),
        "fire_watch_minutes": FIRE_WATCH_MINUTES,
        "max_permit_days": MAX_PERMIT_DAYS,
    }


add_company = commands.creator(
    "contractors",
    (
        "name",
        "contact_email",
        "trade",
        "insurance_from",
        "insurance_expires_at",
        "accreditation_expires_at",
        "insurance_cover_cents",
    ),
)
list_companies = commands.lister("contractors", order="name", filters=("trade", "status"))
list_permits = commands.lister(
    "work_permits", order="starts_at", filters=("kind", "zone", "status")
)


@commands.options(
    "contractor_id",
    "kind",
    "zone",
    "supervisor_name",
    "fire_watch_name",
    "starts_at",
    "ends_at",
)
def open_permit(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "contractor_id": commands.require_int(args, "contractor_id"),
        "kind": commands.require(args, "kind"),
        "zone": commands.require(args, "zone"),
        "supervisor_name": commands.require(args, "supervisor_name"),
        "starts_at": commands.require(args, "starts_at"),
        "ends_at": commands.require(args, "ends_at"),
    }
    if args.get("fire_watch_name"):
        values["fire_watch_name"] = args["fire_watch_name"]
    return ctx.store.create("work_permits", values)


@commands.options("id", "at", "signed_off_by")
def close_permit(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "work_permits", args, ("open",), "permit #{id} is {status}")
    at = commands.require_date(args, "at")
    signer = commands.require(args, "signed_off_by")
    if at < parse_ts(str(entry["starts_at"])):
        raise ValidationError("permit cannot close before it starts")
    if str(entry["kind"]) == "hot_work":
        watch_until = parse_ts(str(entry["ends_at"])) + timedelta(minutes=FIRE_WATCH_MINUTES)
        if at < watch_until:
            raise ConflictError(
                f"fire watch runs until {watch_until.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            )
    overrun = max(0, round(minutes_between(parse_ts(str(entry["ends_at"])), at)))
    if str(entry["kind"]) == "hot_work":
        overrun = max(0, overrun - FIRE_WATCH_MINUTES)
    return ctx.store.transition(
        "work_permits",
        int(entry["id"]),
        "closed",
        {"closed_at": args["at"], "signed_off_by": signer, "overrun_minutes": overrun},
    )


@commands.options("id", "at")
def revoke(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "work_permits", args, ("open",), "permit #{id} is {status}")
    commands.require_date(args, "at")
    return ctx.store.transition("work_permits", int(entry["id"]), "revoked")


@commands.options("id", "status", "at")
def company_status(ctx: commands.Context, args: commands.Args) -> Record:
    at = commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("approved", "suspended", "removed"):
        raise ValidationError(f"unknown contractor status {target!r}")
    if target != "approved":
        for row in ctx.store.list(
            "work_permits", where={"contractor_id": commands.require_int(args, "id")}
        ):
            if row["status"] == "open" and parse_ts(str(row["ends_at"])) > at:
                raise ConflictError(f"contractor still has open permit #{row['id']}")
    return ctx.store.transition("contractors", commands.require_int(args, "id"), target)


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Insurance or accreditation lapsing within N days (manager)."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    for row in ctx.store.list("contractors", where={"status": "approved"}, order="name"):
        insurance = parse_ts(str(row["insurance_expires_at"]))
        accreditation = parse_ts(str(row["accreditation_expires_at"]))
        soonest = min(insurance, accreditation)
        if at <= soonest <= horizon:
            row["days_left"] = (soonest - at).days
            row["lapsing"] = "insurance" if insurance <= accreditation else "accreditation"
            rows.append(row)
    return rows


@commands.options("at")
def on_site(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open permits covering an explicit instant (manager)."""
    at = commands.require_date(args, "at")
    names = {int(row["id"]): str(row["name"]) for row in ctx.store.list("contractors")}
    rows: list[Record] = []
    for row in ctx.store.list("work_permits", where={"status": "open"}, order="starts_at"):
        if parse_ts(str(row["starts_at"])) <= at < parse_ts(str(row["ends_at"])):
            row["contractor_name"] = names.get(int(row["contractor_id"]), "?")
            rows.append(row)
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "work_permits", "starts_at", args)
    by_kind: dict[str, int] = {}
    for row in rows:
        by_kind[str(row["kind"])] = by_kind.get(str(row["kind"]), 0) + 1
    return {
        "permits": len(rows),
        "by_status": commands.by_status(rows),
        "by_kind": by_kind,
        "overrun_minutes": sum(int(row["overrun_minutes"]) for row in rows),
        "contractors_approved": ctx.store.count("contractors", where={"status": "approved"}),
    }


COMMANDS = (
    commands.cmd("contractors catalogue", "Work kinds and permit rules.", catalogue),
    commands.cmd("contractors add", "Approve a contractor (manager).", add_company),
    commands.cmd("contractors list", "List contractors (manager).", list_companies),
    commands.cmd("contractors permit", "Open a permit to work.", open_permit),
    commands.cmd("contractors permits", "List permits (manager).", list_permits),
    commands.cmd("contractors close", "Sign off and close a permit.", close_permit),
    commands.cmd("contractors revoke", "Revoke an open permit (manager).", revoke),
    commands.cmd("contractors status", "Suspend or remove (manager).", company_status),
    commands.cmd("contractors expiring", "Paperwork lapsing soon (manager).", expiring),
    commands.cmd("contractors on-site", "Permits live at an instant (manager).", on_site),
    commands.cmd("contractors summary", "Permit totals (manager).", summary),
)
