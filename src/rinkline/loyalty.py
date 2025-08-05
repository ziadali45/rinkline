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

from rinkline import commands
from rinkline.loyalty_services import (
    ACCOUNT_SPEC,
    LOT_SPEC,
    MIN_REDEEM_POINTS,
    POINT_LIFE_DAYS,
    REDEMPTION_SPEC,
    REWARDS,
    SOURCES,
    SPECS,
    TIERS,
    balance,
    catalogue,
    earn,
    expire,
    join,
    list_accounts,
    points_for_spend,
    quote,
    redeem,
    summary,
    tier_for,
)

__all__ = (
    "ACCOUNT_SPEC",
    "COMMANDS",
    "LOT_SPEC",
    "MIN_REDEEM_POINTS",
    "POINT_LIFE_DAYS",
    "REDEMPTION_SPEC",
    "REWARDS",
    "SOURCES",
    "SPECS",
    "TIERS",
    "balance",
    "catalogue",
    "earn",
    "expire",
    "join",
    "list_accounts",
    "points_for_spend",
    "quote",
    "redeem",
    "summary",
    "tier_for",
)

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
