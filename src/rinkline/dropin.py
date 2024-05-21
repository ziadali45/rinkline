"""Drop-in hockey: pickup sessions, goalie spots, balanced teams.

Rules unique to this slice:
- Skater capacity and goalie spots are separate walls. A session
  with twenty skater places and two goalie spots does not admit a
  third goalie as a skater, and a full skater list waitlists
  skaters while goalie spots may still be open.
- Registration prices from the session fee with an early-bird
  discount: registering more than seven days before puck drop
  takes 20% off, rounded to the cent, from the explicit
  registration date. Goalies skate free — no goalies, no game.
- Cancelling more than 24 hours before the session refunds what
  was paid; inside a day it refunds nothing. A freed place
  promotes the earliest waitlisted player in the same position.
- Teams are balanced by a snake draft over self-declared ratings
  (1-10): sorted strongest first, picks run A-B-B-A so the totals
  land close, and the report states both totals and the gap
  instead of pretending the split is perfect.
- Player names need an operator; the money summary needs a
  manager; session listings are viewer-safe.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

POSITIONS = ("skater", "goalie")
MIN_CAPACITY = 4
MAX_CAPACITY = 40
MAX_GOALIE_SPOTS = 4
MIN_SESSION_MINUTES = 30.0
MAX_SESSION_MINUTES = 240.0
EARLY_BIRD_DAYS = 7
EARLY_BIRD_DISCOUNT_PCT = 20
FULL_REFUND_HOURS = 24
LIVE_STATUSES = ("registered", "checked_in")


def registration_price_cents(session: Record, position: str, registered_at: str) -> int:
    """Session fee, early-bird discount, goalies free."""
    if position == "goalie":
        return 0
    price = int(session["price_cents"])
    starts = parse_ts(str(session["starts_at"]))
    registered = parse_ts(registered_at, "registered_at")
    if registered > starts:
        raise ValidationError("registered_at is after the session starts")
    if starts - registered > timedelta(days=EARLY_BIRD_DAYS):
        return round(price * (100 - EARLY_BIRD_DISCOUNT_PCT) / 100)
    return price


def snake_draft(players: list[Record]) -> tuple[list[Record], list[Record]]:
    """Balance two teams by rating: A-B-B-A over strongest first."""
    ranked = sorted(players, key=lambda row: (-int(row["rating"]), int(row["id"])))
    team_a: list[Record] = []
    team_b: list[Record] = []
    for index, player in enumerate(ranked):
        round_number, pick = divmod(index, 2)
        first_pick_team = team_a if round_number % 2 == 0 else team_b
        second_pick_team = team_b if round_number % 2 == 0 else team_a
        (first_pick_team if pick == 0 else second_pick_team).append(player)
    return team_a, team_b


def _validate_session(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "drop-in session")
    minutes = minutes_between(starts, ends)
    if not MIN_SESSION_MINUTES <= minutes <= MAX_SESSION_MINUTES:
        raise ValidationError(
            f"drop-in session must run {MIN_SESSION_MINUTES:g}-{MAX_SESSION_MINUTES:g} minutes"
        )


def _validate_player(store: Store, values: Record) -> None:
    session = store.get("dropin_sessions", int(values["session_id"]))
    if session["status"] != "open":
        raise ConflictError(f"session #{session['id']} is {session['status']}")
    values["price_cents"] = registration_price_cents(
        session, str(values["position"]), str(values["registered_at"])
    )
    if int(values["paid_cents"]) > int(values["price_cents"]):
        raise ValidationError("paid_cents may not pass the registration price")


SESSION_SPEC = Spec(
    table="dropin_sessions",
    fields=(
        ref("sheet_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        count("capacity", minimum=MIN_CAPACITY, maximum=MAX_CAPACITY),
        count("goalie_spots", minimum=0, maximum=MAX_GOALIE_SPOTS, default=2),
        money("price_cents"),
        status("open", ("open", "cancelled", "completed")),
    ),
    transitions={"open": ("cancelled", "completed")},
    before_create=_validate_session,
)

PLAYER_SPEC = Spec(
    table="dropin_players",
    fields=(
        ref("session_id"),
        text("player_name"),
        text("position", choices=POSITIONS, default="skater"),
        count("rating", minimum=1, maximum=10, default=5),
        money("price_cents", default=0),
        money("paid_cents", default=0),
        stamp("registered_at"),
        status(
            "registered",
            ("registered", "waitlisted", "cancelled", "checked_in"),
        ),
    ),
    transitions={
        "registered": ("cancelled", "checked_in"),
        "waitlisted": ("registered", "cancelled"),
    },
    before_create=_validate_player,
)

SPECS = {spec.table: spec for spec in (SESSION_SPEC, PLAYER_SPEC)}

add_session = commands.creator(
    "dropin_sessions",
    ("sheet_id", "starts_at", "ends_at", "capacity", "goalie_spots", "price_cents"),
)
list_sessions = commands.lister("dropin_sessions", order="starts_at", filters=("status",))
list_players = commands.lister(
    "dropin_players",
    order="registered_at",
    filters=("status", "position"),
    int_filters=("session_id",),
)


def _places_taken(store: Store, session_id: int, position: str) -> int:
    return sum(
        1
        for row in store.list("dropin_players", where={"session_id": session_id})
        if row["position"] == position and row["status"] in LIVE_STATUSES
    )


@commands.options("id")
def show_session(ctx: commands.Context, args: commands.Args) -> Record:
    session = ctx.store.get("dropin_sessions", commands.require_int(args, "id"))
    skaters = _places_taken(ctx.store, int(session["id"]), "skater")
    goalies = _places_taken(ctx.store, int(session["id"]), "goalie")
    session["skaters"] = skaters
    session["skater_places_left"] = max(0, int(session["capacity"]) - skaters)
    session["goalies"] = goalies
    session["goalie_places_left"] = max(0, int(session["goalie_spots"]) - goalies)
    session["waitlisted"] = ctx.store.count(
        "dropin_players", {"session_id": session["id"], "status": "waitlisted"}
    )
    return session


@commands.options("session_id", "player_name", "position", "rating", "registered_at")
def register(ctx: commands.Context, args: commands.Args) -> Record:
    """Register a player, or waitlist them when their wall is full."""
    session = ctx.store.get("dropin_sessions", commands.require_int(args, "session_id"))
    position = args.get("position", "skater")
    if position not in POSITIONS:
        raise ValidationError(f"position must be skater or goalie: {position!r}")
    ceiling = int(session["capacity"]) if position == "skater" else int(session["goalie_spots"])
    full = _places_taken(ctx.store, int(session["id"]), position) >= ceiling
    return ctx.store.create(
        "dropin_players",
        {
            "session_id": session["id"],
            "player_name": commands.require(args, "player_name"),
            "position": position,
            "rating": commands.optional_int(args, "rating", 5),
            "registered_at": commands.require(args, "registered_at"),
            "status": "waitlisted" if full else "registered",
        },
    )


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    player = commands.get_guarded(
        ctx,
        "dropin_players",
        args,
        ("registered", "waitlisted"),
        "player #{id} is {status}",
    )
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "at")
    paid = int(player["paid_cents"]) + amount
    if paid > int(player["price_cents"]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {player['price_cents']} price"
        )
    updated = ctx.store.update("dropin_players", int(player["id"]), {"paid_cents": paid})
    updated["balance_cents"] = int(player["price_cents"]) - paid
    return updated


@commands.options("id", "cancelled_at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    player = commands.get_guarded(
        ctx,
        "dropin_players",
        args,
        ("registered", "waitlisted"),
        "player #{id} is {status}",
    )
    session = ctx.store.get("dropin_sessions", int(player["session_id"]))
    cancelled = commands.require_date(args, "cancelled_at")
    starts = parse_ts(str(session["starts_at"]))
    refund = (
        int(player["paid_cents"]) if starts - cancelled > timedelta(hours=FULL_REFUND_HOURS) else 0
    )
    promoted: Record | None = None
    with ctx.store.transaction():
        done = ctx.store.transition("dropin_players", int(player["id"]), "cancelled")
        if player["status"] == "registered":
            waiting = [
                row
                for row in ctx.store.list(
                    "dropin_players",
                    where={"session_id": session["id"]},
                    order="registered_at",
                )
                if row["status"] == "waitlisted" and row["position"] == player["position"]
            ]
            if waiting:
                promoted = ctx.store.transition(
                    "dropin_players", int(waiting[0]["id"]), "registered"
                )
    done["refund_cents"] = refund
    done["promoted_player_id"] = promoted["id"] if promoted else None
    return done


@commands.options("id", "at")
def check_in(ctx: commands.Context, args: commands.Args) -> Record:
    player = commands.get_guarded(
        ctx, "dropin_players", args, ("registered",), "player #{id} is {status}"
    )
    session = ctx.store.get("dropin_sessions", int(player["session_id"]))
    at = commands.require_date(args, "at")
    starts = parse_ts(str(session["starts_at"]))
    if at < starts - timedelta(minutes=30) or at > parse_ts(str(session["ends_at"])):
        raise ValidationError("check-in runs from 30 minutes before puck drop to the end")
    if int(player["paid_cents"]) < int(player["price_cents"]):
        raise ConflictError(
            f"player still owes {int(player['price_cents']) - int(player['paid_cents'])} cents"
        )
    return ctx.store.transition("dropin_players", int(player["id"]), "checked_in")


@commands.options("session_id")
def teams(ctx: commands.Context, args: commands.Args) -> Record:
    """Snake-draft teams from registered skaters, goalies split."""
    session = ctx.store.get("dropin_sessions", commands.require_int(args, "session_id"))
    live = [
        row
        for row in ctx.store.list("dropin_players", where={"session_id": session["id"]})
        if row["status"] in LIVE_STATUSES
    ]
    skaters = [row for row in live if row["position"] == "skater"]
    goalies = [row for row in live if row["position"] == "goalie"]
    team_a, team_b = snake_draft(skaters)
    total_a = sum(int(row["rating"]) for row in team_a)
    total_b = sum(int(row["rating"]) for row in team_b)
    return {
        "session_id": session["id"],
        "team_a": [row["player_name"] for row in team_a],
        "team_b": [row["player_name"] for row in team_b],
        "team_a_rating": total_a,
        "team_b_rating": total_b,
        "rating_gap": abs(total_a - total_b),
        "goalies": [row["player_name"] for row in goalies],
    }


@commands.options("id", "at")
def complete_session(ctx: commands.Context, args: commands.Args) -> Record:
    session = commands.get_guarded(
        ctx, "dropin_sessions", args, ("open",), "session #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(session["ends_at"])):
        raise ConflictError(f"session ends at {session['ends_at']}; not finished yet")
    done = ctx.store.transition("dropin_sessions", int(session["id"]), "completed")
    done["checked_in"] = ctx.store.count(
        "dropin_players", {"session_id": session["id"], "status": "checked_in"}
    )
    return done


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Drop-in revenue and fill over a window (manager)."""
    start, end = commands.date_window(args)
    sessions = [
        row
        for row in ctx.store.list("dropin_sessions", order="starts_at")
        if start <= parse_ts(str(row["starts_at"])) < end
    ]
    booked = 0
    collected = 0
    players = 0
    for session in sessions:
        for row in ctx.store.list("dropin_players", where={"session_id": session["id"]}):
            if row["status"] in LIVE_STATUSES:
                booked += int(row["price_cents"])
                collected += int(row["paid_cents"])
                players += 1
    capacity = sum(int(row["capacity"]) for row in sessions)
    return {
        "sessions": len(sessions),
        "skater_capacity": capacity,
        "players": players,
        "booked_cents": booked,
        "collected_cents": collected,
        "outstanding_cents": booked - collected,
    }


COMMANDS = (
    commands.cmd("dropin add", "Add a drop-in session (manager).", add_session),
    commands.cmd("dropin list", "List drop-in sessions.", list_sessions),
    commands.cmd("dropin show", "Show a session with places left.", show_session),
    commands.cmd("dropin register", "Register a skater or goalie.", register),
    commands.cmd("dropin players", "List players (names sensitive).", list_players),
    commands.cmd("dropin pay", "Pay a registration fee.", pay),
    commands.cmd("dropin cancel", "Cancel; refund and promote waitlist.", cancel),
    commands.cmd("dropin check-in", "Check a paid player in.", check_in),
    commands.cmd("dropin teams", "Balanced teams by snake draft.", teams),
    commands.cmd("dropin complete", "Complete a finished session.", complete_session),
    commands.cmd("dropin summary", "Drop-in revenue over a window (manager).", summary),
)
