"""Service layer for the printmaking studio: editions in progress.

Edition pricing, ink arithmetic, validators, and specs live in
``printmaking_studio_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ConflictError, ValidationError
from rinkline.printmaking_studio_domain import (
    BOOKING_STATUSES,
    EDITION_STATUSES,
    LOT_STATUSES,
    LOW_INK_GRAMS,
    LOW_PAPER_SHEETS,
    PLATE_STATUSES,
    PRESS_KINDS,
    PRESS_STATUSES,
    PRESSURE_PASS_BP,
    QUALITIES,
    TECHNIQUES,
    TIERS,
    booking_fee_cents,
    booking_minutes,
    impression_price_cents,
    ink_grams,
    paper_sheets_needed,
    plate_life,
)
from rinkline.store import Record, Store
from rinkline.units import basis_points


def book_press(store: Store, press_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book a press; fee follows the member tier and minutes."""
    member = store.get("print_members", member_id)
    fee = booking_fee_cents(booking_minutes(starts_at, ends_at), str(member["tier"]))
    row = store.add(
        "print_bookings",
        press_id=press_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
        fee_cents=fee,
    )
    return row


def check_in_booking(store: Store, booking_id: int) -> Record:
    """Check a printer in; the press moves to in use with them."""
    booking = store.get_in("print_bookings", booking_id, ("booked",), "press booking")
    with store.transaction():
        row = store.transition("print_bookings", booking_id, "checked_in")
        press = store.get("print_presses", int(booking["press_id"]))
        if press["status"] == "available":
            store.transition("print_presses", int(booking["press_id"]), "in_use")
    return row


def complete_booking(store: Store, booking_id: int) -> Record:
    """Complete a booking; the press returns to the available row."""
    booking = store.get_in("print_bookings", booking_id, ("checked_in",), "press booking")
    with store.transaction():
        row = store.transition("print_bookings", booking_id, "completed")
        press = store.get("print_presses", int(booking["press_id"]))
        if press["status"] == "in_use":
            store.transition("print_presses", int(booking["press_id"]), "available")
    return row


def cancel_booking(store: Store, booking_id: int) -> Record:
    """Cancel a press booking before check-in."""
    return store.transition("print_bookings", booking_id, "cancelled")


def open_edition(
    store: Store,
    plate_id: int,
    edition_size: int,
    artist_proofs: int,
    base_price_cents: int,
    started_at: str,
) -> Record:
    """Open an edition on a plate; the plate starts editioning."""
    plate = store.get("print_plates", plate_id)
    with store.transaction():
        row = store.add(
            "print_editions",
            plate_id=plate_id,
            edition_size=edition_size,
            artist_proofs=artist_proofs,
            base_price_cents=base_price_cents,
            started_at=started_at,
        )
        if plate["status"] == "working":
            store.transition("print_plates", plate_id, "editioning")
    row["plate_life"] = plate_life(str(plate["technique"]))
    row["paper_sheets_needed"] = paper_sheets_needed(edition_size + artist_proofs)
    return row


def close_edition(store: Store, edition_id: int) -> Record:
    """Close an edition early; the plate returns to working."""
    edition = store.get_in("print_editions", edition_id, ("open",), "edition")
    with store.transaction():
        row = store.transition("print_editions", edition_id, "closed")
        plate = store.get("print_plates", int(edition["plate_id"]))
        if plate["status"] == "editioning":
            store.transition("print_plates", int(edition["plate_id"]), "working")
    return row


def _draw_paper(store: Store, paper_lot_id: int) -> Record:
    lot = store.get("print_paper_lots", paper_lot_id)
    left = int(lot["sheets_left"]) - 1
    if left < 0:
        raise ConflictError("paper lot is out of sheets")
    row = store.patch("print_paper_lots", paper_lot_id, sheets_left=left)
    if left == 0 and lot["status"] in ("available", "low"):
        row = store.transition("print_paper_lots", paper_lot_id, "depleted")
    elif left <= LOW_PAPER_SHEETS and lot["status"] == "available":
        row = store.transition("print_paper_lots", paper_lot_id, "low")
    row["sheets_left"] = left
    return row


def _draw_ink(store: Store, ink_lot_id: int, grams: int) -> Record:
    lot = store.get("print_ink_lots", ink_lot_id)
    left = int(lot["grams_left"]) - grams
    if left < 0:
        raise ConflictError(f"ink lot holds {lot['grams_left']} g, not {grams} g")
    row = store.patch("print_ink_lots", ink_lot_id, grams_left=left)
    if left == 0 and lot["status"] in ("available", "low"):
        row = store.transition("print_ink_lots", ink_lot_id, "depleted")
    elif left <= LOW_INK_GRAMS and lot["status"] == "available":
        row = store.transition("print_ink_lots", ink_lot_id, "low")
    row["grams_left"] = left
    return row


def print_impression(
    store: Store,
    edition_id: int,
    paper_lot_id: int,
    ink_lot_id: int,
    printed_at: str,
    printer_name: str,
    quality: str,
    coverage_bp: int,
) -> Record:
    """Pull one impression; paper, ink, and numbering move together.

    The impression number is the next in sequence, a good
    impression is priced at its scarcity step, and pulling the
    edition's last good impression sells the edition out and
    exhausts a plate at the end of its technique's life.
    """
    edition = store.get("print_editions", edition_id)
    plate = store.get("print_plates", int(edition["plate_id"]))
    grams = ink_grams(int(plate["width_mm"]), int(plate["height_mm"]), coverage_bp)
    printed = store.count("print_impressions", {"edition_id": edition_id, "status": "recorded"})
    number = printed + 1
    with store.transaction():
        row = store.add(
            "print_impressions",
            edition_id=edition_id,
            paper_lot_id=paper_lot_id,
            ink_lot_id=ink_lot_id,
            impression_number=number,
            printed_at=printed_at,
            printer_name=printer_name,
            quality=quality,
            coverage_bp=coverage_bp,
            ink_grams=grams,
        )
        paper = _draw_paper(store, paper_lot_id)
        ink = _draw_ink(store, ink_lot_id, grams)
        good = store.count(
            "print_impressions",
            {"edition_id": edition_id, "quality": "good", "status": "recorded"},
        )
        if quality == "good" and good >= int(edition["edition_size"]):
            store.transition("print_editions", edition_id, "sold_out")
            row["edition_status"] = "sold_out"
            if number >= plate_life(str(plate["technique"])):
                store.transition("print_plates", int(plate["id"]), "exhausted")
    row["sheets_left"] = paper["sheets_left"]
    row["ink_grams_left"] = ink["grams_left"]
    # Price steps by good-impression ordinal; proofs and spoiled
    # pulls consume paper and ink but never move the price.
    good_ordinal = store.count(
        "print_impressions",
        {"edition_id": edition_id, "quality": "good", "status": "recorded"},
    )
    row["price_cents"] = (
        impression_price_cents(
            int(edition["base_price_cents"]), good_ordinal, int(edition["edition_size"])
        )
        if quality == "good"
        else None
    )
    return row


def restock_paper(store: Store, paper_lot_id: int, sheets: int) -> Record:
    """Add sheets back to a lot, within its original count."""
    if sheets < 1:
        raise ValidationError("sheets must be positive")
    lot = store.get("print_paper_lots", paper_lot_id)
    left = int(lot["sheets_left"]) + sheets
    if left > int(lot["sheets_total"]):
        raise ConflictError("restock exceeds the lot's original sheet count")
    with store.transaction():
        row = store.patch("print_paper_lots", paper_lot_id, sheets_left=left)
        if lot["status"] in ("depleted", "low") and left > LOW_PAPER_SHEETS:
            row = store.transition("print_paper_lots", paper_lot_id, "available")
    row["sheets_left"] = left
    return row


def restock_ink(store: Store, ink_lot_id: int, grams: int) -> Record:
    """Add ink back to a lot, within its original weight."""
    if grams < 1:
        raise ValidationError("grams must be positive")
    lot = store.get("print_ink_lots", ink_lot_id)
    left = int(lot["grams_left"]) + grams
    if left > int(lot["grams_total"]):
        raise ConflictError("restock exceeds the lot's original weight")
    with store.transaction():
        row = store.patch("print_ink_lots", ink_lot_id, grams_left=left)
        if lot["status"] in ("depleted", "low") and left > LOW_INK_GRAMS:
            row = store.transition("print_ink_lots", ink_lot_id, "available")
    row["grams_left"] = left
    return row


def inspect_press(
    store: Store, press_id: int, checked_at: str, checker_name: str, pressure_bp: int
) -> Record:
    """Check press pressure; a failure sidelines the press."""
    passed = pressure_bp >= PRESSURE_PASS_BP
    press = store.get("print_presses", press_id)
    with store.transaction():
        row = store.add(
            "print_inspections",
            press_id=press_id,
            checked_at=checked_at,
            checker_name=checker_name,
            pressure_bp=pressure_bp,
            passed=1 if passed else 0,
        )
        if not passed and press["status"] in ("available", "in_use"):
            store.transition("print_presses", press_id, "under_repair")
        if passed and press["status"] == "under_repair":
            store.transition("print_presses", press_id, "available")
    row["press_status"] = store.get("print_presses", press_id)["status"]
    return row


def bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked press sessions starting inside a stated horizon."""
    rows = store.list_due(
        "print_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["press_code"] = store.get("print_presses", int(row["press_id"]))["code"]
        row["member_name"] = store.get("print_members", int(row["member_id"]))["name"]
        row["minutes"] = booking_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def edition_position(store: Store, edition_id: int) -> Record:
    """Good, proof, and spoiled counts with revenue for an edition."""
    edition = store.get("print_editions", edition_id)
    plate = store.get("print_plates", int(edition["plate_id"]))
    counts = {
        quality: store.count(
            "print_impressions",
            {"edition_id": edition_id, "quality": quality, "status": "recorded"},
        )
        for quality in QUALITIES
    }
    size = int(edition["edition_size"])
    revenue = sum(
        impression_price_cents(int(edition["base_price_cents"]), number, size)
        for number in range(1, counts["good"] + 1)
    )
    printed = sum(counts.values())
    return {
        "edition_id": edition_id,
        "title": plate["title"],
        "technique": plate["technique"],
        "status": edition["status"],
        "edition_size": size,
        "good": counts["good"],
        "proofs": counts["proof"],
        "spoiled": counts["spoiled"],
        "spoiled_bp": basis_points(counts["spoiled"], printed, "impressions") if printed else 0,
        "remaining_good": size - counts["good"],
        "next_price_cents": (
            impression_price_cents(int(edition["base_price_cents"]), counts["good"] + 1, size)
            if counts["good"] < size
            else None
        ),
        "revenue_cents": revenue,
        "ink_grams_used": store.sum_field(
            "print_impressions", "ink_grams", {"edition_id": edition_id, "status": "recorded"}
        ),
    }


def press_position(store: Store, press_id: int) -> Record:
    """Bookings, fees, and inspections for one press."""
    press = store.get("print_presses", press_id)
    inspections = store.list(
        "print_inspections", where={"press_id": press_id, "status": "recorded"}
    )
    return {
        "press_id": press_id,
        "code": press["code"],
        "kind": press["kind"],
        "status": press["status"],
        "bookings": store.count("print_bookings", {"press_id": press_id}),
        "booking_fees_cents": store.sum_field(
            "print_bookings",
            "fee_cents",
            {"press_id": press_id, "status": ("checked_in", "completed")},
        ),
        "inspections": len(inspections),
        "inspections_passed": sum(int(row["passed"]) for row in inspections),
    }


def printmaking_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Presses, plates, editions, impressions, and stock in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("presses_by_kind", "print_presses", "kind", PRESS_KINDS),
                ("presses_by_status", "print_presses", "status", PRESS_STATUSES),
                ("members_by_tier", "print_members", "tier", TIERS),
                ("plates_by_technique", "print_plates", "technique", TECHNIQUES),
                ("plates_by_status", "print_plates", "status", PLATE_STATUSES),
                ("editions_by_status", "print_editions", "status", EDITION_STATUSES),
                ("bookings_by_status", "print_bookings", "status", BOOKING_STATUSES),
                ("paper_by_status", "print_paper_lots", "status", LOT_STATUSES),
            )
        ),
        "bookings": window.count("print_bookings", "starts_at"),
        "impressions": window.count("print_impressions", "printed_at", status="recorded"),
        "paper_sheets_left": store.sum_field("print_paper_lots", "sheets_left", {}),
        "ink_grams_left": store.sum_field("print_ink_lots", "grams_left", {}),
    }


def quote_printmaking(
    edition_size: int, base_price_cents: int, width_mm: int, height_mm: int, coverage_bp: int
) -> Record:
    """Edition revenue, paper, and ink for a stated plate shape."""
    return {
        "revenue_cents": sum(
            impression_price_cents(base_price_cents, number, edition_size)
            for number in range(1, edition_size + 1)
        ),
        "last_price_cents": impression_price_cents(base_price_cents, edition_size, edition_size),
        "paper_sheets_needed": paper_sheets_needed(edition_size),
        "ink_grams_each": ink_grams(width_mm, height_mm, coverage_bp),
        "ink_grams_total": ink_grams(width_mm, height_mm, coverage_bp) * edition_size,
    }
