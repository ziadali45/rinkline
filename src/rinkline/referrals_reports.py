"""Reports and late services for referrals.

Split from ``referrals`` at the reward seam: codes and
registration stay in the slice module; qualification, reward
redemption and expiry, and the funnel summary live here and
are re-exported by ``referrals`` for existing callers. The
scheme constants live here with the reward arithmetic that
uses them.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record

QUALIFYING_SPEND_CENTS = 2_500
REWARD_LIFE_DAYS = 180
DEFAULT_REWARD_CENTS = 1_000


def reward_expiry(issued_at: str) -> str:
    """Exact expiry instant for a reward issued at a date."""
    return format_ts(parse_ts(issued_at, "issued_at") + timedelta(days=REWARD_LIFE_DAYS))


@commands.options("id", "qualified_at", "first_spend_cents")
def qualify(ctx: commands.Context, args: commands.Args) -> Record:
    """Qualify on first spend and issue both rewards (manager)."""
    entry = commands.get_guarded(ctx, "referrals", args, ("pending",), "referral #{id} is {status}")
    code = ctx.store.get("referral_codes", int(entry["code_id"]))
    spend = commands.require_int(args, "first_spend_cents")
    commands.require_date(args, "qualified_at")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "referrals",
            int(entry["id"]),
            "qualified",
            {"qualified_at": args["qualified_at"], "first_spend_cents": spend},
        )
        rewards = []
        for beneficiary in (code["owner_email"], entry["referred_email"]):
            rewards.append(
                ctx.store.create(
                    "referral_rewards",
                    {
                        "referral_id": entry["id"],
                        "beneficiary_email": beneficiary,
                        "issued_at": args["qualified_at"],
                        "expires_at": reward_expiry(args["qualified_at"]),
                        "amount_cents": code["reward_cents"],
                    },
                )
            )
    done["rewards_issued"] = len(rewards)
    done["reward_cents_each"] = code["reward_cents"]
    return done


@commands.options("id", "at")
def reject(ctx: commands.Context, args: commands.Args) -> Record:
    """Reject a pending referral at an explicit date (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("referrals", commands.require_int(args, "id"), "rejected")


@commands.options("id", "redeemed_at")
def redeem_reward(ctx: commands.Context, args: commands.Args) -> Record:
    """Redeem one whole reward before its expiry (manager)."""
    entry = commands.get_guarded(
        ctx, "referral_rewards", args, ("issued",), "reward #{id} is {status}"
    )
    redeemed = commands.require_date(args, "redeemed_at")
    if redeemed >= parse_ts(str(entry["expires_at"])):
        raise ValidationError("reward has expired")
    return ctx.store.transition(
        "referral_rewards", int(entry["id"]), "redeemed", {"redeemed_at": args["redeemed_at"]}
    )


@commands.options("at")
def expire_rewards(ctx: commands.Context, args: commands.Args) -> Record:
    """Expire unredeemed rewards past their life (manager)."""
    at = commands.require_date(args, "at")
    expired = 0
    breakage = 0
    with ctx.store.transaction():
        due = ctx.store.list_between(
            "referral_rewards",
            "expires_at",
            "0001-01-01T00:00:00Z",
            format_ts(at),
            where={"status": "issued"},
        )
        for reward in due:
            ctx.store.transition("referral_rewards", int(reward["id"]), "expired")
            expired += 1
            breakage += int(reward["amount_cents"])
    return {"expired_rewards": expired, "breakage_cents": breakage}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Referral funnel and reward liability (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    rewards = ctx.store.group_totals(
        "referral_rewards", "status", "amount_cents", choices=("issued", "redeemed", "expired")
    )
    return {
        "referrals": window.count("referrals", "signed_up_at"),
        "qualified": window.count("referrals", "signed_up_at", status="qualified"),
        "pending": window.count("referrals", "signed_up_at", status="pending"),
        "rewards_issued_cents": sum(rewards.values()),
        "rewards_redeemed_cents": rewards["redeemed"],
        "rewards_outstanding_cents": rewards["issued"],
        "breakage_cents": rewards["expired"],
    }
