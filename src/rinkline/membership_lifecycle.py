"""Membership lifecycle: entry check, freeze, and renewal.

Split from ``membership_reminders`` so that module keeps renewal
reminder offers; this module owns what happens to a membership
over time. Plan terms and state derivation stay in
``membership_reminders`` and are imported, never copied.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.membership_reminders import (
    MAX_FREEZE_DAYS,
    MIN_FREEZE_DAYS,
    membership_state,
    plan_terms,
    renewal_price_cents,
)
from rinkline.store import Record, Spec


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


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("memberships check", "Entry state at an explicit date.", check),
    commands.cmd("memberships freeze", "Freeze and push expiry out.", freeze),
    commands.cmd("memberships renew", "Renew; early renewal is discounted.", renew),
)
