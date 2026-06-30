"""Sponsor board reports: occupancy, expiring, and summary.

Split from ``sponsor_boards`` at the read seam; the board
count and position rates live here with the occupancy report
that states them, and ``sponsor_boards`` re-exports every
name for its contract rules and command table.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.permissions import ROLE_RANK
from rinkline.store import Record

BOARD_COUNT = 24
POSITION_MONTHLY_CENTS = {"centre": 45_000, "corner": 30_000, "ends": 25_000}
MIN_TERM_DAYS = 30
MAX_TERM_DAYS = 730
REMOVAL_FEE_PCT = 10
LIVE_STATUSES = ("reserved", "active")


def _strip_email(ctx: commands.Context, row: Record) -> Record:
    if ROLE_RANK[ctx.actor.role] < ROLE_RANK["manager"]:
        row.pop("contact_email", None)
    return row


@commands.options("at")
def occupancy(ctx: commands.Context, args: commands.Args) -> Record:
    """Boards carrying a live sponsor at an explicit date."""
    at = commands.require_date(args, "at")
    taken: dict[int, str] = {}
    # Live contracts that have started by the explicit date are
    # bound in SQL; only the end comparison stays in Python.
    started = ctx.store.list_compared(
        "board_ads",
        "starts_at",
        "<=",
        format_ts(at),
        where={"status": LIVE_STATUSES},
        order="board_number",
    )
    for row in started:
        if at < parse_ts(str(row["ends_at"])):
            taken[int(row["board_number"])] = str(row["sponsor_name"])
    return {
        "boards": BOARD_COUNT,
        "occupied": len(taken),
        "free": BOARD_COUNT - len(taken),
        "occupancy_rate": round(len(taken) / BOARD_COUNT, 4),
        "sponsors_by_board": {str(board): taken[board] for board in sorted(taken)},
    }


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    # Bound below in SQL with the live-status set; the inclusive
    # horizon stays in Python, as before.
    candidates = ctx.store.list_compared(
        "board_ads",
        "ends_at",
        ">=",
        format_ts(at),
        where={"status": LIVE_STATUSES},
        order="ends_at",
    )
    for row in candidates:
        ends = parse_ts(str(row["ends_at"]))
        if ends <= horizon:
            row["days_left"] = (ends - at).days
            rows.append(_strip_email(ctx, row))
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Contract value by position over a start window (manager)."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # Per-position figures aggregate in SQL over the half-open
    # start window with cancelled contracts excluded by status
    # set; no contract rows leave the database.
    live_statuses = ("reserved", "active", "expired")
    positions = tuple(POSITION_MONTHLY_CENTS)
    counts = window.groups("board_ads", "position", positions, "starts_at", status=live_statuses)
    totals = window.totals_by(
        "board_ads", "position", "total_cents", positions, "starts_at", status=live_statuses
    )
    paid = window.totals_by(
        "board_ads", "position", "paid_cents", positions, "starts_at", status=live_statuses
    )
    by_position: dict[str, Record] = {
        position: {
            "contracts": counts[position],
            "total_cents": totals[position],
            "paid_cents": paid[position],
        }
        for position in positions
        if counts[position]
    }
    return {
        "contracts": window.count("board_ads", "starts_at", status=live_statuses),
        "by_position": by_position,
        "booked_cents": window.total("board_ads", "total_cents", "starts_at", status=live_statuses),
        "collected_cents": window.total(
            "board_ads", "paid_cents", "starts_at", status=live_statuses
        ),
    }
