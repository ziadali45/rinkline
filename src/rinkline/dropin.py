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

from rinkline import commands
from rinkline.dropin_services import (
    EARLY_BIRD_DAYS,
    EARLY_BIRD_DISCOUNT_PCT,
    FULL_REFUND_HOURS,
    LIVE_STATUSES,
    MAX_CAPACITY,
    MAX_GOALIE_SPOTS,
    MAX_SESSION_MINUTES,
    MIN_CAPACITY,
    MIN_SESSION_MINUTES,
    PLAYER_SPEC,
    POSITIONS,
    SESSION_SPEC,
    SPECS,
    add_session,
    cancel,
    check_in,
    complete_session,
    list_players,
    list_sessions,
    pay,
    register,
    registration_price_cents,
    show_session,
    snake_draft,
    summary,
    teams,
)

__all__ = (
    "COMMANDS",
    "EARLY_BIRD_DAYS",
    "EARLY_BIRD_DISCOUNT_PCT",
    "FULL_REFUND_HOURS",
    "LIVE_STATUSES",
    "MAX_CAPACITY",
    "MAX_GOALIE_SPOTS",
    "MAX_SESSION_MINUTES",
    "MIN_CAPACITY",
    "MIN_SESSION_MINUTES",
    "PLAYER_SPEC",
    "POSITIONS",
    "SESSION_SPEC",
    "SPECS",
    "add_session",
    "cancel",
    "check_in",
    "complete_session",
    "list_players",
    "list_sessions",
    "pay",
    "register",
    "registration_price_cents",
    "show_session",
    "snake_draft",
    "summary",
    "teams",
)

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
