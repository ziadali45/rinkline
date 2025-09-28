"""Service layer for the farmers market: transactional domain logic.

Constants, pure rules, validators, and specs live in
``farmers_market_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.farmers_market_domain import DAY_SPEC as DAY_SPEC
from rinkline.farmers_market_domain import DAY_STATUSES as DAY_STATUSES
from rinkline.farmers_market_domain import HYGIENE_PASS_BASIS_POINTS as HYGIENE_PASS_BASIS_POINTS
from rinkline.farmers_market_domain import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.farmers_market_domain import MAX_MARKET_MINUTES as MAX_MARKET_MINUTES
from rinkline.farmers_market_domain import MIN_INSURANCE_CENTS as MIN_INSURANCE_CENTS
from rinkline.farmers_market_domain import PITCH_SPEC as PITCH_SPEC
from rinkline.farmers_market_domain import PITCH_STATUSES as PITCH_STATUSES
from rinkline.farmers_market_domain import SALES_SPEC as SALES_SPEC
from rinkline.farmers_market_domain import SPECS as SPECS
from rinkline.farmers_market_domain import TRADER_KINDS as TRADER_KINDS
from rinkline.farmers_market_domain import TRADER_SPEC as TRADER_SPEC
from rinkline.farmers_market_domain import TRADER_STATUSES as TRADER_STATUSES
from rinkline.farmers_market_domain import WASTE_CATEGORIES as WASTE_CATEGORIES
from rinkline.farmers_market_domain import WASTE_SPEC as WASTE_SPEC
from rinkline.farmers_market_domain import _day as _day
from rinkline.farmers_market_domain import basis_points as basis_points
from rinkline.farmers_market_domain import card_share_basis_points as card_share_basis_points
from rinkline.farmers_market_domain import grams_from_kg as grams_from_kg
from rinkline.farmers_market_domain import hygiene_passes as hygiene_passes
from rinkline.farmers_market_domain import pitch_fee_cents as pitch_fee_cents
from rinkline.farmers_market_domain import pitch_refund_cents as pitch_refund_cents
from rinkline.farmers_market_domain import (
    waste_diversion_basis_points as waste_diversion_basis_points,
)
from rinkline.store import Record, Store


def book_pitch(
    store: Store, day_id: int, trader_id: int, pitch_label: str, frontage_cm: int
) -> Record:
    """Book a pitch; fee, frontage, and licence counted live."""
    day = _day(store, day_id)
    row = store.add(
        "market_pitches",
        day_id=day_id,
        trader_id=trader_id,
        pitch_label=pitch_label,
        frontage_cm=frontage_cm,
        fee_cents=pitch_fee_cents(frontage_cm, int(day["metre_cents"])),
    )
    row["site_label"] = day["site_label"]
    return row


def cancel_pitch(store: Store, pitch_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    pitch = store.get_in("market_pitches", pitch_id, ("booked",), "market pitch")
    day = _day(store, int(pitch["day_id"]))
    refund = pitch_refund_cents(int(pitch["paid_cents"]), str(day["starts_at"]), cancelled_at)
    row = store.transition("market_pitches", pitch_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(pitch["paid_cents"]) - refund
    return row


def check_in_pitch(store: Store, pitch_id: int, at: str) -> Record:
    """Check a trader in; the market day must be running."""
    pitch = store.get_in("market_pitches", pitch_id, ("booked", "suspended"), "market pitch")
    day = _day(store, int(pitch["day_id"]))
    moment = parse_ts(at, "at")
    if not parse_ts(str(day["starts_at"])) <= moment <= parse_ts(str(day["ends_at"])):
        raise ValidationError("check-in sits inside the market day")
    row = store.transition("market_pitches", pitch_id, "checked_in")
    row["pitch_label"] = pitch["pitch_label"]
    return row


def record_inspection(
    store: Store, pitch_id: int, inspected_at: str, inspector_name: str, hygiene_bp: int
) -> Record:
    """Inspect a pitch; a hygiene failure suspends it at once."""
    pitch = store.get("market_pitches", pitch_id)
    passed = hygiene_passes(hygiene_bp)
    with store.transaction():
        row = store.add(
            "market_inspections",
            pitch_id=pitch_id,
            inspected_at=inspected_at,
            inspector_name=inspector_name,
            hygiene_basis_points=hygiene_bp,
            passed=1 if passed else 0,
        )
        row["pitch_suspended"] = False
        if not passed and pitch["status"] == "checked_in":
            store.transition("market_pitches", pitch_id, "suspended")
            row["pitch_suspended"] = True
    return row


def record_sales(
    store: Store, pitch_id: int, reported_at: str, takings_cents: int, card_cents: int
) -> Record:
    """Record reported takings; the card share derives exactly."""
    row = store.add(
        "market_sales",
        pitch_id=pitch_id,
        reported_at=reported_at,
        takings_cents=takings_cents,
        card_cents=card_cents,
    )
    row["card_share_basis_points"] = (
        card_share_basis_points(card_cents, takings_cents) if takings_cents else 0
    )
    row["cash_cents"] = takings_cents - card_cents
    return row


def record_waste(
    store: Store, day_id: int, weighed_at: str, category: str, weight_grams: int
) -> Record:
    """Weigh one waste stream; diversion derives from the category."""
    row = store.add(
        "market_waste",
        day_id=day_id,
        weighed_at=weighed_at,
        category=category,
        weight_grams=weight_grams,
        diverted=0 if category == "landfill" else 1,
    )
    row["weight_kg_tenths"] = weight_grams // 100
    return row


def traders_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active traders whose licence lapses inside a stated horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    rows = store.list_between(
        "market_traders",
        "licence_expires_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "active"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["licence_expires_at"])) - at).days
    return rows


def day_position(store: Store, day_id: int) -> Record:
    """Pitches, frontage, money, takings, and waste for one day."""
    day = _day(store, day_id)
    pitches = store.list("market_pitches", where={"day_id": day_id})
    live = [row for row in pitches if row["status"] not in ("cancelled", "no_show")]
    pitch_ids = {int(row["id"]) for row in pitches}
    sales = [
        row
        for row in store.list("market_sales", where={"status": "recorded"})
        if int(row["pitch_id"]) in pitch_ids
    ]
    waste = store.list("market_waste", where={"day_id": day_id, "status": "recorded"})
    total_waste = sum(int(row["weight_grams"]) for row in waste)
    diverted = sum(int(row["weight_grams"]) for row in waste if int(row["diverted"]))
    takings = sum(int(row["takings_cents"]) for row in sales)
    card = sum(int(row["card_cents"]) for row in sales)
    return {
        "day_id": day_id,
        "title": day["title"],
        "status": day["status"],
        "pitches_by_status": store.group_counts(
            "market_pitches", "status", where={"day_id": day_id}, choices=PITCH_STATUSES
        ),
        "frontage_used_cm": sum(int(row["frontage_cm"]) for row in live),
        "frontage_left_cm": int(day["site_frontage_cm"])
        - sum(int(row["frontage_cm"]) for row in live),
        "paid_cents": sum(int(row["paid_cents"]) for row in pitches),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in pitches),
        "takings_cents": takings,
        "card_share_basis_points": card_share_basis_points(card, takings) if takings else 0,
        "inspection_failures": sum(
            1
            for row in store.list("market_inspections", where={"status": "recorded", "passed": 0})
            if int(row["pitch_id"]) in pitch_ids
        ),
        "waste_grams": total_waste,
        "waste_diversion_basis_points": (
            waste_diversion_basis_points(diverted, total_waste) if total_waste else 0
        ),
    }


def market_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Days, pitches, takings, and waste over a window."""
    window = store.window(start, end)
    days = window.rows("market_days", "starts_at")
    waste = window.rows("market_waste", "weighed_at", status="recorded")
    total_waste = sum(int(row["weight_grams"]) for row in waste)
    diverted = sum(int(row["weight_grams"]) for row in waste if int(row["diverted"]))
    return {
        "days": len(days),
        "pitches_by_status": store.group_counts("market_pitches", "status", choices=PITCH_STATUSES),
        "traders_active": store.count("market_traders", {"status": "active"}),
        "paid_cents": store.sum_field("market_pitches", "paid_cents"),
        "refunded_cents": store.sum_field("market_pitches", "refunded_cents"),
        "takings_cents": window.total(
            "market_sales", "takings_cents", "reported_at", status="recorded"
        ),
        "card_cents": window.total("market_sales", "card_cents", "reported_at", status="recorded"),
        "inspection_failures": window.count(
            "market_inspections", "inspected_at", status="recorded", passed=0
        ),
        "waste_grams": total_waste,
        "waste_diversion_basis_points": (
            waste_diversion_basis_points(diverted, total_waste) if total_waste else 0
        ),
    }


def quote_pitch(frontage_cm: int, metre_cents: int) -> Record:
    """Fee and started metres for a pitch shape (viewer-safe)."""
    return {
        "fee_cents": pitch_fee_cents(frontage_cm, metre_cents),
        "started_metres": (frontage_cm + 99) // 100,
        "hygiene_pass_basis_points": HYGIENE_PASS_BASIS_POINTS,
        "min_insurance_cents": MIN_INSURANCE_CENTS,
    }
