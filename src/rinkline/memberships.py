"""Memberships: plans, expiry, freezing, and renewal.

Rules unique to this slice:
- Plans are fixed lengths in days (monthly 30, quarterly 90, annual
  365, family annual 365 for up to four named members on one record)
  at fixed prices in cents. Expiry is always start + plan days; it is
  computed here, never typed in by the operator.
- Freezing pauses the clock: expiry moves out by the frozen days, at
  most 30 frozen days over the life of one membership, in chunks of
  at least 7 days (a long weekend is not a freeze).
- Renewing before expiry earns a 10% loyalty discount and extends
  from the old expiry, so early renewal never loses paid days.
  Renewing after expiry starts again from the renewal date.
- A 7-day grace period follows expiry: entry is allowed, renewal is
  still at the loyalty price, but the status reads ``grace``.
- Every date-sensitive command takes an explicit ``--at`` date; the
  rules below never read the wall clock.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.commands import (
    Args,
    Command,
    Context,
    creator,
    lister,
    require_int,
    shower,
    transitioner,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, stamp, status, text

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


def _validate_membership(_store: Store, values: Record) -> None:
    days, price = plan_terms(str(values["plan"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    # Expiry and price are derived; whatever the caller sent is replaced
    # on create, but an update (freeze/renew) sets them deliberately, so
    # only fill them when they still hold the placeholder defaults.
    if int(values.get("price_cents") or 0) == 0:
        values["price_cents"] = price
    if not values.get("expires_at"):
        values["expires_at"] = format_ts(starts + timedelta(days=days))


MEMBERSHIP_SPEC = Spec(
    table="memberships",
    fields=(
        text("member_name"),
        text("plan", choices=tuple(PLANS)),
        stamp("starts_at"),
        stamp("expires_at", required=False),
        money("price_cents", default=0),
        status("active", ("active", "cancelled")),
        count("freeze_days_used", maximum=MAX_FREEZE_DAYS, default=0),
        stamp("frozen_until", required=False),
    ),
    status_field="status",
    transitions={"active": ("cancelled",), "cancelled": ()},
    before_create=_validate_membership,
)

SPECS = {MEMBERSHIP_SPEC.table: MEMBERSHIP_SPEC}

add_membership = creator("memberships", ("member_name", "plan", "starts_at"))
list_memberships = lister("memberships", order="expires_at", filters=("plan", "status"))
show_membership = shower("memberships")
cancel_membership = transitioner("memberships", "cancelled")


def plans(_ctx: Context, _args: Args) -> list[Record]:
    return [
        {
            "plan": name,
            "days": days,
            "price_cents": price,
            "loyal_renewal_cents": renewal_price_cents(name, loyal=True),
        }
        for name, (days, price) in sorted(PLANS.items())
    ]


def check(ctx: Context, args: Args) -> Record:
    membership = ctx.store.get("memberships", require_int(args, "id"))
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


def freeze(ctx: Context, args: Args) -> Record:
    membership = ctx.store.get("memberships", require_int(args, "id"))
    days = require_int(args, "days")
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


def renew(ctx: Context, args: Args) -> Record:
    membership = ctx.store.get("memberships", require_int(args, "id"))
    if membership["status"] == "cancelled":
        raise ConflictError("a cancelled membership cannot be renewed")
    at = parse_ts(args.get("at") or str(membership["expires_at"]), "at")
    plan = args.get("plan") or str(membership["plan"])
    days, _price = plan_terms(plan)
    state = membership_state(membership, format_ts(at))
    loyal = state in ("active", "grace", "frozen")
    base = parse_ts(str(membership["expires_at"])) if loyal else at
    return ctx.store.update(
        "memberships",
        int(membership["id"]),
        {
            "plan": plan,
            "expires_at": format_ts(base + timedelta(days=days)),
            "price_cents": renewal_price_cents(plan, loyal),
            "frozen_until": None,
        },
    )


COMMANDS = (
    Command("memberships plans", "Plan lengths and prices in cents.", plans),
    Command(
        "memberships add",
        "Start a membership (expiry computed).",
        add_membership,
        ("member_name", "plan", "starts_at"),
    ),
    Command(
        "memberships list", "List memberships by expiry.", list_memberships, ("plan", "status")
    ),
    Command("memberships show", "Show one membership.", show_membership, ("id",)),
    Command("memberships check", "Entry state at an explicit date.", check, ("id", "at")),
    Command("memberships freeze", "Freeze and push expiry out.", freeze, ("id", "days", "at")),
    Command(
        "memberships renew", "Renew; early renewal is discounted.", renew, ("id", "at", "plan")
    ),
    Command("memberships cancel", "Cancel a membership.", cancel_membership, ("id",)),
)
