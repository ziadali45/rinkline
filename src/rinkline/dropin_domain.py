"""Drop-in domain: pricing, snake draft, and session specs.

Positions, capacity bounds, early-bird pricing, the snake-draft
order, validators, and specs, split from registration handling.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import open_sheet_window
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
    _sheet, _starts, _ends, minutes = open_sheet_window(store, values, "drop-in session")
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
