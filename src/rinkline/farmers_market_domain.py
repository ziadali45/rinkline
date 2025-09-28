"""Domain layer for the farmers market: pitches, hygiene, validators, specs.

Split from ``farmers_market_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``farmers_market`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg
from rinkline.units import notice_refund_cents

TRADER_KINDS = ("produce", "bakery", "dairy", "craft", "plants", "prepared_food")
TRADER_STATUSES = ("active", "suspended", "closed")
DAY_STATUSES = ("scheduled", "open", "closed", "cancelled")
PITCH_STATUSES = ("booked", "checked_in", "suspended", "completed", "cancelled", "no_show")
WASTE_CATEGORIES = ("compost", "recycling", "landfill")
HYGIENE_PASS_BASIS_POINTS = 7_000
MIN_INSURANCE_CENTS = 100_000
MAX_MARKET_MINUTES = 720


def pitch_fee_cents(frontage_cm: int, metre_cents: int) -> int:
    """Pitch fee per started metre of frontage, exact cents."""
    if frontage_cm < 1:
        raise ValidationError("frontage_cm must be positive")
    if metre_cents < 1:
        raise ValidationError("metre_cents must be positive")
    return (frontage_cm + 99) // 100 * metre_cents


def hygiene_passes(hygiene_basis_points: int) -> bool:
    """Whether an inspection score clears the market hygiene floor."""
    if not 0 <= hygiene_basis_points <= 10_000:
        raise ValidationError("hygiene_basis_points must sit 0-10000")
    return hygiene_basis_points >= HYGIENE_PASS_BASIS_POINTS


def waste_diversion_basis_points(diverted_grams: int, total_grams: int) -> int:
    """Diverted share of market waste, exact basis points."""
    return basis_points(diverted_grams, total_grams, "total waste grams")


def card_share_basis_points(card_cents: int, takings_cents: int) -> int:
    """Card share of reported takings, exact basis points."""
    return basis_points(card_cents, takings_cents, "takings_cents")


def pitch_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at a week, half at two days."""
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, ((168, 10_000), (48, 5_000)))


def _day(store: Store, day_id: int) -> Record:
    return store.get("market_days", day_id)


def _check_day(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "market day")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_MARKET_MINUTES:
        raise ValidationError(f"a market day runs at most {MAX_MARKET_MINUTES} minutes")


def _check_pitch(store: Store, values: Record) -> None:
    day = _day(store, int(values["day_id"]))
    trader = store.get("market_traders", int(values["trader_id"]))
    fee = pitch_fee_cents(int(values["frontage_cm"]), int(day["metre_cents"]))
    if int(values["fee_cents"]) != fee:
        raise ValidationError(f"fee_cents must be the computed {fee}")
    if int(values["paid_cents"]) > fee or int(values["refunded_cents"]) > int(values["paid_cents"]):
        raise ValidationError("paid and refunded cents must sit inside the fee")
    if not creating(values):
        return
    if day["status"] not in ("scheduled", "open"):
        raise ConflictError(f"market day is {day['status']}")
    if trader["status"] != "active":
        raise ConflictError(f"trader is {trader['status']}")
    if parse_ts(str(trader["licence_expires_at"])) < parse_ts(str(day["ends_at"])):
        raise ConflictError("trader licence lapses before the market ends")
    if int(trader["insurance_cents"]) < MIN_INSURANCE_CENTS:
        raise ConflictError(f"trader insurance sits under {MIN_INSURANCE_CENTS} cents")
    live = store.list(
        "market_pitches",
        where={"day_id": day["id"], "status": ("booked", "checked_in", "suspended")},
    )
    for row in live:
        if str(row["pitch_label"]).lower() == str(values["pitch_label"]).lower():
            raise ConflictError(f"pitch {values['pitch_label']!r} is already taken that day")
        if int(row["trader_id"]) == int(trader["id"]):
            raise ConflictError("trader already holds a pitch that day")
    used = sum(int(row["frontage_cm"]) for row in live)
    if used + int(values["frontage_cm"]) > int(day["site_frontage_cm"]):
        raise ConflictError(
            f"site frontage is {day['site_frontage_cm']} cm; {used} cm are already pitched"
        )


def _check_inspection(store: Store, values: Record) -> None:
    pitch = store.get("market_pitches", int(values["pitch_id"]))
    day = _day(store, int(pitch["day_id"]))
    expected = 1 if hygiene_passes(int(values["hygiene_basis_points"])) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected} at the hygiene floor")
    inspected = parse_ts(str(values["inspected_at"]))
    if not parse_ts(str(day["starts_at"])) <= inspected <= parse_ts(str(day["ends_at"])):
        raise ValidationError("inspected_at sits inside the market day")


def _check_sales(store: Store, values: Record) -> None:
    pitch = store.get("market_pitches", int(values["pitch_id"]))
    day = _day(store, int(pitch["day_id"]))
    if int(values["card_cents"]) > int(values["takings_cents"]):
        raise ValidationError("card_cents must not pass takings_cents")
    reported = parse_ts(str(values["reported_at"]))
    if (
        not parse_ts(str(day["starts_at"]))
        <= reported
        <= parse_ts(str(day["ends_at"])) + timedelta(hours=2)
    ):
        raise ValidationError("reported_at sits inside the market day and its close")


def _check_waste(store: Store, values: Record) -> None:
    _day(store, int(values["day_id"]))
    expected = 0 if values["category"] == "landfill" else 1
    if int(values["diverted"]) != expected:
        raise ValidationError(f"diverted must be the computed {expected} for {values['category']}")


DAY_SPEC = spec(
    "market_days",
    title=text(max_length=60),
    site_label=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    metre_cents=money(),
    site_frontage_cm=count(minimum=100, maximum=100_000),
    status=status("scheduled", DAY_STATUSES),
    transitions={"scheduled": ("open", "cancelled"), "open": ("closed", "cancelled")},
    validate=_check_day,
)

TRADER_SPEC = spec(
    "market_traders",
    name=text(),
    email=email("email"),
    kind=text(choices=TRADER_KINDS),
    licence_expires_at=stamp(),
    insurance_cents=money(),
    status=status("active", TRADER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "closed"), "suspended": ("active", "closed")},
)

PITCH_SPEC = spec(
    "market_pitches",
    day_id=ref(),
    trader_id=ref(),
    pitch_label=text(max_length=20),
    frontage_cm=count(minimum=50, maximum=2_000),
    fee_cents=money(),
    paid_cents=money(default=0),
    refunded_cents=money(default=0),
    status=status("booked", PITCH_STATUSES),
    transitions={
        "booked": ("checked_in", "cancelled", "no_show"),
        "checked_in": ("suspended", "completed"),
        "suspended": ("checked_in", "completed"),
    },
    validate=_check_pitch,
)

INSPECTION_SPEC = recorded_spec(
    "market_inspections",
    pitch_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    hygiene_basis_points=count(minimum=0, maximum=10_000),
    passed=flag(),
    validate=_check_inspection,
)

SALES_SPEC = recorded_spec(
    "market_sales",
    pitch_id=ref(),
    reported_at=stamp(),
    takings_cents=money(),
    card_cents=money(),
    validate=_check_sales,
)

WASTE_SPEC = recorded_spec(
    "market_waste",
    day_id=ref(),
    weighed_at=stamp(),
    category=text(choices=WASTE_CATEGORIES),
    weight_grams=count(minimum=1, maximum=1_000_000),
    diverted=flag(),
    validate=_check_waste,
)

SPECS = specs_of(DAY_SPEC, TRADER_SPEC, PITCH_SPEC, INSPECTION_SPEC, SALES_SPEC, WASTE_SPEC)

__all__ = (
    "DAY_SPEC",
    "DAY_STATUSES",
    "HYGIENE_PASS_BASIS_POINTS",
    "INSPECTION_SPEC",
    "MAX_MARKET_MINUTES",
    "MIN_INSURANCE_CENTS",
    "PITCH_SPEC",
    "PITCH_STATUSES",
    "SALES_SPEC",
    "SPECS",
    "TRADER_KINDS",
    "TRADER_SPEC",
    "TRADER_STATUSES",
    "WASTE_CATEGORIES",
    "WASTE_SPEC",
    "basis_points",
    "card_share_basis_points",
    "grams_from_kg",
    "hygiene_passes",
    "pitch_fee_cents",
    "pitch_refund_cents",
    "waste_diversion_basis_points",
)
