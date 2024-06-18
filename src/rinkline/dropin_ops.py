"""Drop-in matchday: balanced teams, completion, revenue.

Split from ``dropin`` so that module keeps sessions and
registration; this module owns running the game itself. The
snake draft stays in ``dropin``.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.dropin import LIVE_STATUSES, snake_draft
from rinkline.errors import ConflictError
from rinkline.store import Record, Spec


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


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("dropin teams", "Balanced teams by snake draft.", teams),
    commands.cmd("dropin complete", "Complete a finished session.", complete_session),
    commands.cmd("dropin summary", "Drop-in revenue over a window (manager).", summary),
)
