"""Service layer for dropin: transactional logic over ``dropin_domain``.

Split from ``dropin`` so the declarative and transactional half
reads separately from the CLI wiring; ``dropin`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.dropin_domain import EARLY_BIRD_DAYS as EARLY_BIRD_DAYS
from rinkline.dropin_domain import EARLY_BIRD_DISCOUNT_PCT as EARLY_BIRD_DISCOUNT_PCT
from rinkline.dropin_domain import FULL_REFUND_HOURS as FULL_REFUND_HOURS
from rinkline.dropin_domain import LIVE_STATUSES as LIVE_STATUSES
from rinkline.dropin_domain import MAX_CAPACITY as MAX_CAPACITY
from rinkline.dropin_domain import MAX_GOALIE_SPOTS as MAX_GOALIE_SPOTS
from rinkline.dropin_domain import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.dropin_domain import MIN_CAPACITY as MIN_CAPACITY
from rinkline.dropin_domain import MIN_SESSION_MINUTES as MIN_SESSION_MINUTES
from rinkline.dropin_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.dropin_domain import POSITIONS as POSITIONS
from rinkline.dropin_domain import SESSION_SPEC as SESSION_SPEC
from rinkline.dropin_domain import SPECS as SPECS
from rinkline.dropin_domain import _validate_player as _validate_player
from rinkline.dropin_domain import _validate_session as _validate_session
from rinkline.dropin_domain import registration_price_cents as registration_price_cents
from rinkline.dropin_domain import snake_draft as snake_draft
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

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
    amount = commands.require_payment_cents(args)
    paid = commands.paid_total_cents(player, amount, "price_cents", "price")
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
    sessions = commands.window_rows(ctx.store, "dropin_sessions", "starts_at", args)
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
