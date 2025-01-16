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
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

COSTUME_SIZES = ("s", "m", "l", "xl")
CLEANING_METHODS = ("steam", "wash", "dry_clean", "spot")
MAX_APPEARANCE_MINUTES = 30
MIN_BREAK_MINUTES = 15
CLEANING_MAX_AGE_DAYS = 7
BASE_FEE_CENTS = 15_000
PER_MINUTE_CENTS = 250
PER_TRAVEL_KM_CENTS = 45


def appearance_fee_cents(minutes: float, travel_km: int) -> int:
    """Exact fee: base plus per-minute plus per-kilometre."""
    if minutes <= 0:
        raise ValidationError("appearance minutes must be positive")
    if minutes > MAX_APPEARANCE_MINUTES:
        raise ValidationError(
            f"an appearance runs at most {MAX_APPEARANCE_MINUTES} minutes, not {minutes:g}"
        )
    if travel_km < 0:
        raise ValidationError("travel_km must not be negative")
    return BASE_FEE_CENTS + int(minutes) * PER_MINUTE_CENTS + travel_km * PER_TRAVEL_KM_CENTS


def _validate_mascot(_store: Store, values: Record) -> None:
    if not str(values["performer_name"]).strip():
        raise ValidationError("performer_name must not be blank")


def _validate_appearance(store: Store, values: Record) -> None:
    if not creating(values):
        return
    store.get_in("mascots", int(values["mascot_id"]), ("active",), "mascot")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    require_order(starts, ends, "appearance")
    minutes = minutes_between(starts, ends)
    expected = appearance_fee_cents(minutes, int(values["travel_km"]))
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    cleanings = [
        row
        for row in store.list(
            "mascot_cleanings",
            where={"mascot_id": values["mascot_id"], "status": "recorded"},
            order="cleaned_at",
        )
        if parse_ts(str(row["cleaned_at"])) <= starts
    ]
    if not cleanings:
        raise ConflictError("no costume cleaning recorded before this appearance")
    age = starts - parse_ts(str(cleanings[-1]["cleaned_at"]))
    if age > timedelta(days=CLEANING_MAX_AGE_DAYS):
        raise ConflictError(
            f"last cleaning is {age.days} days before the appearance; "
            f"the limit is {CLEANING_MAX_AGE_DAYS} days"
        )
    for other in store.list(
        "mascot_appearances",
        where={"mascot_id": values["mascot_id"]},
        exclude={"status": "cancelled"},
    ):
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        gap_before = minutes_between(other_end, starts)
        gap_after = minutes_between(ends, other_start)
        if gap_before < MIN_BREAK_MINUTES and gap_after < MIN_BREAK_MINUTES:
            raise ConflictError(
                f"appearance #{other['id']} leaves under {MIN_BREAK_MINUTES} minutes out of costume"
            )


def _validate_cleaning(store: Store, values: Record) -> None:
    if creating(values):
        store.get("mascots", int(values["mascot_id"]))


MASCOT_SPEC = spec(
    "mascots",
    name=text(max_length=40),
    performer_name=text(),
    costume_size=text(choices=COSTUME_SIZES),
    status=status("active", ("active", "resting", "retired")),
    transitions={"active": ("resting", "retired"), "resting": ("active", "retired")},
    unique=("name",),
    validate=_validate_mascot,
)

APPEARANCE_SPEC = spec(
    "mascot_appearances",
    mascot_id=ref(),
    event_name=text(),
    starts_at=stamp(),
    ends_at=stamp(),
    travel_km=count(minimum=0, maximum=10_000, default=0),
    fee_cents=money(default=0),
    status=status("booked", ("booked", "completed", "cancelled")),
    transitions={"booked": ("completed", "cancelled")},
    validate=_validate_appearance,
)

CLEANING_SPEC = spec(
    "mascot_cleanings",
    mascot_id=ref(),
    cleaned_at=stamp(),
    method=text(choices=CLEANING_METHODS),
    cost_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_cleaning,
)

SPECS = {s.table: s for s in (MASCOT_SPEC, APPEARANCE_SPEC, CLEANING_SPEC)}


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


def quote_fee(minutes: int, travel_km: int) -> Record:
    """Appearance fee for minutes and travel (viewer)."""
    return {
        "minutes": minutes,
        "travel_km": travel_km,
        "base_fee_cents": BASE_FEE_CENTS,
        "per_minute_cents": PER_MINUTE_CENTS,
        "per_travel_km_cents": PER_TRAVEL_KM_CENTS,
        "fee_cents": appearance_fee_cents(float(minutes), travel_km),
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
