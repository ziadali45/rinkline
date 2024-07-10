"""Dressing rooms: team allocation, turnaround, and key deposits.

Rules unique to this slice:
- A room holds one team at a time, and the next team may not enter
  until thirty minutes after the previous allocation ends: that
  gap is the clean-and-air turnaround, enforced on both sides so
  back-to-back bookings cannot squeeze it out.
- Occupants may not exceed the room capacity, and a room with no
  step-free access cannot be allocated when the team declares an
  accessibility need; the refusal names the room so the desk can
  offer a suitable one instead.
- The key deposit is computed from capacity (exact cents per seat,
  capped), never typed. Damage is charged against it at check-out
  and can never exceed the deposit; the refund is what remains.
- Check-in opens forty-five minutes before the allocation starts;
  check-out after the end records late minutes, which the summary
  surfaces because late rooms cascade into the next fixture.
- Team contact names/emails and key codes are sensitive: room
  list and occupancy are viewer-safe, allocations and money need
  a manager, desk actions need an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, flag, money, ref, stamp, status, text

TURNAROUND_MINUTES = 30
CHECKIN_EARLY_MINUTES = 45
DEPOSIT_CENTS_PER_SEAT = 250
DEPOSIT_CAP_CENTS = 10_000
LIVE = ("booked", "checked_in", "checked_out")


def deposit_cents(capacity: int) -> int:
    """Key deposit: exact cents per seat, capped for big rooms."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    return min(capacity * DEPOSIT_CENTS_PER_SEAT, DEPOSIT_CAP_CENTS)


def _validate_room(_store: Store, values: Record) -> None:
    if int(values["showers"]) > int(values["capacity"]):
        raise ValidationError("a room cannot have more showers than seats")


def _validate_allocation(store: Store, values: Record) -> None:
    room = store.get("dressing_rooms", int(values["room_id"]))
    if values["status"] == "booked" and room["status"] != "in_service":
        raise ConflictError(f"room {room['code']} is {room['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "dressing room allocation")
    if int(values["occupants"]) > int(room["capacity"]):
        raise ConflictError(
            f"{values['occupants']} occupants exceed room {room['code']} "
            f"capacity {room['capacity']}"
        )
    if int(values["needs_step_free"]) and not int(room["step_free"]):
        raise ConflictError(f"room {room['code']} has no step-free access")
    gap = timedelta(minutes=TURNAROUND_MINUTES)
    for other in store.list("room_allocations", where={"room_id": room["id"]}):
        if other["status"] not in LIVE or values.get("id") == other["id"]:
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end + gap and other_start - gap < ends:
            raise ConflictError(
                f"clashes with allocation #{other['id']} including the "
                f"{TURNAROUND_MINUTES}-minute turnaround"
            )


def _price_allocation(store: Store, values: Record) -> None:
    _validate_allocation(store, values)
    room = store.get("dressing_rooms", int(values["room_id"]))
    values["deposit_cents"] = deposit_cents(int(room["capacity"]))


ROOM_SPEC = Spec(
    table="dressing_rooms",
    fields=(
        text("code", max_length=20),
        count("capacity", minimum=1, maximum=60),
        count("showers", maximum=20, default=0),
        flag("step_free"),
        text("zone", max_length=40),
        status("in_service", ("in_service", "out_of_service", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_room,
)

ALLOCATION_SPEC = Spec(
    table="room_allocations",
    fields=(
        ref("room_id"),
        text("team_name", max_length=60),
        text("contact_name", max_length=60),
        email("contact_email"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("occupants", minimum=1, maximum=60),
        flag("needs_step_free"),
        money("deposit_cents", default=0),
        money("damage_cents", default=0),
        money("refund_cents", default=0),
        count("late_minutes", maximum=10_000, default=0),
        status("booked", ("booked", "checked_in", "checked_out", "cancelled", "no_show")),
    ),
    transitions={
        "booked": ("checked_in", "cancelled", "no_show"),
        "checked_in": ("checked_out",),
    },
    before_create=_price_allocation,
    before_update=_validate_allocation,
)

SPECS = {spec.table: spec for spec in (ROOM_SPEC, ALLOCATION_SPEC)}

add_room = commands.creator("dressing_rooms", ("code", "capacity", "showers", "step_free", "zone"))
list_rooms = commands.lister("dressing_rooms", order="code", filters=("zone", "status"))
list_allocations = commands.lister("room_allocations", order="starts_at", filters=("status",))


@commands.options("at")
def occupancy(ctx: commands.Context, args: commands.Args) -> Record:
    """Rooms in use at an explicit instant; no team names."""
    at = commands.require_date(args, "at")
    busy: list[str] = []
    for row in ctx.store.list("room_allocations", order="starts_at"):
        if row["status"] not in ("booked", "checked_in"):
            continue
        if parse_ts(str(row["starts_at"])) <= at < parse_ts(str(row["ends_at"])):
            room = ctx.store.get("dressing_rooms", int(row["room_id"]))
            busy.append(str(room["code"]))
    total = ctx.store.count("dressing_rooms", where={"status": "in_service"})
    return {"at": args["at"], "busy_rooms": sorted(busy), "rooms_in_service": total}


@commands.options(
    "room_id",
    "team_name",
    "contact_name",
    "contact_email",
    "starts_at",
    "ends_at",
    "occupants",
    "needs_step_free",
)
def allocate(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "room_allocations",
        {
            "room_id": commands.require_int(args, "room_id"),
            "team_name": commands.require(args, "team_name"),
            "contact_name": commands.require(args, "contact_name"),
            "contact_email": commands.require(args, "contact_email"),
            "starts_at": commands.require(args, "starts_at"),
            "ends_at": commands.require(args, "ends_at"),
            "occupants": commands.require_int(args, "occupants"),
            "needs_step_free": 1 if commands.flag_value(args, "needs_step_free") else 0,
        },
    )


@commands.options("id", "at")
def check_in(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "room_allocations", args, ("booked",), "allocation #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    opens = parse_ts(str(entry["starts_at"])) - timedelta(minutes=CHECKIN_EARLY_MINUTES)
    if at < opens:
        raise ConflictError(f"check-in opens {CHECKIN_EARLY_MINUTES} minutes before the start")
    if at >= parse_ts(str(entry["ends_at"])):
        raise ConflictError("allocation has already ended")
    return ctx.store.transition("room_allocations", int(entry["id"]), "checked_in")


@commands.options("id", "at", "damage_cents")
def check_out(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "room_allocations", args, ("checked_in",), "allocation #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["starts_at"])):
        raise ValidationError("check-out is before the allocation starts")
    damage = commands.optional_int(args, "damage_cents", 0)
    if damage < 0 or damage > int(entry["deposit_cents"]):
        raise ValidationError(
            f"damage_cents must be 0-{entry['deposit_cents']} (the deposit): {damage}"
        )
    late = max(0, round(minutes_between(parse_ts(str(entry["ends_at"])), at)))
    return ctx.store.transition(
        "room_allocations",
        int(entry["id"]),
        "checked_out",
        {
            "damage_cents": damage,
            "refund_cents": int(entry["deposit_cents"]) - damage,
            "late_minutes": late,
        },
    )


@commands.options("id", "at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "room_allocations", args, ("booked",), "allocation #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(entry["starts_at"])):
        raise ConflictError("allocation has started; check the team in or out instead")
    return ctx.store.transition(
        "room_allocations",
        int(entry["id"]),
        "cancelled",
        {"refund_cents": int(entry["deposit_cents"])},
    )


@commands.options("id", "at")
def no_show(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "room_allocations", args, ("booked",), "allocation #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["starts_at"])) + timedelta(minutes=30):
        raise ConflictError("a team is a no-show only 30 minutes after its start")
    return ctx.store.transition(
        "room_allocations", int(entry["id"]), "no_show", {"refund_cents": 0}
    )


@commands.options("id", "status", "at")
def room_status(ctx: commands.Context, args: commands.Args) -> Record:
    at = commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("in_service", "out_of_service", "retired"):
        raise ValidationError(f"unknown room status {target!r}")
    if target != "in_service":
        for row in ctx.store.list(
            "room_allocations", where={"room_id": commands.require_int(args, "id")}
        ):
            if row["status"] in ("booked", "checked_in") and parse_ts(str(row["ends_at"])) > at:
                raise ConflictError(f"room still has live allocation #{row['id']}")
    return ctx.store.transition("dressing_rooms", commands.require_int(args, "id"), target)


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "room_allocations", "starts_at", args)
    checked_out = [row for row in rows if row["status"] == "checked_out"]
    return {
        "allocations": len(rows),
        "by_status": commands.by_status(rows),
        "occupants": sum(int(row["occupants"]) for row in rows if row["status"] in LIVE),
        "damage_cents": sum(int(row["damage_cents"]) for row in checked_out),
        "refund_cents": sum(int(row["refund_cents"]) for row in rows),
        "late_minutes": sum(int(row["late_minutes"]) for row in checked_out),
        "rooms_in_service": ctx.store.count("dressing_rooms", where={"status": "in_service"}),
    }


COMMANDS = (
    commands.cmd("rooms add", "Add a dressing room (manager).", add_room),
    commands.cmd("rooms list", "List dressing rooms.", list_rooms),
    commands.cmd("rooms occupancy", "Rooms in use at an instant.", occupancy),
    commands.cmd("rooms allocate", "Allocate a room to a team (manager).", allocate),
    commands.cmd("rooms allocations", "List allocations (contacts, manager).", list_allocations),
    commands.cmd("rooms check-in", "Check a team in.", check_in),
    commands.cmd("rooms check-out", "Check out; damage against deposit.", check_out),
    commands.cmd("rooms cancel", "Cancel before the start.", cancel),
    commands.cmd("rooms no-show", "Mark a team absent; deposit kept.", no_show),
    commands.cmd("rooms status", "Take a room out of service (manager).", room_status),
    commands.cmd("rooms summary", "Allocation totals (manager).", summary),
)
