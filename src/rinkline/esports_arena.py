"""Esports arena: gaming stations and small tournaments.

Rules unique to this slice:
- A station books in whole half hours at an hourly rate that
  splits evenly into cents, and one station never carries two
  overlapping live bookings.
- The arena circuit is finite: concurrent bookings across
  every station are summed in watts inside the creating
  transaction, and a booking that would trip the cap is
  refused however free its own station looks.
- VR stations carry a minimum age of thirteen, enforced when
  the station is created and again against the youngest
  player on every booking.
- Tournament entries pay the exact entry fee once, hold a
  unique seed, and close when play starts; podium prizes are
  basis-point shares of the entry pool, computed from the
  entries that actually paid, never from the advertised max.
- Player names, entry money, and prizes are sensitive:
  registers, positions, and the summary need a manager.
  Check-in and completion are operator work; the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.esports_arena_services import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CIRCUIT_CAP_WATTS,
    ENTRY_SPEC,
    MAX_BOOKING_MINUTES,
    MIN_BOOKING_MINUTES,
    PRIZE_SHARE_BASIS_POINTS,
    RESULT_SPEC,
    SPECS,
    STATION_KINDS,
    STATION_SPEC,
    TOURNAMENT_SPEC,
    book_station,
    cancel_booking,
    circuit_load_basis_points,
    enter_tournament,
    esports_summary,
    fee_cents,
    mbps_from_gbps,
    player_history,
    prize_cents,
    quote_station,
    record_result,
    refund_cents,
    station_position,
    tournament_position,
)

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CIRCUIT_CAP_WATTS",
    "COMMANDS",
    "ENTRY_SPEC",
    "MAX_BOOKING_MINUTES",
    "MIN_BOOKING_MINUTES",
    "PRIZE_SHARE_BASIS_POINTS",
    "RESULT_SPEC",
    "SPECS",
    "STATION_KINDS",
    "STATION_SPEC",
    "TOURNAMENT_SPEC",
    "book",
    "book_station",
    "booking_cancel",
    "bookings",
    "cancel_booking",
    "catalogue",
    "check_in",
    "circuit_load_basis_points",
    "complete",
    "enter",
    "enter_tournament",
    "entries",
    "esports_summary",
    "fee_cents",
    "mbps_from_gbps",
    "player_history",
    "position",
    "prize_cents",
    "quote",
    "quote_station",
    "record_result",
    "refund_cents",
    "result",
    "station_add",
    "station_position",
    "station_report",
    "stations",
    "summary",
    "tournament_add",
    "tournament_position",
    "tournament_start",
    "tournaments",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    station_kinds=STATION_KINDS,
    circuit_cap_watts=CIRCUIT_CAP_WATTS,
    min_booking_minutes=MIN_BOOKING_MINUTES,
    max_booking_minutes=MAX_BOOKING_MINUTES,
)
quote = commands.calculator(quote_station, "hourly_cents:int", "minutes:int", "power_watts:int")
stations = commands.lister("esports_stations", order="label", filters=("kind", "status"))
station_add = commands.creator(
    "esports_stations", ("label", "kind", "hourly_cents", "power_watts", "min_age")
)
book = commands.delegate(
    book_station,
    "station_id:int",
    "player_name",
    "player_email",
    "starts_at:datestr",
    "ends_at:datestr",
    "youngest_age:int",
    "booked_at:datestr",
)
bookings = commands.lister(
    "esports_bookings", order="starts_at", filters=("status",), int_filters=("station_id",)
)
check_in = commands.transitioner("esports_bookings", "checked_in")
complete = commands.transitioner("esports_bookings", "completed")
booking_cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at:datestr")
tournaments = commands.lister("esports_tournaments", order="starts_at", filters=("status",))
tournament_add = commands.creator(
    "esports_tournaments", ("name", "game", "entry_cents", "starts_at", "max_players")
)
tournament_start = commands.transitioner("esports_tournaments", "running")
enter = commands.delegate(
    enter_tournament,
    "tournament_id:int",
    "player_name",
    "player_email",
    "seed:int",
    "entered_at:datestr",
)
entries = commands.lister(
    "esports_entries", order="seed", filters=("status",), int_filters=("tournament_id",)
)
result = commands.delegate(
    record_result, "tournament_id:int", "player_name", "place:int", "recorded_at:datestr"
)
position = commands.delegate(tournament_position, "tournament_id:int")
station_report = commands.delegate(station_position, "station_id:int")
summary = commands.delegate(esports_summary, "window")

COMMANDS = commands.registry(
    "esports",
    ("catalogue", "Station kinds and the circuit cap.", catalogue),
    ("quote", "Fee and circuit share for a booking.", quote),
    ("stations", "Station register (manager).", stations),
    ("station-add", "Add a gaming station (manager).", station_add),
    ("book", "Book a station (manager).", book),
    ("bookings", "Booking register (manager).", bookings),
    ("check-in", "Check a player in.", check_in),
    ("complete", "Complete a checked-in booking.", complete),
    ("booking-cancel", "Cancel on the refund ladder (manager).", booking_cancel),
    ("tournaments", "Tournament register (manager).", tournaments),
    ("tournament-add", "Create a tournament (manager).", tournament_add),
    ("tournament-start", "Start an open tournament (manager).", tournament_start),
    ("enter", "Enter a player (manager).", enter),
    ("entries", "Entry register (manager).", entries),
    ("result", "Record a podium place (manager).", result),
    ("position", "One tournament's pool and prizes (manager).", position),
    ("station-position", "One station's bookings and money (manager).", station_report),
    ("summary", "Esports summary over a window (manager).", summary),
)
