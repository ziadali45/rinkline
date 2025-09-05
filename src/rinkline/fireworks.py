"""Fireworks: displays, fallout lines, weather, and misfires.

Rules unique to this slice:
- The crowd line is a fallout distance stepped by the largest
  calibre in exact metre bands, stated on the display and
  refused shorter than the computed band.
- A display confirms only with shells loaded and a passing
  wind check inside the stated limit; the firer's licence must
  still cover the display date.
- Explosive weight is whole grams of net explosive content,
  tickets sell against capacity in exact cents, and a venue
  cancellation refunds every live ticket in full.
- A misfire is approached only after the stated wait, with
  the disposal recorded. Buyer names and ticket money are
  sensitive: registers, positions, and the summary need a
  manager. Weather checks are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.fireworks_services import (
    DISPLAY_SPEC,
    DISPLAY_STATUSES,
    MAX_DISPLAY_MINUTES,
    MISFIRE_SPEC,
    MISFIRE_WAIT_MINUTES,
    SHELL_KINDS,
    SHELL_SPEC,
    SPECS,
    TICKET_SPEC,
    WEATHER_SPEC,
    WIND_LIMIT_KMH,
    book_tickets,
    cancel_display,
    confirm_display,
    display_position,
    fallout_metres,
    fireworks_summary,
    grams_from_kg,
    licence_valid_until,
    misfire_clear_at,
    quote_display,
    record_weather_check,
    wind_passes,
)

__all__ = (
    "COMMANDS",
    "DISPLAY_SPEC",
    "DISPLAY_STATUSES",
    "MAX_DISPLAY_MINUTES",
    "MISFIRE_SPEC",
    "MISFIRE_WAIT_MINUTES",
    "SHELL_KINDS",
    "SHELL_SPEC",
    "SPECS",
    "TICKET_SPEC",
    "WEATHER_SPEC",
    "WIND_LIMIT_KMH",
    "book",
    "book_tickets",
    "cancel_display",
    "catalogue",
    "check_in",
    "confirm",
    "confirm_display",
    "display_add",
    "display_cancel",
    "display_position",
    "displays",
    "fallout_metres",
    "fire",
    "fireworks_summary",
    "grams_from_kg",
    "licence_valid_until",
    "misfire",
    "misfire_clear_at",
    "position",
    "quote",
    "quote_display",
    "record_weather_check",
    "shell_add",
    "shells",
    "summary",
    "tickets",
    "weather_check",
    "wind_passes",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    shell_kinds=SHELL_KINDS,
    wind_limit_kmh=WIND_LIMIT_KMH,
    misfire_wait_minutes=MISFIRE_WAIT_MINUTES,
    max_display_minutes=MAX_DISPLAY_MINUTES,
)
quote = commands.calculator(
    quote_display, "calibre_mm:int", "wind_kmh:int", "ticket_cents:int", "seats:int"
)
displays = commands.lister("firework_displays", order="starts_at", filters=("status",))
display_add = commands.creator(
    "firework_displays",
    (
        "title",
        "site_label",
        "starts_at",
        "ends_at",
        "firer_name",
        "licence_issued_at",
        "max_calibre_mm",
        "fallout_metres",
        "ticket_cents",
        "capacity",
    ),
)
shell_add = commands.creator(
    "firework_shells",
    ("display_id", "kind", "calibre_mm", "quantity", "nec_grams", "cost_cents"),
)
shells = commands.lister(
    "firework_shells", order="id", filters=("kind",), int_filters=("display_id",)
)
weather_check = commands.delegate(
    record_weather_check, "display_id:int", "checked_at:datestr", "wind_kmh:int", "@actor"
)
confirm = commands.delegate(confirm_display, "id:int", "confirmed_at:datestr")
fire = commands.transitioner("firework_displays", "fired")
book = commands.delegate(
    book_tickets, "display_id:int", "buyer_name", "buyer_email", "seats:int", "booked_at:datestr"
)
tickets = commands.lister(
    "firework_tickets", order="booked_at", filters=("status",), int_filters=("display_id",)
)
check_in = commands.transitioner("firework_tickets", "checked_in")
display_cancel = commands.delegate(cancel_display, "id:int", "cancelled_at:datestr")
misfire = commands.creator(
    "firework_misfires",
    ("display_id", "misfired_at", "approached_at", "disposal", "handled_by"),
)
position = commands.delegate(display_position, "display_id:int")
summary = commands.delegate(fireworks_summary, "window")

COMMANDS = commands.registry(
    "fireworks",
    ("catalogue", "Shell kinds, wind and misfire limits.", catalogue),
    ("quote", "Fallout, wind verdict, ticket money.", quote),
    ("displays", "Display register (manager).", displays),
    ("display-add", "Schedule a display (manager).", display_add),
    ("shell-add", "Load shells (manager).", shell_add),
    ("shells", "Shell register (manager).", shells),
    ("weather-check", "Record the wind measurement.", weather_check),
    ("confirm", "Confirm shells and weather (manager).", confirm),
    ("fire", "Mark a display fired.", fire),
    ("book", "Sell seats (manager).", book),
    ("tickets", "Ticket register (manager).", tickets),
    ("check-in", "Check a ticket in.", check_in),
    ("display-cancel", "Venue-cancel with full refunds (manager).", display_cancel),
    ("misfire", "Record a misfire disposal (manager).", misfire),
    ("position", "One display's shells and money (manager).", position),
    ("summary", "Fireworks summary over a window (manager).", summary),
)
