"""Service layer for sponsor_activation: transactional domain logic.

Constants, pure rules, validators, and specs live in
``sponsor_activation_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.sponsor_activation_domain import (
    CATEGORIES,
    DELIVERABLE_KINDS,
    DELIVERABLE_SPEC,
    DELIVERABLE_STATUSES,
    DELIVERY_SPEC,
    MAKE_GOOD_FLOOR_BASIS_POINTS,
    SEAT_DRAW_SPEC,
    SPECS,
    SPONSORSHIP_SPEC,
    SPONSORSHIP_STATUSES,
    _delivered_units,
    fulfilment_basis_points,
    shortfall_units,
    shortfall_value_cents,
)
from rinkline.store import Record, Store

__all__ = (
    "CATEGORIES",
    "DELIVERABLE_KINDS",
    "DELIVERABLE_SPEC",
    "DELIVERABLE_STATUSES",
    "DELIVERY_SPEC",
    "MAKE_GOOD_FLOOR_BASIS_POINTS",
    "SEAT_DRAW_SPEC",
    "SPECS",
    "SPONSORSHIP_SPEC",
    "SPONSORSHIP_STATUSES",
    "activation_summary",
    "assess_deliverable",
    "category_position",
    "draw_seats",
    "expiring_sponsorships",
    "fulfilment_basis_points",
    "quote_fulfilment",
    "record_delivery",
    "shortfall_units",
    "shortfall_value_cents",
    "sponsorship_position",
)


def record_delivery(
    store: Store, deliverable_id: int, delivered_at: str, units: int, proof_ref: str
) -> Record:
    """Record delivered units; fulfilment share is stated."""
    deliverable = store.get("activation_deliverables", deliverable_id)
    with store.transaction():
        row = store.add(
            "activation_deliveries",
            deliverable_id=deliverable_id,
            delivered_at=delivered_at,
            units=units,
            proof_ref=proof_ref,
        )
        delivered = _delivered_units(store, deliverable_id)
        contracted = int(deliverable["contracted_units"])
        if delivered >= contracted and deliverable["status"] == "open":
            store.transition("activation_deliverables", deliverable_id, "fulfilled")
    row["delivered_units"] = delivered
    row["fulfilment_basis_points"] = fulfilment_basis_points(delivered, contracted)
    row["over_delivered_units"] = max(0, delivered - contracted)
    return row


def assess_deliverable(store: Store, deliverable_id: int, at: str) -> Record:
    """Judge a deliverable at a date; shortfalls earn make-good."""
    deliverable = store.get_in(
        "activation_deliverables", deliverable_id, ("open", "fulfilled"), "deliverable"
    )
    sponsorship = store.get("sponsorships", int(deliverable["sponsorship_id"]))
    judged = parse_ts(at, "at")
    delivered = _delivered_units(store, deliverable_id)
    contracted = int(deliverable["contracted_units"])
    share = fulfilment_basis_points(delivered, contracted)
    make_good = 0
    if judged >= parse_ts(str(sponsorship["ends_at"])) and share < MAKE_GOOD_FLOOR_BASIS_POINTS:
        make_good = shortfall_units(delivered, contracted)
        if deliverable["status"] == "open":
            store.transition("activation_deliverables", deliverable_id, "short")
    return {
        "deliverable_id": deliverable_id,
        "kind": deliverable["kind"],
        "contracted_units": contracted,
        "delivered_units": delivered,
        "fulfilment_basis_points": share,
        "shortfall_units": shortfall_units(delivered, contracted),
        "shortfall_value_cents": shortfall_value_cents(
            delivered, contracted, int(deliverable["unit_value_cents"])
        ),
        "make_good_units": make_good,
        "status": store.get("activation_deliverables", deliverable_id)["status"],
    }


def draw_seats(
    store: Store, sponsorship_id: int, match_at: str, seats: int, guest_label: str
) -> Record:
    """Draw hospitality seats against the promised quantity."""
    row = store.add(
        "hospitality_draws",
        sponsorship_id=sponsorship_id,
        match_at=match_at,
        seats=seats,
        guest_label=guest_label,
    )
    promised = sum(
        int(item["contracted_units"])
        for item in store.list("activation_deliverables", where={"sponsorship_id": sponsorship_id})
        if item["kind"] == "hospitality_seats"
    )
    drawn = store.sum_field(
        "hospitality_draws", "seats", {"sponsorship_id": sponsorship_id, "status": "recorded"}
    )
    row["seats_promised"] = promised
    row["seats_left"] = promised - drawn
    return row


def sponsorship_position(store: Store, sponsorship_id: int) -> Record:
    """Deliverables, fulfilment, and shortfall value (manager)."""
    sponsorship = store.get("sponsorships", sponsorship_id)
    deliverables = store.list("activation_deliverables", where={"sponsorship_id": sponsorship_id})
    rows = []
    contracted_value = 0
    shortfall_value = 0
    for deliverable in deliverables:
        delivered = _delivered_units(store, int(deliverable["id"]))
        contracted = int(deliverable["contracted_units"])
        unit_value = int(deliverable["unit_value_cents"])
        contracted_value += contracted * unit_value
        shortfall_value += shortfall_value_cents(delivered, contracted, unit_value)
        rows.append(
            {
                "deliverable_id": deliverable["id"],
                "kind": deliverable["kind"],
                "contracted_units": contracted,
                "delivered_units": delivered,
                "fulfilment_basis_points": fulfilment_basis_points(delivered, contracted),
                "status": deliverable["status"],
            }
        )
    drawn = store.sum_field(
        "hospitality_draws", "seats", {"sponsorship_id": sponsorship_id, "status": "recorded"}
    )
    return {
        "sponsorship_id": sponsorship_id,
        "sponsor_name": sponsorship["sponsor_name"],
        "category": sponsorship["category"],
        "status": sponsorship["status"],
        "fee_cents": sponsorship["fee_cents"],
        "deliverables": rows,
        "contracted_value_cents": contracted_value,
        "shortfall_value_cents": shortfall_value,
        "hospitality_seats_drawn": drawn,
    }


def activation_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sponsorships, deliveries, and seat draws over a window."""
    sponsorships = store.between("sponsorships", "starts_at", start, end)
    deliveries = store.between(
        "activation_deliveries", "delivered_at", start, end, where={"status": "recorded"}
    )
    draws = store.between("hospitality_draws", "match_at", start, end, where={"status": "recorded"})
    deliverables = store.list("activation_deliverables")
    return {
        "sponsorships": len(sponsorships),
        "sponsorships_by_status": commands.counts_by(sponsorships, "status", SPONSORSHIP_STATUSES),
        "fee_cents": commands.total_cents(sponsorships, "fee_cents"),
        "deliverables": len(deliverables),
        "deliverables_short": commands.count_where(deliverables, "status", "short"),
        "deliveries": len(deliveries),
        "units_delivered": commands.total_cents(deliveries, "units"),
        "hospitality_seats_drawn": commands.total_cents(draws, "seats"),
    }


def quote_fulfilment(delivered: int, contracted: int, unit_value_cents: int) -> Record:
    """Fulfilment share and shortfall value (viewer)."""
    return {
        "delivered_units": delivered,
        "contracted_units": contracted,
        "fulfilment_basis_points": fulfilment_basis_points(delivered, contracted),
        "shortfall_units": shortfall_units(delivered, contracted),
        "shortfall_value_cents": shortfall_value_cents(delivered, contracted, unit_value_cents),
        "make_good_due": fulfilment_basis_points(delivered, contracted)
        < MAKE_GOOD_FLOOR_BASIS_POINTS,
    }


def expiring_sponsorships(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Live sponsorships ending inside a stated horizon.

    Renewal talks start from the shortfall, not the fee: each
    row carries the deliverables still short so the make-good
    conversation happens before the window closes.
    """
    if within_days < 1:
        raise ValidationError("within_days must be positive")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for sponsorship in store.list("sponsorships", order="ends_at"):
        if sponsorship["status"] != "active":
            continue
        ends = parse_ts(str(sponsorship["ends_at"]))
        if not at <= ends <= horizon:
            continue
        deliverables = store.list(
            "activation_deliverables", where={"sponsorship_id": sponsorship["id"]}
        )
        short = 0
        for deliverable in deliverables:
            delivered = _delivered_units(store, int(deliverable["id"]))
            share = fulfilment_basis_points(delivered, int(deliverable["contracted_units"]))
            if share < MAKE_GOOD_FLOOR_BASIS_POINTS:
                short += 1
        rows.append(
            {
                "sponsorship_id": sponsorship["id"],
                "sponsor_name": sponsorship["sponsor_name"],
                "category": sponsorship["category"],
                "ends_at": sponsorship["ends_at"],
                "days_left": (ends - at).days,
                "deliverables_short": short,
            }
        )
    return rows


def category_position(store: Store, category: str) -> Record:
    """Sponsorships in one category with shortfall exposure.

    Exclusivity pricing for next season starts from what the
    category actually delivered this season, shortfall value
    included, not from the rate card alone.
    """
    if category not in CATEGORIES:
        raise ValidationError(f"unknown category {category!r}")
    sponsorships = store.list("sponsorships", where={"category": category})
    positions = [sponsorship_position(store, int(row["id"])) for row in sponsorships]
    return {
        "category": category,
        "sponsorships": len(sponsorships),
        "exclusive": sum(int(row["exclusive"]) for row in sponsorships),
        "fee_cents": commands.total_cents(sponsorships, "fee_cents"),
        "contracted_value_cents": sum(int(row["contracted_value_cents"]) for row in positions),
        "shortfall_value_cents": sum(int(row["shortfall_value_cents"]) for row in positions),
        "hospitality_seats_drawn": sum(int(row["hospitality_seats_drawn"]) for row in positions),
    }
