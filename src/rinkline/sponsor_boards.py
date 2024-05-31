"""Sponsor boards: rink-side advertising contracts and occupancy.

Rules unique to this slice:
- Boards are numbered 1-24 around the rink and price by position
  per month in exact cents (centre 45000, corner 30000, ends
  25000). A contract totals pro-rata by whole days over a 30-day
  month, rounded to the cent; the operator never types a price.
- One board, one sponsor at a time: live contracts on the same
  board may not overlap, back-to-back contracts may. Terms run
  30 to 730 days, because a board sold for a weekend is a poster.
- Renewal starts the day the old contract ends, at the position
  rate then in force, and may not collide with another booking.
- Cancelling before the start refunds everything paid; cancelling
  mid-term refunds the unused whole days minus a 10% removal fee,
  floored at zero and never more than was paid.
- Sponsor names are literally on the wall, so occupancy and the
  board list are viewer-safe with contact emails stripped; the
  money summary and contract reads with emails need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, overlaps, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.permissions import ROLE_RANK
from rinkline.store import Record, Spec, Store, count, email, money, stamp, status, text

BOARD_COUNT = 24
POSITION_MONTHLY_CENTS = {"centre": 45_000, "corner": 30_000, "ends": 25_000}
MIN_TERM_DAYS = 30
MAX_TERM_DAYS = 730
REMOVAL_FEE_PCT = 10
LIVE_STATUSES = ("reserved", "active")


def contract_total_cents(position: str, starts_at: str, ends_at: str) -> tuple[int, int, int]:
    """Return (monthly_cents, total_cents, whole_days)."""
    try:
        monthly = POSITION_MONTHLY_CENTS[position]
    except KeyError:
        positions = ", ".join(sorted(POSITION_MONTHLY_CENTS))
        raise ValidationError(f"position must be one of {positions}: {position!r}") from None
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "board contract")
    days = (ends - starts).days
    if not MIN_TERM_DAYS <= days <= MAX_TERM_DAYS:
        raise ValidationError(f"board term must be {MIN_TERM_DAYS}-{MAX_TERM_DAYS} days: {days}")
    return monthly, round(monthly * days / 30), days


def cancel_refund_cents(contract: Record, cancelled_at: str) -> int:
    """Refund for cancelling at an explicit date, exact cents."""
    paid = int(contract["paid_cents"])
    starts = parse_ts(str(contract["starts_at"]))
    ends = parse_ts(str(contract["ends_at"]))
    cancelled = parse_ts(cancelled_at, "cancelled_at")
    if cancelled <= starts:
        return paid
    if cancelled >= ends:
        return 0
    total_days = (ends - starts).days
    unused_days = (ends - cancelled).days
    unused_value = int(contract["total_cents"]) * unused_days // total_days
    refund = unused_value * (100 - REMOVAL_FEE_PCT) // 100
    return min(paid, refund)


def _validate_contract(store: Store, values: Record) -> None:
    monthly, total, _days = contract_total_cents(
        str(values["position"]), str(values["starts_at"]), str(values["ends_at"])
    )
    values["monthly_cents"] = monthly
    values["total_cents"] = total
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for row in store.list("board_ads", where={"board_number": values["board_number"]}):
        if row["status"] not in LIVE_STATUSES or row["id"] == values.get("id"):
            continue
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"]))):
            raise ConflictError(
                f"board {values['board_number']} already carries {row['sponsor_name']!r} "
                f"until {row['ends_at']}"
            )
    if int(values["paid_cents"]) > total:
        raise ValidationError("paid_cents may not pass the contract total")


AD_SPEC = Spec(
    table="board_ads",
    fields=(
        count("board_number", minimum=1, maximum=BOARD_COUNT),
        text("sponsor_name"),
        email(),
        text("position", choices=tuple(POSITION_MONTHLY_CENTS)),
        stamp("starts_at"),
        stamp("ends_at"),
        money("monthly_cents", default=0),
        money("total_cents", default=0),
        money("paid_cents", default=0),
        status("reserved", ("reserved", "active", "expired", "cancelled")),
    ),
    transitions={
        "reserved": ("active", "cancelled"),
        "active": ("expired", "cancelled"),
    },
    before_create=_validate_contract,
)

SPECS = {AD_SPEC.table: AD_SPEC}


def _strip_email(ctx: commands.Context, row: Record) -> Record:
    if ROLE_RANK[ctx.actor.role] < ROLE_RANK["manager"]:
        row.pop("contact_email", None)
    return row


@commands.options("position", "starts_at", "ends_at")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    monthly, total, days = contract_total_cents(
        commands.require(args, "position"),
        commands.require(args, "starts_at"),
        commands.require(args, "ends_at"),
    )
    return {"monthly_cents": monthly, "days": days, "total_cents": total}


@commands.options(
    "board_number", "sponsor_name", "contact_email", "position", "starts_at", "ends_at"
)
def book(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "board_ads",
        {
            "board_number": commands.require_int(args, "board_number"),
            "sponsor_name": commands.require(args, "sponsor_name"),
            "contact_email": commands.require(args, "contact_email"),
            "position": commands.require(args, "position"),
            "starts_at": commands.require(args, "starts_at"),
            "ends_at": commands.require(args, "ends_at"),
        },
    )


@commands.options("status", "position")
def list_ads(ctx: commands.Context, args: commands.Args) -> list[Record]:
    rows = ctx.store.list(
        "board_ads",
        where=commands.filters_from(args, ("status", "position")),
        order="board_number",
    )
    return [_strip_email(ctx, row) for row in rows]


@commands.options("id")
def show_ad(ctx: commands.Context, args: commands.Args) -> Record:
    return _strip_email(ctx, ctx.store.get("board_ads", commands.require_int(args, "id")))


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "board_ads", args, LIVE_STATUSES, "contract #{id} is {status}"
    )
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    at = commands.require_date(args, "at")
    paid = int(entry["paid_cents"]) + amount
    if paid > int(entry["total_cents"]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {entry['total_cents']} total"
        )
    changes: dict[str, object] = {"paid_cents": paid}
    if entry["status"] == "reserved" and at >= parse_ts(str(entry["starts_at"])):
        changes["status"] = "active"
    updated = ctx.store.update("board_ads", int(entry["id"]), changes)
    updated["balance_cents"] = int(entry["total_cents"]) - paid
    return _strip_email(ctx, updated)


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "board_ads", args, LIVE_STATUSES, "contract #{id} is {status}"
    )
    refund = cancel_refund_cents(entry, commands.require(args, "cancelled_at"))
    done = ctx.store.transition("board_ads", int(entry["id"]), "cancelled")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(entry["paid_cents"]) - refund
    return _strip_email(ctx, done)


@commands.options("id", "days")
def renew(ctx: commands.Context, args: commands.Args) -> Record:
    """Renew back-to-back from the old end date for N more days."""
    entry = commands.get_guarded(
        ctx, "board_ads", args, (*LIVE_STATUSES, "expired"), "contract #{id} is {status}"
    )
    days = commands.require_int(args, "days")
    starts = parse_ts(str(entry["ends_at"]))
    ends = starts + timedelta(days=days)
    renewed = ctx.store.create(
        "board_ads",
        {
            "board_number": entry["board_number"],
            "sponsor_name": entry["sponsor_name"],
            "contact_email": entry["contact_email"],
            "position": entry["position"],
            "starts_at": format_ts(starts),
            "ends_at": format_ts(ends),
        },
    )
    renewed["renewed_from_id"] = entry["id"]
    return _strip_email(ctx, renewed)


@commands.options("at")
def occupancy(ctx: commands.Context, args: commands.Args) -> Record:
    """Boards carrying a live sponsor at an explicit date."""
    at = commands.require_date(args, "at")
    taken: dict[int, str] = {}
    for row in ctx.store.list("board_ads"):
        if row["status"] not in LIVE_STATUSES:
            continue
        if parse_ts(str(row["starts_at"])) <= at < parse_ts(str(row["ends_at"])):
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
    at = commands.require_date(args, "at")
    days = commands.optional_int(args, "days", 30)
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    horizon = at + timedelta(days=days)
    rows: list[Record] = []
    for row in ctx.store.list("board_ads", order="ends_at"):
        if row["status"] not in LIVE_STATUSES:
            continue
        ends = parse_ts(str(row["ends_at"]))
        if at <= ends <= horizon:
            row["days_left"] = (ends - at).days
            rows.append(_strip_email(ctx, row))
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Contract value by position over a start window (manager)."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("board_ads", order="starts_at")
        if row["status"] != "cancelled" and start <= parse_ts(str(row["starts_at"])) < end
    ]
    by_position: dict[str, Record] = {}
    for row in rows:
        bucket = by_position.setdefault(
            str(row["position"]), {"contracts": 0, "total_cents": 0, "paid_cents": 0}
        )
        bucket["contracts"] += 1
        bucket["total_cents"] += int(row["total_cents"])
        bucket["paid_cents"] += int(row["paid_cents"])
    return {
        "contracts": len(rows),
        "by_position": by_position,
        "booked_cents": commands.total_cents(rows, "total_cents"),
        "collected_cents": commands.total_cents(rows, "paid_cents"),
    }


COMMANDS = (
    commands.cmd("boards quote", "Board contract price by position and term.", quote),
    commands.cmd("boards book", "Book a sponsor board (manager).", book),
    commands.cmd("boards list", "List boards; emails hidden below manager.", list_ads),
    commands.cmd("boards show", "Show one contract; email hidden below manager.", show_ad),
    commands.cmd("boards pay", "Pay toward a board contract.", pay),
    commands.cmd("boards cancel", "Cancel a contract; pro-rata refund.", cancel),
    commands.cmd("boards renew", "Renew back-to-back (manager).", renew),
    commands.cmd("boards occupancy", "Boards occupied at a date.", occupancy),
    commands.cmd("boards expiring", "Contracts expiring within N days.", expiring),
    commands.cmd("boards summary", "Contract value by position (manager).", summary),
)
