"""Membership history: renewal ledger, visits, and guest passes.

The memberships slice holds current state; this slice holds the
trail. Rules unique to the trail:
- Every renewal writes a ledger row in the same transaction as
  the membership update (see ``memberships.renew``), recording
  the old and new expiry, the plan, the exact price paid, and
  whether the loyalty price applied, so revenue reconciles.
- A visit is only recorded while the membership state at the
  visit time allows entry (active or grace). Two visits for one
  membership inside two hours are refused as a double scan, and
  the sheet, when named, must exist.
- Guest passes are issued against a live membership, expire 30
  days after issue, and are capped at four issued per membership
  per calendar year. Redeeming needs the pass unexpired and the
  membership still allowing entry at that date; guest names are
  personal data, so pass reads need an operator.
- Usage over a window splits visits by entry type and sums
  renewal revenue from the ledger, both at explicit dates.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.memberships import PLANS, membership_state
from rinkline.store import Field, Record, Spec, Store, flag, money, stamp, status, text

ENTRY_TYPES = ("skate", "lesson", "league", "guest")
GUEST_PASS_VALID_DAYS = 30
GUEST_PASSES_PER_YEAR = 4
DOUBLE_SCAN_MINUTES = 120


def _live_membership(store: Store, membership_id: int, at: str) -> Record:
    membership = store.get("memberships", membership_id)
    state = membership_state(membership, at)
    if state not in ("active", "grace"):
        raise ConflictError(f"membership #{membership_id} is {state} at {at}")
    return membership


def _validate_renewal(store: Store, values: Record) -> None:
    store.get("memberships", int(values["membership_id"]))
    if parse_ts(str(values["new_expires_at"])) <= parse_ts(
        str(values["previous_expires_at"])
    ) and parse_ts(str(values["new_expires_at"])) <= parse_ts(str(values["renewed_at"])):
        raise ValidationError("new_expires_at must run past the renewal date")


RENEWAL_SPEC = Spec(
    table="membership_renewals",
    fields=(
        Field("membership_id", "int", minimum=1, immutable=True),
        stamp("renewed_at"),
        stamp("previous_expires_at"),
        stamp("new_expires_at"),
        text("plan", choices=tuple(PLANS)),
        money("price_cents"),
        flag("loyal"),
        text("recorded_by"),
    ),
    before_create=_validate_renewal,
)


def _validate_visit(store: Store, values: Record) -> None:
    visited = parse_ts(str(values["visited_at"]), "visited_at")
    _live_membership(store, int(values["membership_id"]), str(values["visited_at"]))
    if values.get("sheet_id") is not None:
        store.get("ice_sheets", int(values["sheet_id"]))
    for other in store.list("member_visits", where={"membership_id": values["membership_id"]}):
        if other["status"] != "recorded":
            continue
        gap = abs((visited - parse_ts(str(other["visited_at"]))).total_seconds()) / 60
        if gap < DOUBLE_SCAN_MINUTES:
            raise ConflictError(
                f"visit #{other['id']} is within {DOUBLE_SCAN_MINUTES} minutes; double scan?"
            )


VISIT_SPEC = Spec(
    table="member_visits",
    fields=(
        Field("membership_id", "int", minimum=1, immutable=True),
        stamp("visited_at"),
        Field("sheet_id", "int", required=False, minimum=1),
        text("entry_type", choices=ENTRY_TYPES, default="skate"),
        status("recorded", ("recorded", "voided")),
        text("recorded_by"),
    ),
    transitions={"recorded": ("voided",)},
    before_create=_validate_visit,
)


def _validate_guest_pass(store: Store, values: Record) -> None:
    issued = parse_ts(str(values["issued_at"]), "issued_at")
    _live_membership(store, int(values["membership_id"]), str(values["issued_at"]))
    if not values.get("expires_at"):
        values["expires_at"] = format_ts(issued + timedelta(days=GUEST_PASS_VALID_DAYS))
    same_year = [
        row
        for row in store.list("guest_passes", where={"membership_id": values["membership_id"]})
        if parse_ts(str(row["issued_at"])).year == issued.year and row["status"] != "void"
    ]
    if len(same_year) >= GUEST_PASSES_PER_YEAR:
        raise ValidationError(
            f"guest pass allowance is {GUEST_PASSES_PER_YEAR} per membership per year"
        )


GUEST_PASS_SPEC = Spec(
    table="guest_passes",
    fields=(
        Field("membership_id", "int", minimum=1, immutable=True),
        text("guest_name"),
        stamp("issued_at"),
        stamp("expires_at", required=False),
        status("issued", ("issued", "redeemed", "expired", "void")),
        stamp("redeemed_at", required=False),
    ),
    transitions={"issued": ("redeemed", "expired", "void")},
    before_create=_validate_guest_pass,
)

SPECS = {spec.table: spec for spec in (RENEWAL_SPEC, VISIT_SPEC, GUEST_PASS_SPEC)}

list_renewals = commands.lister(
    "membership_renewals", order="renewed_at", int_filters=("membership_id",)
)
list_visits = commands.lister(
    "member_visits",
    order="visited_at",
    filters=("entry_type", "status"),
    int_filters=("membership_id",),
)
list_guest_passes = commands.lister(
    "guest_passes", order="expires_at", filters=("status",), int_filters=("membership_id",)
)
void_visit = commands.transitioner("member_visits", "voided")
void_guest_pass = commands.transitioner("guest_passes", "void")


@commands.options("membership_id", "visited_at", "sheet_id", "entry_type")
def check_in(ctx: commands.Context, args: commands.Args) -> Record:
    values: dict[str, object] = {
        "membership_id": commands.require_int(args, "membership_id"),
        "visited_at": commands.require(args, "visited_at"),
        "entry_type": args.get("entry_type", "skate"),
        "recorded_by": ctx.actor.name,
    }
    if "sheet_id" in args:
        values["sheet_id"] = commands.require_int(args, "sheet_id")
    return ctx.store.create("member_visits", values)


@commands.options("membership_id", "guest_name", "issued_at")
def issue_guest_pass(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "guest_passes",
        {
            "membership_id": commands.require_int(args, "membership_id"),
            "guest_name": commands.require(args, "guest_name"),
            "issued_at": commands.require(args, "issued_at"),
        },
    )


@commands.options("id", "at")
def redeem_guest_pass(ctx: commands.Context, args: commands.Args) -> Record:
    guest_pass = commands.get_guarded(
        ctx, "guest_passes", args, ("issued",), "guest pass #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(guest_pass["expires_at"])):
        raise ConflictError(f"guest pass expired at {guest_pass['expires_at']}")
    if at < parse_ts(str(guest_pass["issued_at"])):
        raise ValidationError("redemption is before the pass was issued")
    _live_membership(ctx.store, int(guest_pass["membership_id"]), format_ts(at))
    return ctx.store.transition(
        "guest_passes", int(guest_pass["id"]), "redeemed", {"redeemed_at": format_ts(at)}
    )


@commands.options("at")
def expire_guest_passes(ctx: commands.Context, args: commands.Args) -> Record:
    at = commands.require_date(args, "at")
    expired_ids: list[int] = []
    with ctx.store.transaction():
        for guest_pass in ctx.store.list("guest_passes", where={"status": "issued"}):
            if parse_ts(str(guest_pass["expires_at"])) <= at:
                ctx.store.transition("guest_passes", int(guest_pass["id"]), "expired")
                expired_ids.append(int(guest_pass["id"]))
    return {"at": format_ts(at), "expired_ids": expired_ids, "expired": len(expired_ids)}


@commands.options("at", "within_days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Memberships expiring within a window, grace included."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", 30)
    if within < 0:
        raise ValidationError("within_days must not be negative")
    horizon = at + timedelta(days=within)
    rows = []
    for membership in ctx.store.list("memberships", order="expires_at"):
        if membership["status"] == "cancelled":
            continue
        expires = parse_ts(str(membership["expires_at"]))
        if at <= expires <= horizon:
            membership["state"] = membership_state(membership, format_ts(at))
            membership["days_left"] = (expires - at).days
            rows.append(membership)
    return rows


@commands.options("from", "to")
def usage(ctx: commands.Context, args: commands.Args) -> Record:
    """Visits by entry type and renewal revenue over a window."""
    start, end = commands.date_window(args)
    visits = [
        row
        for row in ctx.store.list("member_visits")
        if row["status"] == "recorded" and start <= parse_ts(str(row["visited_at"])) < end
    ]
    by_type: dict[str, int] = {}
    for visit in visits:
        by_type[str(visit["entry_type"])] = by_type.get(str(visit["entry_type"]), 0) + 1
    renewals = [
        row
        for row in ctx.store.list("membership_renewals")
        if start <= parse_ts(str(row["renewed_at"])) < end
    ]
    guests = [
        row
        for row in ctx.store.list("guest_passes")
        if row["status"] == "redeemed"
        and row.get("redeemed_at")
        and start <= parse_ts(str(row["redeemed_at"])) < end
    ]
    return {
        "visits": len(visits),
        "visits_by_entry_type": by_type,
        "unique_members": len({row["membership_id"] for row in visits}),
        "renewals": len(renewals),
        "renewal_revenue_cents": commands.total_cents(renewals, "price_cents"),
        "guest_passes_redeemed": len(guests),
    }


COMMANDS = (
    commands.cmd("memberships renewals", "Renewal ledger rows (manager).", list_renewals),
    commands.cmd("memberships check-in", "Record a member visit.", check_in),
    commands.cmd("memberships visits", "List member visits.", list_visits),
    commands.cmd("memberships void-visit", "Void a recorded visit.", void_visit),
    commands.cmd("memberships expiring", "Memberships expiring within a window.", expiring),
    commands.cmd("memberships usage", "Visits and renewal revenue (manager).", usage),
    commands.cmd("guests issue", "Issue a guest pass against a membership.", issue_guest_pass),
    commands.cmd("guests list", "List guest passes (names sensitive).", list_guest_passes),
    commands.cmd("guests redeem", "Redeem a guest pass.", redeem_guest_pass),
    commands.cmd("guests void", "Void an issued guest pass.", void_guest_pass),
    commands.cmd("guests expire", "Expire guest passes past validity.", expire_guest_passes),
)
