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

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.membership_reminders import (
    MAX_FREEZE_DAYS,
    PLANS,
    check,
    expiry_for,
    freeze,
    membership_state,
    plan_terms,
    renew,
    renewal_price_cents,
)
from rinkline.store import Record, Spec, Store, count, money, stamp, status, text

__all__ = [
    "PLANS",
    "check",
    "expiry_for",
    "freeze",
    "membership_state",
    "plan_terms",
    "renew",
    "renewal_price_cents",
]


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
    transitions={"active": ("cancelled",)},
    before_create=_validate_membership,
)

SPECS = {MEMBERSHIP_SPEC.table: MEMBERSHIP_SPEC}

add_membership = commands.creator("memberships", ("member_name", "plan", "starts_at"))
list_memberships = commands.lister("memberships", order="expires_at", filters=("plan", "status"))
show_membership = commands.shower("memberships")
cancel_membership = commands.transitioner("memberships", "cancelled")


@commands.options()
def plans(_ctx: commands.Context, _args: commands.Args) -> list[Record]:
    return [
        {
            "plan": name,
            "days": days,
            "price_cents": price,
            "loyal_renewal_cents": renewal_price_cents(name, loyal=True),
        }
        for name, (days, price) in sorted(PLANS.items())
    ]


COMMANDS = (
    commands.cmd("memberships plans", "Plan lengths and prices in cents.", plans),
    commands.cmd("memberships add", "Start a membership (expiry computed).", add_membership),
    commands.cmd("memberships list", "List memberships by expiry.", list_memberships),
    commands.cmd("memberships show", "Show one membership.", show_membership),
    commands.cmd("memberships cancel", "Cancel a membership.", cancel_membership),
)
