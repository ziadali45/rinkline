"""Mascot appearances: heat limits, breaks, fees, and cleaning.

Rules unique to this slice:
- A performer in a full costume overheats: one appearance runs
  at most thirty minutes, and the same mascot needs at least
  fifteen minutes out of costume between appearances. Both are
  checked against the explicit start and end inside the
  creating transaction, so back-to-back bookings that cook the
  performer are refused, not merely warned about.
- The fee is computed, never typed: a base fee plus exact
  cents per minute in costume plus exact cents per travel
  kilometre. A stored fee that disagrees is refused.
- A costume is cleaned before it is worn again in public: an
  appearance needs a recorded cleaning of that mascot within
  the seven days before it starts, so a season of appearances
  cannot run on one wash.
- Performer names are sensitive: the mascot register,
  appearances, and positions need a manager. Completing an
  appearance is operator work; the catalogue and fee quote are
  viewer-safe and name nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts, require_order
from rinkline.mascot_domain import APPEARANCE_SPEC as APPEARANCE_SPEC
from rinkline.mascot_domain import BASE_FEE_CENTS as BASE_FEE_CENTS
from rinkline.mascot_domain import CLEANING_MAX_AGE_DAYS as CLEANING_MAX_AGE_DAYS
from rinkline.mascot_domain import CLEANING_METHODS as CLEANING_METHODS
from rinkline.mascot_domain import CLEANING_SPEC as CLEANING_SPEC
from rinkline.mascot_domain import COSTUME_SIZES as COSTUME_SIZES
from rinkline.mascot_domain import MASCOT_SPEC as MASCOT_SPEC
from rinkline.mascot_domain import MAX_APPEARANCE_MINUTES as MAX_APPEARANCE_MINUTES
from rinkline.mascot_domain import MIN_BREAK_MINUTES as MIN_BREAK_MINUTES
from rinkline.mascot_domain import PER_MINUTE_CENTS as PER_MINUTE_CENTS
from rinkline.mascot_domain import PER_TRAVEL_KM_CENTS as PER_TRAVEL_KM_CENTS
from rinkline.mascot_domain import SPECS as SPECS
from rinkline.mascot_domain import _validate_appearance as _validate_appearance
from rinkline.mascot_domain import _validate_cleaning as _validate_cleaning
from rinkline.mascot_domain import _validate_mascot as _validate_mascot
from rinkline.mascot_domain import appearance_fee_cents as appearance_fee_cents
from rinkline.mascot_domain import quote_fee as quote_fee
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def book_appearance(
    store: Store,
    mascot_id: int,
    event_name: str,
    starts_at: str,
    ends_at: str,
    travel_km: int,
) -> Record:
    """Book an appearance; fee, heat limit, break, cleaning gate it."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "appearance")
    minutes = minutes_between(starts, ends)
    fee = appearance_fee_cents(minutes, travel_km)
    row = store.create(
        "mascot_appearances",
        {
            "mascot_id": mascot_id,
            "event_name": event_name,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "travel_km": travel_km,
            "fee_cents": fee,
        },
    )
    row["minutes"] = minutes
    row["break_after_minutes"] = MIN_BREAK_MINUTES
    return row


def record_cleaning(
    store: Store, mascot_id: int, cleaned_at: str, method: str, cost_cents: int
) -> Record:
    """Record a costume cleaning; its cover window is stated."""
    cleaned = parse_ts(cleaned_at, "cleaned_at")
    row = store.create(
        "mascot_cleanings",
        {
            "mascot_id": mascot_id,
            "cleaned_at": cleaned_at,
            "method": method,
            "cost_cents": cost_cents,
        },
    )
    row["covers_until"] = format_ts(cleaned + timedelta(days=CLEANING_MAX_AGE_DAYS))
    return row


def mascot_position(store: Store, mascot_id: int, start: datetime, end: datetime) -> Record:
    """Appearances, costume minutes, and fees in a window (manager)."""
    mascot = store.get("mascots", mascot_id)
    appearances = store.between(
        "mascot_appearances",
        "starts_at",
        start,
        end,
        where={"mascot_id": mascot_id},
        exclude={"status": "cancelled"},
    )
    minutes = sum(
        minutes_between(parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"])))
        for row in appearances
    )
    cleanings = store.between(
        "mascot_cleanings",
        "cleaned_at",
        start,
        end,
        where={"mascot_id": mascot_id, "status": "recorded"},
    )
    return {
        "mascot_id": mascot_id,
        "name": mascot["name"],
        "status": mascot["status"],
        "appearances": len(appearances),
        "completed": commands.count_where(appearances, "status", "completed"),
        "costume_minutes": minutes,
        "fees_cents": commands.total_cents(appearances, "fee_cents"),
        "travel_km": commands.total_cents(appearances, "travel_km"),
        "cleanings": len(cleanings),
        "cleaning_cost_cents": commands.total_cents(cleanings, "cost_cents"),
    }


def mascot_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Appearances and fees over a window (manager)."""
    appearances = store.between("mascot_appearances", "starts_at", start, end)
    live = [row for row in appearances if row["status"] != "cancelled"]
    return {
        "appearances": len(appearances),
        "completed": commands.count_where(appearances, "status", "completed"),
        "cancelled": commands.count_where(appearances, "status", "cancelled"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "mascots_active": store.count("mascots", {"status": "active"}),
        "max_appearance_minutes": MAX_APPEARANCE_MINUTES,
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    costume_sizes=COSTUME_SIZES,
    cleaning_methods=CLEANING_METHODS,
    max_appearance_minutes=MAX_APPEARANCE_MINUTES,
    min_break_minutes=MIN_BREAK_MINUTES,
    cleaning_max_age_days=CLEANING_MAX_AGE_DAYS,
)
quote = commands.calculator(quote_fee, "minutes:int", "travel_km:int=0")
list_mascots = commands.lister("mascots", order="name", filters=("status",))
add_mascot = commands.creator("mascots", ("name", "performer_name", "costume_size"))
rest = commands.transitioner("mascots", "resting")
book = commands.delegate(
    book_appearance,
    "mascot_id:int",
    "event_name",
    "starts_at:datestr",
    "ends_at:datestr",
    "travel_km:int=0",
)
list_appearances = commands.lister(
    "mascot_appearances", order="starts_at", filters=("status",), int_filters=("mascot_id",)
)
complete = commands.transitioner("mascot_appearances", "completed")
cancel = commands.transitioner("mascot_appearances", "cancelled")
clean = commands.delegate(
    record_cleaning, "mascot_id:int", "cleaned_at:datestr", "method", "cost_cents:int=0"
)
list_cleanings = commands.lister(
    "mascot_cleanings", order="cleaned_at", filters=("method", "status"), int_filters=("mascot_id",)
)
position = commands.delegate(mascot_position, "mascot_id:int", "window")
summary = commands.delegate(mascot_summary, "window")

COMMANDS = commands.registry(
    "mascot",
    ("catalogue", "Sizes, heat limit, cleaning window.", catalogue),
    ("quote", "Appearance fee by minutes and travel.", quote),
    ("mascots", "Mascot register (manager).", list_mascots),
    ("mascot-add", "Register a mascot (manager).", add_mascot),
    ("rest", "Rest a mascot (manager).", rest),
    ("book", "Book an appearance (manager).", book),
    ("appearances", "Appearance register (manager).", list_appearances),
    ("complete", "Complete an appearance (operator).", complete),
    ("cancel", "Cancel an appearance (manager).", cancel),
    ("clean", "Record a costume cleaning (manager).", clean),
    ("cleanings", "Cleaning register (manager).", list_cleanings),
    ("position", "Mascot window position (manager).", position),
    ("summary", "Mascot summary over a window (manager).", summary),
)
