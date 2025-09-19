"""Service layer for fireworks: transactional domain logic.

Constants, pure rules, validators, and specs live in
``fireworks_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.fireworks_domain import DISPLAY_SPEC as DISPLAY_SPEC
from rinkline.fireworks_domain import DISPLAY_STATUSES as DISPLAY_STATUSES
from rinkline.fireworks_domain import FALLOUT_BANDS as FALLOUT_BANDS
from rinkline.fireworks_domain import LICENCE_VALID_DAYS as LICENCE_VALID_DAYS
from rinkline.fireworks_domain import MAX_DISPLAY_MINUTES as MAX_DISPLAY_MINUTES
from rinkline.fireworks_domain import MISFIRE_SPEC as MISFIRE_SPEC
from rinkline.fireworks_domain import MISFIRE_WAIT_MINUTES as MISFIRE_WAIT_MINUTES
from rinkline.fireworks_domain import SHELL_KINDS as SHELL_KINDS
from rinkline.fireworks_domain import SHELL_SPEC as SHELL_SPEC
from rinkline.fireworks_domain import SPECS as SPECS
from rinkline.fireworks_domain import TICKET_SPEC as TICKET_SPEC
from rinkline.fireworks_domain import WEATHER_SPEC as WEATHER_SPEC
from rinkline.fireworks_domain import WIND_LIMIT_KMH as WIND_LIMIT_KMH
from rinkline.fireworks_domain import _display
from rinkline.fireworks_domain import fallout_metres as fallout_metres
from rinkline.fireworks_domain import licence_valid_until as licence_valid_until
from rinkline.fireworks_domain import misfire_clear_at as misfire_clear_at
from rinkline.fireworks_domain import wind_passes as wind_passes
from rinkline.store import Record, Store
from rinkline.units import grams_from_kg as grams_from_kg


def confirm_display(store: Store, display_id: int, confirmed_at: str) -> Record:
    """Confirm only with a passing weather check and shells loaded."""
    display = store.get_in("firework_displays", display_id, ("scheduled",), "display")
    parse_ts(confirmed_at, "confirmed_at")
    checks = store.count(
        "firework_weather_checks",
        {"display_id": display_id, "status": "recorded", "passed": 1},
    )
    if not checks:
        raise ConflictError("no passing weather check is recorded for this display")
    shells = store.count("firework_shells", {"display_id": display_id, "status": "recorded"})
    if not shells:
        raise ConflictError("a display confirms with its shells loaded, not empty")
    row = store.transition("firework_displays", display_id, "confirmed")
    row["fallout_metres"] = display["fallout_metres"]
    return row


def record_weather_check(
    store: Store, display_id: int, checked_at: str, wind_kmh: int, checker_name: str
) -> Record:
    """Record the wind measurement; the verdict is computed."""
    return store.add(
        "firework_weather_checks",
        display_id=display_id,
        checked_at=checked_at,
        wind_kmh=wind_kmh,
        passed=1 if wind_passes(wind_kmh) else 0,
        checker_name=checker_name,
    )


def book_tickets(
    store: Store,
    display_id: int,
    buyer_name: str,
    buyer_email: str,
    seats: int,
    booked_at: str,
) -> Record:
    """Sell seats against capacity in the creating transaction."""
    display = _display(store, display_id)
    row = store.add(
        "firework_tickets",
        display_id=display_id,
        buyer_name=buyer_name,
        buyer_email=buyer_email,
        seats=seats,
        total_cents=int(display["ticket_cents"]) * seats,
        booked_at=booked_at,
    )
    sold = store.sum_field(
        "firework_tickets",
        "seats",
        {"display_id": display_id, "status": ("booked", "checked_in")},
    )
    row["seats_sold"] = sold
    row["seats_left"] = int(display["capacity"]) - sold
    return row


def cancel_display(store: Store, display_id: int, cancelled_at: str) -> Record:
    """Venue cancellation: every live ticket refunds in full."""
    store.get_in("firework_displays", display_id, ("scheduled", "confirmed"), "display")
    parse_ts(cancelled_at, "cancelled_at")
    refunded = 0
    with store.transaction():
        for ticket in store.list(
            "firework_tickets", where={"display_id": display_id, "status": "booked"}
        ):
            amount = int(ticket["total_cents"])
            store.transition(
                "firework_tickets", int(ticket["id"]), "cancelled", {"refunded_cents": amount}
            )
            refunded += amount
        row = store.transition("firework_displays", display_id, "cancelled")
    row["refunded_cents"] = refunded
    return row


def display_position(store: Store, display_id: int) -> Record:
    """Shells, explosive weight, seats, and money for one display."""
    display = _display(store, display_id)
    sold = store.sum_field(
        "firework_tickets",
        "seats",
        {"display_id": display_id, "status": ("booked", "checked_in")},
    )
    return {
        "display_id": display_id,
        "title": display["title"],
        "status": display["status"],
        "fallout_metres": display["fallout_metres"],
        "shells": store.sum_field(
            "firework_shells", "quantity", {"display_id": display_id, "status": "recorded"}
        ),
        "nec_grams": store.sum_field(
            "firework_shells", "nec_grams", {"display_id": display_id, "status": "recorded"}
        ),
        "shell_cost_cents": store.sum_field(
            "firework_shells", "cost_cents", {"display_id": display_id, "status": "recorded"}
        ),
        "seats_sold": sold,
        "seats_left": int(display["capacity"]) - sold,
        "takings_cents": store.sum_field(
            "firework_tickets",
            "total_cents",
            {"display_id": display_id, "status": ("booked", "checked_in")},
        ),
        "refunded_cents": store.sum_field(
            "firework_tickets", "refunded_cents", {"display_id": display_id}
        ),
        "weather_passed": store.count(
            "firework_weather_checks",
            {"display_id": display_id, "status": "recorded", "passed": 1},
        ),
        "misfires": store.count(
            "firework_misfires", {"display_id": display_id, "status": "recorded"}
        ),
    }


def fireworks_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Displays, shells, seats, and refunds over a window."""
    window = store.window(start, end)
    return {
        "displays": window.count("firework_displays", "starts_at"),
        "displays_by_status": window.groups(
            "firework_displays", "status", DISPLAY_STATUSES, "starts_at"
        ),
        "shells_by_kind": store.group_counts(
            "firework_shells", "kind", where={"status": "recorded"}, choices=SHELL_KINDS
        ),
        "nec_grams": store.sum_field("firework_shells", "nec_grams", {"status": "recorded"}),
        "seats_sold": window.total(
            "firework_tickets", "seats", "booked_at", status=("booked", "checked_in")
        ),
        "takings_cents": window.total(
            "firework_tickets", "total_cents", "booked_at", status=("booked", "checked_in")
        ),
        "refunded_cents": window.total("firework_tickets", "refunded_cents", "booked_at"),
        "misfires": window.count("firework_misfires", "misfired_at", status="recorded"),
    }


def quote_display(calibre_mm: int, wind_kmh: int, ticket_cents: int, seats: int) -> Record:
    """Fallout, wind verdict, and ticket money (viewer-safe)."""
    if ticket_cents < 1 or seats < 1:
        raise ValidationError("ticket_cents and seats must be positive")
    return {
        "fallout_metres": fallout_metres(calibre_mm),
        "wind_passes": wind_passes(wind_kmh),
        "total_cents": ticket_cents * seats,
    }
