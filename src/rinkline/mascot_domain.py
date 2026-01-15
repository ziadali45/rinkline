"""Mascot domain: appearance fees, costume care, and specs.

Sizes, cleaning methods, fee arithmetic, mascot/appearance/
cleaning validators, and specs, split from booking appearances.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import minutes_between, parse_ts, require_order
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
