"""Service layer for loyalty: transactional logic over ``loyalty_domain``.

Split from ``loyalty`` so the declarative and transactional half
reads separately from the CLI wiring; ``loyalty`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.loyalty_domain import ACCOUNT_SPEC as ACCOUNT_SPEC
from rinkline.loyalty_domain import LOT_SPEC as LOT_SPEC
from rinkline.loyalty_domain import MIN_REDEEM_POINTS as MIN_REDEEM_POINTS
from rinkline.loyalty_domain import POINT_LIFE_DAYS as POINT_LIFE_DAYS
from rinkline.loyalty_domain import REDEMPTION_SPEC as REDEMPTION_SPEC
from rinkline.loyalty_domain import REWARDS as REWARDS
from rinkline.loyalty_domain import SOURCES as SOURCES
from rinkline.loyalty_domain import SPECS as SPECS
from rinkline.loyalty_domain import TIERS as TIERS
from rinkline.loyalty_domain import _validate_account as _validate_account
from rinkline.loyalty_domain import _validate_lot as _validate_lot
from rinkline.loyalty_domain import _validate_redemption as _validate_redemption
from rinkline.loyalty_domain import points_for_spend as points_for_spend
from rinkline.loyalty_domain import tier_for as tier_for
from rinkline.store import Record


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Tiers, rewards, and point life; viewer-safe."""
    return {
        "tiers": [
            {"name": name, "lifetime_points_at_least": threshold, "earn_basis_points": mult}
            for name, threshold, mult in TIERS
        ],
        "rewards": list(REWARDS),
        "sources": list(SOURCES),
        "point_life_days": POINT_LIFE_DAYS,
        "min_redeem_points": MIN_REDEEM_POINTS,
        "cents_per_point": 1,
    }


join = commands.creator("loyalty_accounts", ("member_name", "member_email", "joined_at"))
list_accounts = commands.lister("loyalty_accounts", order="joined_at", filters=("status",))


@commands.options("spent_cents", "lifetime_points")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Points a receipt would earn at a given lifetime; viewer-safe."""
    spent = commands.require_int(args, "spent_cents")
    lifetime = commands.optional_int(args, "lifetime_points", 0)
    name, _mult = tier_for(lifetime)
    return {"tier": name, "spent_cents": spent, "points": points_for_spend(spent, lifetime)}


def _account(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.get("loyalty_accounts", commands.require_int(args, "account_id"))


@commands.options("account_id", "spent_cents", "source", "earned_at")
def earn(ctx: commands.Context, args: commands.Args) -> Record:
    """Earn one lot of points from a receipt total."""
    account = _account(ctx, args)
    spent = commands.require_int(args, "spent_cents")
    earned_at = commands.require(args, "earned_at")
    points = points_for_spend(spent, int(account["lifetime_points"]))
    if points < 1:
        raise ValidationError(f"{spent} cents earns no points at this tier")
    expires = parse_ts(earned_at, "earned_at") + timedelta(days=POINT_LIFE_DAYS)
    with ctx.store.transaction():
        lot = ctx.store.create(
            "loyalty_lots",
            {
                "account_id": account["id"],
                "earned_at": earned_at,
                "expires_at": format_ts(expires),
                "points_earned": points,
                "points_remaining": points,
                "source": commands.require(args, "source"),
                "spent_cents": spent,
            },
        )
        updated = ctx.store.update(
            "loyalty_accounts",
            int(account["id"]),
            {
                "points_balance": int(account["points_balance"]) + points,
                "lifetime_points": int(account["lifetime_points"]) + points,
            },
        )
    lot["points_balance"] = updated["points_balance"]
    lot["tier"] = tier_for(int(updated["lifetime_points"]))[0]
    return lot


@commands.options("account_id", "points", "reward", "redeemed_at")
def redeem(ctx: commands.Context, args: commands.Args) -> Record:
    """Redeem points oldest-expiry-first against a named reward."""
    account = _account(ctx, args)
    points = commands.require_int(args, "points")
    commands.require_date(args, "redeemed_at")
    if points < MIN_REDEEM_POINTS:
        raise ValidationError(f"redemption needs at least {MIN_REDEEM_POINTS} points")
    if points > int(account["points_balance"]):
        raise ValidationError(
            f"cannot redeem {points} points from a {account['points_balance']} balance"
        )
    lots = [
        lot
        for lot in ctx.store.list(
            "loyalty_lots",
            where={"account_id": account["id"], "status": "open"},
            order="expires_at",
        )
        if int(lot["points_remaining"]) > 0
    ]
    available = sum(int(lot["points_remaining"]) for lot in lots)
    if points > available:
        raise ConflictError(f"lots hold {available} points, balance cache disagrees")
    with ctx.store.transaction():
        left = points
        for lot in lots:
            if left == 0:
                break
            take = min(left, int(lot["points_remaining"]))
            remaining = int(lot["points_remaining"]) - take
            changes: Record = {"points_remaining": remaining}
            if remaining == 0:
                changes["status"] = "spent"
            ctx.store.update("loyalty_lots", int(lot["id"]), changes)
            left -= take
        balance_after = int(account["points_balance"]) - points
        ctx.store.update("loyalty_accounts", int(account["id"]), {"points_balance": balance_after})
        return ctx.store.create(
            "loyalty_redemptions",
            {
                "account_id": account["id"],
                "redeemed_at": args["redeemed_at"],
                "points": points,
                "reward": commands.require(args, "reward"),
                "value_cents": points,
                "balance_after": balance_after,
            },
        )


@commands.options("account_id", "at")
def balance(ctx: commands.Context, args: commands.Args) -> Record:
    """One member's balance, tier, and next expiry (manager)."""
    account = _account(ctx, args)
    at = commands.require_date(args, "at")
    lots = [
        lot
        for lot in ctx.store.list(
            "loyalty_lots",
            where={"account_id": account["id"], "status": "open"},
            order="expires_at",
        )
        if int(lot["points_remaining"]) > 0
    ]
    expiring_soon = sum(
        int(lot["points_remaining"])
        for lot in lots
        if parse_ts(str(lot["expires_at"])) <= at + timedelta(days=30)
    )
    return {
        "member_name": account["member_name"],
        "status": account["status"],
        "tier": tier_for(int(account["lifetime_points"]))[0],
        "points_balance": account["points_balance"],
        "lifetime_points": account["lifetime_points"],
        "open_lots": len(lots),
        "next_expiry_at": lots[0]["expires_at"] if lots else None,
        "expiring_within_30_days": expiring_soon,
    }


@commands.options("at")
def expire(ctx: commands.Context, args: commands.Args) -> Record:
    """Expire lots past their life at an explicit date (manager)."""
    at = commands.require_date(args, "at")
    expired_points = 0
    expired_lots = 0
    with ctx.store.transaction():
        due = ctx.store.list_between(
            "loyalty_lots",
            "expires_at",
            "0001-01-01T00:00:00Z",
            format_ts(at),
            where={"status": "open"},
        )
        for lot in due:
            remaining = int(lot["points_remaining"])
            ctx.store.transition("loyalty_lots", int(lot["id"]), "expired", {"points_remaining": 0})
            if remaining:
                account = ctx.store.get("loyalty_accounts", int(lot["account_id"]))
                ctx.store.update(
                    "loyalty_accounts",
                    int(account["id"]),
                    {"points_balance": int(account["points_balance"]) - remaining},
                )
            expired_points += remaining
            expired_lots += 1
    return {"expired_lots": expired_lots, "expired_points": expired_points}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Points issued, redeemed, outstanding, and cache drift."""
    lots = commands.window_rows(ctx.store, "loyalty_lots", "earned_at", args)
    redemptions = commands.window_rows(ctx.store, "loyalty_redemptions", "redeemed_at", args)
    accounts = ctx.store.list("loyalty_accounts")
    cached = sum(int(row["points_balance"]) for row in accounts)
    in_lots = sum(
        int(row["points_remaining"])
        for row in ctx.store.list("loyalty_lots", where={"status": "open"})
    )
    return {
        "points_issued": sum(int(row["points_earned"]) for row in lots),
        "points_redeemed": sum(
            int(row["points"]) for row in redemptions if row["status"] == "recorded"
        ),
        "redemption_value_cents": sum(
            int(row["value_cents"]) for row in redemptions if row["status"] == "recorded"
        ),
        "outstanding_points": in_lots,
        "balance_cache_drift": cached - in_lots,
        "active_members": sum(1 for row in accounts if row["status"] == "active"),
    }
