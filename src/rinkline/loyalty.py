"""Loyalty points: earned in lots, spent oldest-first, never minted.

Rules unique to this slice:
- Points are earned at one per whole hundred cents spent, scaled by
  the member's tier multiplier in basis points and floored, so the
  arithmetic is exact and recomputable from the receipt total.
- Every earn is a lot with its own expiry a year out. Redemption
  consumes lots in expiry order (oldest expiry first), so points
  closest to dying are spent before fresh ones, and a lot's
  remaining balance is the only source of truth for what is left.
- The account balance is a cache of the lots, updated in the same
  transaction as every earn, redeem, and expiry. The summary
  recomputes it from the lots and reports any drift instead of
  trusting the cache.
- Redemption needs a minimum balance and pays out at one cent per
  point against a named reward; partial-point rewards do not exist.
- Tier is earned, not bought: it follows lifetime points earned,
  and dropping a tier never happens because lifetime only grows.
- The catalogue and earn quote are viewer-safe. Joining, earning,
  and redeeming need an operator; the member register, balances,
  expiry sweep, and summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

TIERS = (("gold", 5_000, 15_000), ("silver", 1_000, 12_500), ("bronze", 0, 10_000))
POINT_LIFE_DAYS = 365
MIN_REDEEM_POINTS = 500
SOURCES = ("tickets", "rentals", "concessions", "proshop", "lessons", "passes")
REWARDS = ("free_skate", "free_rental", "sharpening", "guest_pass", "lesson_discount")


def tier_for(lifetime_points: int) -> tuple[str, int]:
    """Tier name and earn multiplier (basis points) for a lifetime."""
    if lifetime_points < 0:
        raise ValidationError("lifetime points must not be negative")
    for name, threshold, multiplier in TIERS:
        if lifetime_points >= threshold:
            return name, multiplier
    return "bronze", 10_000


def points_for_spend(spent_cents: int, lifetime_points: int) -> int:
    """Exact points for a receipt: one per 100 cents, tier-scaled."""
    if spent_cents < 0:
        raise ValidationError("spent_cents must not be negative")
    _name, multiplier = tier_for(lifetime_points)
    return spent_cents // 100 * multiplier // 10_000


def _validate_account(_store: Store, values: Record) -> None:
    if int(values["points_balance"]) < 0:
        raise ValidationError("points_balance must not be negative")
    if int(values["lifetime_points"]) < int(values["points_balance"]):
        raise ValidationError("lifetime points cannot be below the live balance")


def _validate_lot(store: Store, values: Record) -> None:
    account = store.get("loyalty_accounts", int(values["account_id"]))
    if account["status"] != "active" and "id" not in values:
        raise ConflictError(f"loyalty account #{account['id']} is {account['status']}")
    if int(values["points_remaining"]) > int(values["points_earned"]):
        raise ValidationError("points_remaining exceeds the lot's earned points")
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["earned_at"])):
        raise ValidationError("lot expires_at must be after earned_at")


def _validate_redemption(store: Store, values: Record) -> None:
    account = store.get("loyalty_accounts", int(values["account_id"]))
    if int(values["points"]) < MIN_REDEEM_POINTS:
        raise ValidationError(f"redemption needs at least {MIN_REDEEM_POINTS} points")
    if int(values["value_cents"]) != int(values["points"]):
        raise ValidationError("points redeem at exactly one cent each")
    if account["status"] != "active" and "id" not in values:
        raise ConflictError(f"loyalty account #{account['id']} is {account['status']}")


ACCOUNT_SPEC = Spec(
    table="loyalty_accounts",
    fields=(
        text("member_name", max_length=80),
        email("member_email"),
        stamp("joined_at"),
        count("points_balance", maximum=10_000_000, default=0),
        count("lifetime_points", maximum=100_000_000, default=0),
        status("active", ("active", "suspended", "closed")),
    ),
    unique=("member_email",),
    transitions={"active": ("suspended", "closed"), "suspended": ("active", "closed")},
    validate=_validate_account,
)

LOT_SPEC = Spec(
    table="loyalty_lots",
    fields=(
        ref("account_id"),
        stamp("earned_at"),
        stamp("expires_at"),
        count("points_earned", minimum=1, maximum=1_000_000),
        count("points_remaining", maximum=1_000_000),
        text("source", choices=SOURCES),
        money("spent_cents"),
        status("open", ("open", "spent", "expired")),
    ),
    transitions={"open": ("spent", "expired")},
    validate=_validate_lot,
)

REDEMPTION_SPEC = Spec(
    table="loyalty_redemptions",
    fields=(
        ref("account_id"),
        stamp("redeemed_at"),
        count("points", minimum=1, maximum=1_000_000),
        text("reward", choices=REWARDS),
        money("value_cents"),
        count("balance_after", maximum=10_000_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_redemption,
)

SPECS = {spec.table: spec for spec in (ACCOUNT_SPEC, LOT_SPEC, REDEMPTION_SPEC)}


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


COMMANDS = (
    commands.cmd("loyalty catalogue", "Tiers and rewards.", catalogue),
    commands.cmd("loyalty quote", "Points for a receipt.", quote),
    commands.cmd("loyalty join", "Join the loyalty scheme.", join),
    commands.cmd("loyalty earn", "Earn points from a receipt.", earn),
    commands.cmd("loyalty redeem", "Redeem points for a reward.", redeem),
    commands.cmd("loyalty list", "List members (manager).", list_accounts),
    commands.cmd("loyalty balance", "Member balance (manager).", balance),
    commands.cmd("loyalty expire", "Expire old lots (manager).", expire),
    commands.cmd("loyalty summary", "Points summary (manager).", summary),
)
