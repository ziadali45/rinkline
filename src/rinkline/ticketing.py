"""Spectator ticketing for league games: sections, seats, check-in.

Rules unique to this slice:
- Sections price per seat in exact cents (centre 2500, ends 1500,
  standing 900, hospitality 6000) and each section has a fixed seat
  capacity per game. Live orders may never oversell a section; the
  count is seats, not orders, so a block booking cannot sneak past.
- Group orders discount the whole order: 10+ seats 10% off, 20+
  seats 15% off, rounded to the cent. The operator never types a
  unit price or a total.
- Orders attach only to scheduled games and only before puck drop
  at the explicit order date. Payment accumulates to the total;
  confirming needs the bill settled.
- Check-in admits seats in tranches against a confirmed order,
  from two hours before the game until it ends, and never more
  seats than the order holds across all tranches.
- Cancelling refunds by notice (full 7+ days, half 3-6, nothing
  inside 3) and frees the seats immediately.
- Buyer names and emails are sensitive: order reads and the gate
  summary need a manager; section availability is viewer-safe.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.refunds import notice_refund_cents
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

SECTION_PRICE_CENTS = {"centre": 2_500, "ends": 1_500, "standing": 900, "hospitality": 6_000}
SECTION_CAPACITY = {"centre": 200, "ends": 300, "standing": 150, "hospitality": 40}
MAX_SEATS_PER_ORDER = 50
CHECK_IN_EARLY_HOURS = 2
GAME_LENGTH_HOURS = 3
LIVE_STATUSES = ("reserved", "confirmed")


def order_total_cents(section: str, seats: int) -> tuple[int, int, int]:
    """Return (unit_price_cents, total_cents, discount_pct)."""
    try:
        unit = SECTION_PRICE_CENTS[section]
    except KeyError:
        sections = ", ".join(sorted(SECTION_PRICE_CENTS))
        raise ValidationError(f"section must be one of {sections}: {section!r}") from None
    if not 1 <= seats <= MAX_SEATS_PER_ORDER:
        raise ValidationError(f"seats must be 1-{MAX_SEATS_PER_ORDER}: {seats}")
    discount = 15 if seats >= 20 else 10 if seats >= 10 else 0
    return unit, round(unit * seats * (100 - discount) / 100), discount


def seats_sold(store: Store, game_id: int, section: str) -> int:
    return sum(
        int(row["seats"])
        for row in store.list("ticket_orders", where={"game_id": game_id, "section": section})
        if row["status"] in LIVE_STATUSES
    )


def _validate_order(store: Store, values: Record) -> None:
    game = store.get("games", int(values["game_id"]))
    if game["status"] != "scheduled":
        raise ConflictError(f"game #{game['id']} is {game['status']}; ticketing is closed")
    if parse_ts(str(values["ordered_at"])) >= parse_ts(str(game["starts_at"])):
        raise ValidationError("ordered_at must be before the game starts")
    unit, total, _discount = order_total_cents(str(values["section"]), int(values["seats"]))
    values["unit_price_cents"] = unit
    values["total_cents"] = total
    sold = seats_sold(store, int(values["game_id"]), str(values["section"]))
    capacity = SECTION_CAPACITY[str(values["section"])]
    if sold + int(values["seats"]) > capacity:
        raise ConflictError(
            f"section {values['section']!r} has {capacity - sold} seats left, "
            f"cannot sell {values['seats']}"
        )
    if int(values["paid_cents"]) > total:
        raise ValidationError("paid_cents may not pass the order total")


def _validate_checkin(store: Store, values: Record) -> None:
    order = store.get("ticket_orders", int(values["order_id"]))
    if order["status"] != "confirmed":
        raise ConflictError(f"order #{order['id']} is {order['status']}; not admitted")
    game = store.get("games", int(order["game_id"]))
    starts = parse_ts(str(game["starts_at"]))
    at = parse_ts(str(values["checked_in_at"]))
    if at < starts - timedelta(hours=CHECK_IN_EARLY_HOURS):
        raise ValidationError(f"check-in opens {CHECK_IN_EARLY_HOURS}h before the game")
    if at > starts + timedelta(hours=GAME_LENGTH_HOURS):
        raise ValidationError("check-in is closed; the game is over")
    admitted = sum(
        int(row["seats_admitted"])
        for row in store.list("ticket_checkins", where={"order_id": order["id"]})
    )
    if admitted + int(values["seats_admitted"]) > int(order["seats"]):
        raise ConflictError(f"order holds {order['seats']} seats, {admitted} already admitted")


ORDER_SPEC = Spec(
    table="ticket_orders",
    fields=(
        ref("game_id"),
        text("buyer_name"),
        email("buyer_email"),
        text("section", choices=tuple(SECTION_PRICE_CENTS)),
        count("seats", minimum=1, maximum=MAX_SEATS_PER_ORDER),
        money("unit_price_cents", default=0),
        money("total_cents", default=0),
        money("paid_cents", default=0),
        stamp("ordered_at"),
        status("reserved", ("reserved", "confirmed", "cancelled")),
    ),
    transitions={"reserved": ("confirmed", "cancelled"), "confirmed": ("cancelled",)},
    before_create=_validate_order,
)

CHECKIN_SPEC = Spec(
    table="ticket_checkins",
    fields=(
        ref("order_id"),
        count("seats_admitted", minimum=1, maximum=MAX_SEATS_PER_ORDER),
        stamp("checked_in_at"),
        status("recorded", ("recorded",)),
    ),
    before_create=_validate_checkin,
)

SPECS = {spec.table: spec for spec in (ORDER_SPEC, CHECKIN_SPEC)}

list_orders = commands.lister(
    "ticket_orders", order="ordered_at", filters=("status", "section"), int_filters=("game_id",)
)
show_order = commands.shower("ticket_orders")


@commands.options("section", "seats")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    section = commands.require(args, "section")
    seats = commands.require_int(args, "seats")
    unit, total, discount = order_total_cents(section, seats)
    return {
        "section": section,
        "seats": seats,
        "unit_price_cents": unit,
        "discount_pct": discount,
        "total_cents": total,
    }


@commands.options("game_id")
def availability(ctx: commands.Context, args: commands.Args) -> list[Record]:
    game = ctx.store.get("games", commands.require_int(args, "game_id"))
    rows: list[Record] = []
    for section in sorted(SECTION_CAPACITY):
        sold = seats_sold(ctx.store, int(game["id"]), section)
        rows.append(
            {
                "section": section,
                "capacity": SECTION_CAPACITY[section],
                "sold": sold,
                "seats_left": SECTION_CAPACITY[section] - sold,
                "unit_price_cents": SECTION_PRICE_CENTS[section],
            }
        )
    return rows


@commands.options("game_id", "buyer_name", "buyer_email", "section", "seats", "ordered_at")
def order(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "ticket_orders",
        {
            "game_id": commands.require_int(args, "game_id"),
            "buyer_name": commands.require(args, "buyer_name"),
            "buyer_email": commands.require(args, "buyer_email"),
            "section": commands.require(args, "section"),
            "seats": commands.require_int(args, "seats"),
            "ordered_at": commands.require(args, "ordered_at"),
        },
    )


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "ticket_orders", args, LIVE_STATUSES, "order #{id} is {status}"
    )
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "at")
    paid = int(entry["paid_cents"]) + amount
    if paid > int(entry["total_cents"]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {entry['total_cents']} total"
        )
    changes: dict[str, object] = {"paid_cents": paid}
    if entry["status"] == "reserved" and paid >= int(entry["total_cents"]):
        changes["status"] = "confirmed"
    updated = ctx.store.update("ticket_orders", int(entry["id"]), changes)
    updated["balance_cents"] = int(entry["total_cents"]) - paid
    return updated


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "ticket_orders", args, LIVE_STATUSES, "order #{id} is {status}"
    )
    game = ctx.store.get("games", int(entry["game_id"]))
    refund = notice_refund_cents(
        int(entry["paid_cents"]),
        str(game["starts_at"]),
        commands.require(args, "cancelled_at"),
        full_notice_days=7,
        half_notice_days=3,
    )
    done = ctx.store.transition("ticket_orders", int(entry["id"]), "cancelled")
    done["refund_cents"] = refund
    done["forfeited_cents"] = int(entry["paid_cents"]) - refund
    done["seats_freed"] = entry["seats"]
    return done


@commands.options("order_id", "seats", "at")
def check_in(ctx: commands.Context, args: commands.Args) -> Record:
    entry = ctx.store.create(
        "ticket_checkins",
        {
            "order_id": commands.require_int(args, "order_id"),
            "seats_admitted": commands.optional_int(args, "seats", 1),
            "checked_in_at": commands.require(args, "at"),
        },
    )
    order_row = ctx.store.get("ticket_orders", int(entry["order_id"]))
    admitted = sum(
        int(row["seats_admitted"])
        for row in ctx.store.list("ticket_checkins", where={"order_id": order_row["id"]})
    )
    entry["admitted_total"] = admitted
    entry["seats_remaining"] = int(order_row["seats"]) - admitted
    return entry


@commands.options("game_id")
def gate_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Gate numbers for one game (manager; buyer money)."""
    game = ctx.store.get("games", commands.require_int(args, "game_id"))
    orders = ctx.store.list("ticket_orders", where={"game_id": game["id"]})
    live = [row for row in orders if row["status"] in LIVE_STATUSES]
    admitted = 0
    for row in live:
        admitted += sum(
            int(check["seats_admitted"])
            for check in ctx.store.list("ticket_checkins", where={"order_id": row["id"]})
        )
    return {
        "game_id": game["id"],
        "orders": len(orders),
        "by_status": commands.by_status(orders),
        "seats_sold": sum(int(row["seats"]) for row in live),
        "seats_admitted": admitted,
        "booked_cents": commands.total_cents(live, "total_cents"),
        "collected_cents": commands.total_cents(live, "paid_cents"),
    }


COMMANDS = (
    commands.cmd("tickets quote", "Section price with group discount.", quote),
    commands.cmd("tickets availability", "Seats left per section.", availability),
    commands.cmd("tickets order", "Order seats for a game.", order),
    commands.cmd("tickets list", "List orders (buyers sensitive, manager).", list_orders),
    commands.cmd("tickets show", "Show one order (manager).", show_order),
    commands.cmd("tickets pay", "Pay toward an order; settles to confirmed.", pay),
    commands.cmd("tickets cancel", "Cancel an order; refund by notice.", cancel),
    commands.cmd("tickets check-in", "Admit seats against a confirmed order.", check_in),
    commands.cmd("tickets summary", "Gate numbers for a game (manager).", gate_summary),
)
