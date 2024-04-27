"""Membership state changes and renewal reminder offers.

Check, freeze, and renew moved here from ``memberships`` so that
module keeps plans and the register; this module owns what happens
to a membership over time, including chasing its renewal.

Reminder rules unique to this slice:
- A reminder may be sent from 30 days before expiry until 60 days
  after it: earlier is noise, later is a lost member, not a chase.
  The offer discount grows as expiry approaches (0% beyond 14
  days, 5% inside a fortnight, 10% inside a week or in grace,
  15% once properly expired) and the offer itself lives 14 days.
- The same member is not reminded twice inside 7 days, so an
  operator working the due list cannot spam one inbox by accident.
- Converting an offer needs it still live at an explicit date and
  the membership not cancelled; the discounted renewal price for
  the member's plan is computed exactly, in cents, at conversion.
- The due list names members expiring within a horizon who have
  had no reminder in the last 7 days. Names are sensitive, so the
  due list, reminder list, and conversion summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

# plan -> (days, price_cents)
PLANS: dict[str, tuple[int, int]] = {
    "monthly": (30, 4_500),
    "quarterly": (90, 12_000),
    "annual": (365, 39_000),
    "family_annual": (365, 69_000),
}
MAX_FREEZE_DAYS = 30
MIN_FREEZE_DAYS = 7
GRACE_DAYS = 7
LOYALTY_DISCOUNT = 0.10

REMINDER_EARLIEST_DAYS = 30
REMINDER_LATEST_DAYS = 60
REMINDER_COOLDOWN_DAYS = 7
OFFER_VALID_DAYS = 14
CHANNELS = ("email", "sms", "post", "in_person")


def plan_terms(plan: str) -> tuple[int, int]:
    try:
        return PLANS[plan]
    except KeyError:
        raise ValidationError(f"unknown membership plan {plan!r}") from None


def expiry_for(plan: str, starts_at: str) -> str:
    days, _price = plan_terms(plan)
    return format_ts(parse_ts(starts_at, "starts_at") + timedelta(days=days))


def renewal_price_cents(plan: str, loyal: bool) -> int:
    _days, price = plan_terms(plan)
    return round(price * (1 - LOYALTY_DISCOUNT)) if loyal else price


def membership_state(membership: Record, at: str) -> str:
    """State at an explicit date: active, frozen, grace, expired, cancelled."""
    if membership["status"] == "cancelled":
        return "cancelled"
    moment = parse_ts(at, "at")
    frozen_until = membership.get("frozen_until")
    if frozen_until and moment < parse_ts(str(frozen_until)):
        return "frozen"
    expires = parse_ts(str(membership["expires_at"]))
    if moment < expires:
        return "active"
    if moment < expires + timedelta(days=GRACE_DAYS):
        return "grace"
    return "expired"


def discount_pct_for(days_to_expiry: int) -> int:
    """Offer discount by whole days until expiry (negative: expired)."""
    if days_to_expiry > 14:
        return 0
    if days_to_expiry > 7:
        return 5
    if days_to_expiry >= -GRACE_DAYS:
        return 10
    return 15


def _validate_reminder(store: Store, values: Record) -> None:
    membership = store.get("memberships", int(values["membership_id"]))
    if membership["status"] == "cancelled":
        raise ConflictError("a cancelled membership gets no renewal reminder")
    sent = parse_ts(str(values["sent_at"]), "sent_at")
    expires = parse_ts(str(membership["expires_at"]))
    if sent < expires - timedelta(days=REMINDER_EARLIEST_DAYS):
        raise ValidationError(
            f"reminders open {REMINDER_EARLIEST_DAYS} days before expiry "
            f"({format_ts(expires - timedelta(days=REMINDER_EARLIEST_DAYS))})"
        )
    if sent > expires + timedelta(days=REMINDER_LATEST_DAYS):
        raise ValidationError(
            f"member expired over {REMINDER_LATEST_DAYS} days ago; win-back window closed"
        )
    for other in store.list("renewal_reminders", where={"membership_id": membership["id"]}):
        if other["id"] == values.get("id") or other["status"] == "expired":
            continue
        gap = abs((sent - parse_ts(str(other["sent_at"]))).days)
        if gap < REMINDER_COOLDOWN_DAYS:
            raise ConflictError(
                f"member was reminded on {other['sent_at']}; "
                f"cooldown is {REMINDER_COOLDOWN_DAYS} days"
            )
    days_to_expiry = (expires - sent).days
    values["discount_pct"] = discount_pct_for(days_to_expiry)
    values["offer_expires_at"] = format_ts(sent + timedelta(days=OFFER_VALID_DAYS))


REMINDER_SPEC = Spec(
    table="renewal_reminders",
    fields=(
        ref("membership_id"),
        stamp("sent_at"),
        text("channel", choices=CHANNELS, default="email"),
        count("discount_pct", maximum=50, default=0),
        stamp("offer_expires_at", required=False),
        status("sent", ("sent", "converted", "expired")),
        stamp("converted_at", required=False),
        text("recorded_by"),
    ),
    transitions={"sent": ("converted", "expired")},
    before_create=_validate_reminder,
)

SPECS = {REMINDER_SPEC.table: REMINDER_SPEC}

list_reminders = commands.lister(
    "renewal_reminders",
    order="sent_at",
    filters=("channel", "status"),
    int_filters=("membership_id",),
)


@commands.options("membership_id", "sent_at", "channel")
def send_reminder(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a reminder; discount and offer expiry are computed."""
    reminder = ctx.store.create(
        "renewal_reminders",
        {
            "membership_id": commands.require_int(args, "membership_id"),
            "sent_at": commands.require(args, "sent_at"),
            "channel": args.get("channel", "email"),
            "recorded_by": ctx.actor.name,
        },
    )
    membership = ctx.store.get("memberships", int(reminder["membership_id"]))
    reminder["member_name"] = membership["member_name"]
    reminder["membership_expires_at"] = membership["expires_at"]
    return reminder


@commands.options("at", "within_days")
def reminders_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Members expiring within a horizon, not reminded this week."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", 14)
    if not 0 <= within <= REMINDER_EARLIEST_DAYS:
        raise ValidationError(f"within_days must be 0-{REMINDER_EARLIEST_DAYS}: {within}")
    rows: list[Record] = []
    for membership in ctx.store.list("memberships", order="expires_at"):
        if membership["status"] == "cancelled":
            continue
        expires = parse_ts(str(membership["expires_at"]))
        if not at - timedelta(days=REMINDER_LATEST_DAYS) <= expires <= at + timedelta(days=within):
            continue
        recent = [
            row
            for row in ctx.store.list(
                "renewal_reminders", where={"membership_id": membership["id"]}
            )
            if abs((at - parse_ts(str(row["sent_at"]))).days) < REMINDER_COOLDOWN_DAYS
        ]
        if recent:
            continue
        membership["days_to_expiry"] = (expires - at).days
        membership["discount_pct"] = discount_pct_for((expires - at).days)
        membership["state"] = membership_state(membership, format_ts(at))
        rows.append(membership)
    return rows


@commands.options("id", "at")
def convert_reminder(ctx: commands.Context, args: commands.Args) -> Record:
    """Convert a live offer; exact discounted renewal price returned."""
    reminder = commands.get_guarded(
        ctx, "renewal_reminders", args, ("sent",), "reminder #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at > parse_ts(str(reminder["offer_expires_at"])):
        raise ConflictError(f"offer expired at {reminder['offer_expires_at']}")
    membership = ctx.store.get("memberships", int(reminder["membership_id"]))
    if membership["status"] == "cancelled":
        raise ConflictError("a cancelled membership cannot convert a reminder")
    _days, price = plan_terms(str(membership["plan"]))
    discounted = round(price * (100 - int(reminder["discount_pct"])) / 100)
    done = ctx.store.transition(
        "renewal_reminders", int(reminder["id"]), "converted", {"converted_at": format_ts(at)}
    )
    done["member_name"] = membership["member_name"]
    done["plan"] = membership["plan"]
    done["renewal_price_cents"] = discounted
    done["saving_cents"] = price - discounted
    return done


@commands.options("at")
def expire_reminders(ctx: commands.Context, args: commands.Args) -> Record:
    at = commands.require_date(args, "at")
    expired_ids: list[int] = []
    with ctx.store.transaction():
        for reminder in ctx.store.list("renewal_reminders", order="sent_at"):
            if reminder["status"] != "sent":
                continue
            if parse_ts(str(reminder["offer_expires_at"])) < at:
                ctx.store.transition("renewal_reminders", int(reminder["id"]), "expired")
                expired_ids.append(int(reminder["id"]))
    return {"at": format_ts(at), "expired_ids": expired_ids, "expired": len(expired_ids)}


@commands.options("from", "to")
def reminder_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Reminder conversion over an explicit sent window (manager)."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("renewal_reminders", order="sent_at")
        if start <= parse_ts(str(row["sent_at"])) < end
    ]
    converted = [row for row in rows if row["status"] == "converted"]
    by_channel: dict[str, Record] = {}
    for row in rows:
        bucket = by_channel.setdefault(str(row["channel"]), {"sent": 0, "converted": 0})
        bucket["sent"] += 1
        if row["status"] == "converted":
            bucket["converted"] += 1
    return {
        "sent": len(rows),
        "converted": len(converted),
        "conversion_rate": round(len(converted) / len(rows), 4) if rows else None,
        "by_channel": by_channel,
        "average_discount_pct": (
            round(sum(int(row["discount_pct"]) for row in rows) / len(rows), 2) if rows else None
        ),
    }


@commands.options("id", "at")
def check(ctx: commands.Context, args: commands.Args) -> Record:
    membership = ctx.store.get("memberships", commands.require_int(args, "id"))
    at = args.get("at") or str(membership["starts_at"])
    state = membership_state(membership, at)
    return {
        "id": membership["id"],
        "member_name": membership["member_name"],
        "plan": membership["plan"],
        "state": state,
        "entry_allowed": state in ("active", "grace"),
        "expires_at": membership["expires_at"],
        "checked_at": format_ts(parse_ts(at, "at")),
    }


@commands.options("id", "days", "at")
def freeze(ctx: commands.Context, args: commands.Args) -> Record:
    membership = ctx.store.get("memberships", commands.require_int(args, "id"))
    days = commands.require_int(args, "days")
    at = parse_ts(args.get("at") or str(membership["starts_at"]), "at")
    if membership_state(membership, format_ts(at)) != "active":
        raise ConflictError("only an active membership can be frozen")
    if days < MIN_FREEZE_DAYS:
        raise ValidationError(f"a freeze runs at least {MIN_FREEZE_DAYS} days")
    used = int(membership["freeze_days_used"])
    if used + days > MAX_FREEZE_DAYS:
        raise ValidationError(f"freeze allowance is {MAX_FREEZE_DAYS} days; {used} already used")
    return ctx.store.update(
        "memberships",
        int(membership["id"]),
        {
            "freeze_days_used": used + days,
            "frozen_until": format_ts(at + timedelta(days=days)),
            "expires_at": format_ts(parse_ts(str(membership["expires_at"])) + timedelta(days=days)),
        },
    )


@commands.options("id", "at", "plan")
def renew(ctx: commands.Context, args: commands.Args) -> Record:
    """Renew and write the ledger row in the same transaction.

    The ledger (``membership_renewals``, owned by the history
    slice) records old and new expiry, plan, exact price, and
    whether the loyalty price applied, so renewal revenue can be
    reconciled without trusting the membership row's current state.
    """
    membership = ctx.store.get("memberships", commands.require_int(args, "id"))
    if membership["status"] == "cancelled":
        raise ConflictError("a cancelled membership cannot be renewed")
    at = parse_ts(args.get("at") or str(membership["expires_at"]), "at")
    plan = args.get("plan") or str(membership["plan"])
    days, _price = plan_terms(plan)
    state = membership_state(membership, format_ts(at))
    loyal = state in ("active", "grace", "frozen")
    base = parse_ts(str(membership["expires_at"])) if loyal else at
    new_expiry = format_ts(base + timedelta(days=days))
    price = renewal_price_cents(plan, loyal)
    with ctx.store.transaction():
        renewed = ctx.store.update(
            "memberships",
            int(membership["id"]),
            {
                "plan": plan,
                "expires_at": new_expiry,
                "price_cents": price,
                "frozen_until": None,
            },
        )
        ledger = ctx.store.create(
            "membership_renewals",
            {
                "membership_id": membership["id"],
                "renewed_at": format_ts(at),
                "previous_expires_at": membership["expires_at"],
                "new_expires_at": new_expiry,
                "plan": plan,
                "price_cents": price,
                "loyal": loyal,
                "recorded_by": ctx.actor.name,
            },
        )
    renewed["renewal_id"] = ledger["id"]
    renewed["loyal"] = loyal
    return renewed


COMMANDS = (
    commands.cmd("memberships check", "Entry state at an explicit date.", check),
    commands.cmd("memberships freeze", "Freeze and push expiry out.", freeze),
    commands.cmd("memberships renew", "Renew; early renewal is discounted.", renew),
    commands.cmd("memberships reminder-send", "Send a renewal reminder offer.", send_reminder),
    commands.cmd("memberships reminders-due", "Members due a reminder (manager).", reminders_due),
    commands.cmd("memberships reminders", "List renewal reminders (manager).", list_reminders),
    commands.cmd(
        "memberships reminder-convert", "Convert a live reminder offer.", convert_reminder
    ),
    commands.cmd("memberships reminder-expire", "Expire stale reminder offers.", expire_reminders),
    commands.cmd(
        "memberships reminder-summary", "Reminder conversion over a window.", reminder_summary
    ),
)
